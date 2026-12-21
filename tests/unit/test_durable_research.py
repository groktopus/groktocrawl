"""Valkey-backed W5 ownership, fencing, and recovery matrix."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from uuid import uuid4

import pytest
from agent.experimental.durable_research import (
    DurableConflictError,
    DurableResearchError,
    DurableResearchLedger,
    LeaseLostError,
    OutcomeUnknownError,
)
from redis import Redis


@pytest.fixture
def ledger() -> Iterator[DurableResearchLedger]:
    url = os.environ.get("DURABLE_RESEARCH_REDIS_URL")
    if url is None:
        raise RuntimeError("DURABLE_RESEARCH_REDIS_URL is required")
    redis = Redis.from_url(url, decode_responses=True)
    namespace = f"groktocrawl:test:{uuid4()}"
    value = DurableResearchLedger(
        url,
        namespace=namespace,
        lease_ms=100,
        retention_ms=10_000,
        retry_window_ms=5_000,
    )
    try:
        yield value
    finally:
        _delete_namespace(redis, namespace)
        value.redis.close()
        redis.close()


def _delete_namespace(redis: Redis, namespace: str) -> None:
    prefix = f"{namespace}:"
    for key in redis.scan_iter(match=f"{prefix}*"):
        if isinstance(key, bytes):
            key = key.decode("utf-8")
        if key.startswith(prefix):
            redis.delete(key)


def test_admission_is_idempotent_and_conflicts_are_explicit(
    ledger: DurableResearchLedger,
) -> None:
    first = ledger.admit(
        "scope-a", "request-1", "digest-a", payload={"objective": "fixture"}
    )
    duplicate = ledger.admit("scope-a", "request-1", "digest-a")
    assert duplicate == first
    with pytest.raises(DurableConflictError, match="idempotency"):
        ledger.admit("scope-a", "request-1", "digest-b")


def test_expired_lease_reclaims_and_fences_old_owner(
    ledger: DurableResearchLedger,
) -> None:
    admitted = ledger.admit("scope-a", "request-2", "digest-a")
    first = ledger.claim(admitted.run_id, "owner-a", attempt_id="attempt-a")
    assert first.owner_generation == 1
    with pytest.raises(DurableConflictError, match="live lease"):
        ledger.claim(admitted.run_id, "owner-b", attempt_id="attempt-b")

    time.sleep(0.15)
    second = ledger.claim(admitted.run_id, "owner-b", attempt_id="attempt-b")
    assert second.owner_generation == 2
    with pytest.raises(LeaseLostError):
        ledger.commit_result(admitted.run_id, "owner-a", 1, "result-a")
    checkpointed = ledger.checkpoint(
        admitted.run_id, "owner-b", 2, "knowledge_ir", "checkpoint-b"
    )
    assert checkpointed.checkpoint_name == "knowledge_ir"
    committed = ledger.commit_result(
        admitted.run_id,
        "owner-b",
        2,
        "result-b",
        terminal_payload={"state": "completed", "artifact_set_id": "artifact-b"},
    )
    assert committed.state == "completed"
    assert committed.result_digest == "result-b"
    restarted = DurableResearchLedger(
        os.environ["DURABLE_RESEARCH_REDIS_URL"],
        namespace=ledger.namespace,
        lease_ms=100,
        retention_ms=10_000,
        retry_window_ms=5_000,
    )
    recovered = restarted.get(admitted.run_id)
    assert recovered is not None
    assert recovered.checkpoint_digest == "checkpoint-b"
    assert recovered.terminal_payload == {
        "state": "completed",
        "artifact_set_id": "artifact-b",
    }


def test_cancellation_survives_late_worker_completion(
    ledger: DurableResearchLedger,
) -> None:
    admitted = ledger.admit("scope-a", "request-3", "digest-a")
    claimed = ledger.claim(admitted.run_id, "owner-a")
    cancelled = ledger.cancel(admitted.run_id)
    assert cancelled.state == "cancelled"
    with pytest.raises(DurableConflictError, match="cancellation"):
        ledger.commit_result(
            admitted.run_id,
            "owner-a",
            claimed.owner_generation,
            "late-result",
        )


def test_new_ledger_instance_can_recover_after_process_loss(
    ledger: DurableResearchLedger,
) -> None:
    admitted = ledger.admit("scope-a", "request-4", "digest-a")
    first = ledger.claim(admitted.run_id, "crashed-owner")
    time.sleep(0.15)

    restarted = DurableResearchLedger(
        os.environ["DURABLE_RESEARCH_REDIS_URL"],
        namespace=ledger.namespace,
        lease_ms=100,
        retention_ms=10_000,
        retry_window_ms=5_000,
    )
    reclaimable = restarted.reclaimable()
    assert [item.run_id for item in reclaimable] == [admitted.run_id]
    recovered = restarted.claim(admitted.run_id, "restarted-owner")
    assert recovered.owner_generation == first.owner_generation + 1


def test_snapshot_restore_preserves_receipts_and_makes_live_work_reclaimable(
    ledger: DurableResearchLedger, request: pytest.FixtureRequest
) -> None:
    active = ledger.admit("scope-a", "request-a", "digest-a")
    ledger.claim(active.run_id, "active-owner")
    completed = ledger.admit("scope-a", "request-b", "digest-b")
    claimed = ledger.claim(completed.run_id, "completed-owner")
    ledger.commit_result(
        completed.run_id,
        "completed-owner",
        claimed.owner_generation,
        "result-b",
        terminal_payload={"artifact_set_id": "artifact-b"},
    )
    deleted = ledger.admit("scope-a", "request-c", "digest-c")
    ledger.delete(
        deleted.run_id,
        terminal_payload={"research_id": "research-c", "deleted": True},
    )

    snapshot = ledger.export_snapshot()
    assert snapshot["schema_version"] == "durable-research-backup/1"
    assert all(":lease:" not in item["key"] for item in snapshot["keys"])

    neighbor_key = f"groktocrawl:test:neighbor:{uuid4()}"
    ledger.redis.set(neighbor_key, "sentinel")
    request.addfinalizer(lambda: ledger.redis.delete(neighbor_key))
    _delete_namespace(ledger.redis, ledger.namespace)
    assert ledger.redis.get(neighbor_key) == "sentinel"
    restored = DurableResearchLedger(
        os.environ["DURABLE_RESEARCH_REDIS_URL"],
        namespace=ledger.namespace,
        lease_ms=100,
        retention_ms=10_000,
        retry_window_ms=5_000,
    )
    assert restored.restore_snapshot(snapshot) == len(snapshot["keys"])
    assert restored.admit("scope-a", "request-b", "digest-b").run_id == completed.run_id
    assert restored.get(completed.run_id).terminal_payload == {
        "artifact_set_id": "artifact-b"
    }
    assert restored.get(deleted.run_id).state == "deleted"
    assert [item.run_id for item in restored.reclaimable()] == [active.run_id]
    ledger.redis.delete(neighbor_key)


def test_snapshot_restore_rejects_tampering_and_nonempty_targets(
    ledger: DurableResearchLedger,
) -> None:
    admitted = ledger.admit("scope-a", "request-d", "digest-d")
    snapshot = ledger.export_snapshot()
    tampered = dict(snapshot)
    tampered["snapshot_digest"] = "0" * 64
    with pytest.raises(RuntimeError, match="backup digest"):
        ledger.restore_snapshot(tampered)

    with pytest.raises(RuntimeError, match="target is not empty"):
        ledger.restore_snapshot(snapshot)
    assert ledger.get(admitted.run_id) is not None


def test_ask_handoff_survives_reclaim_and_rejects_mutation(
    ledger: DurableResearchLedger,
) -> None:
    run = ledger.admit("portal:a", "ask", "digest", payload={"profile": "ask"})
    first = ledger.claim(run.run_id, "first")
    handoff = '{"answer":"Cited content","sources":[]}'
    ledger.save_ask_handoff(first, handoff)
    ledger.save_ask_handoff(first, handoff)
    with pytest.raises(DurableConflictError):
        ledger.save_ask_handoff(first, '{"answer":"Different content"}')
    ledger.redis.delete(ledger._lease_key(run.run_id))
    next_owner = ledger.claim(run.run_id, "next")
    assert next_owner.ask_handoff == handoff
    with pytest.raises(LeaseLostError):
        ledger.save_ask_handoff(first, handoff)
    assert ledger.delete(run.run_id).ask_handoff is None
    with pytest.raises(LeaseLostError):
        ledger.save_ask_handoff(next_owner, handoff)


def test_ask_handoff_respects_receipts_and_backlog(ledger, monkeypatch):
    monkeypatch.setattr("agent.experimental.durable_research.MAX_PENDING_ASK_SAVES", 1)
    first = ledger.admit("portal:a", "first", "digest", payload={"profile": "ask"})
    second = ledger.admit("portal:b", "second", "digest", payload={"profile": "ask"})
    first = ledger.claim(first.run_id, "worker-a")
    second = ledger.claim(second.run_id, "worker-b")
    ledger.step(first.run_id, "worker-a", first.owner_generation, "scrape", "digest")
    with pytest.raises(DurableConflictError):
        ledger.save_ask_handoff(first, "{}")
    ledger.step(
        first.run_id,
        "worker-a",
        first.owner_generation,
        "scrape",
        "digest",
        output={"success": True},
        complete=True,
    )
    ledger.save_ask_handoff(first, "{}")
    with pytest.raises(DurableConflictError):
        ledger.save_ask_handoff(second, "{}")
    ledger.cancel(first.run_id)
    ledger.save_ask_handoff(second, "{}")


def test_ask_handoff_byte_limit_leaves_no_pending_save(ledger, monkeypatch):
    monkeypatch.setattr("agent.experimental.durable_research.MAX_ASK_HANDOFF_BYTES", 16)
    run = ledger.admit("portal:a", "ask", "digest", payload={"profile": "ask"})
    run = ledger.claim(run.run_id, "worker")
    with pytest.raises(DurableResearchError, match="byte budget"):
        ledger.save_ask_handoff(run, "a" * 17)
    assert ledger.get(run.run_id).ask_handoff is None
    ledger.save_ask_handoff(run, "{}")
    assert ledger.get(run.run_id).ask_handoff == "{}"


_ASK_CAPTURE = "ask:scrape:" + "1" * 64 + ":browser"
_SECOND_CAPTURE = "ask:scrape:" + "2" * 64 + ":lightweight"
_INPUT_DIGEST = "a" * 64


def _admit_ask(ledger, *, policy="durable-ask/2"):
    ledger.lease_ms = 2000
    run = ledger.admit(
        "portal:a",
        "ask",
        "digest",
        payload={"profile": "ask", "policy_version": policy},
    )
    return ledger.claim(run.run_id, "worker-a")


def _raw_run(ledger, run_id):
    return json.loads(ledger.redis.get(ledger._run_key(run_id)))


def test_capture_exclusion_preserves_intent_and_keeps_any_winning_receipt(ledger):
    run = _admit_ask(ledger)
    ownership = (run.run_id, run.owner_id, run.owner_generation)
    assert ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST) == (False, None)
    assert ledger.step(*ownership, _SECOND_CAPTURE, _INPUT_DIGEST) == (False, None)
    receipt = {"response": {"success": True}}
    ledger.step(
        *ownership, _SECOND_CAPTURE, _INPUT_DIGEST, complete=True, output=receipt
    )

    with pytest.raises(OutcomeUnknownError):
        ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST)
    with pytest.raises(DurableConflictError):
        ledger.save_ask_handoff(run, "{}")
    original = _raw_run(ledger, run.run_id)["operations"][_ASK_CAPTURE]
    key = ledger._run_key(run.run_id)
    ledger.redis.pexpire(key, 4000)
    assert (
        ledger.exclude_capture(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, "skipped")
        is None
    )
    assert 0 < ledger.redis.pttl(key) <= 4000
    assert (
        ledger.exclude_capture(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, "unconfirmed")
        is None
    )
    assert (
        ledger.exclude_capture(
            *ownership, _SECOND_CAPTURE, _INPUT_DIGEST, "unconfirmed"
        )
        == receipt
    )
    retained = _raw_run(ledger, run.run_id)
    assert retained["operations"][_ASK_CAPTURE] == original
    assert original["state"] == "dispatch_intent"
    assert retained["capture_exclusions"] == {
        _ASK_CAPTURE: {"input_digest": _INPUT_DIGEST, "reason": "skipped"}
    }
    assert ledger.ask_acquisition_receipts(run) == {_SECOND_CAPTURE: receipt}
    assert ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST) == (
        True,
        {"ask_excluded": "skipped"},
    )
    with pytest.raises(DurableConflictError):
        ledger.step(
            *ownership, _ASK_CAPTURE, _INPUT_DIGEST, complete=True, output=receipt
        )
    assert ledger.has_pending_dispatch(run.run_id)
    assert not ledger.has_pending_dispatch(run.run_id, exclude_ask_captures=True)
    ledger.save_ask_handoff(run, "{}")


@pytest.mark.parametrize("operation", ["ask:model:answer", "ask:search"])
def test_excluded_capture_does_not_hide_an_unknown_model_or_search(ledger, operation):
    run = _admit_ask(ledger)
    ownership = (run.run_id, run.owner_id, run.owner_generation)
    ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST)
    ledger.step(*ownership, operation, _INPUT_DIGEST)
    for identity, digest in (
        (_SECOND_CAPTURE, _INPUT_DIGEST),
        (_ASK_CAPTURE, "wrong"),
        (operation, _INPUT_DIGEST),
    ):
        with pytest.raises(DurableConflictError):
            ledger.exclude_capture(*ownership, identity, digest, "unconfirmed")
    ledger.exclude_capture(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, "unconfirmed")
    assert ledger.has_pending_dispatch(run.run_id, exclude_ask_captures=True)
    with pytest.raises(OutcomeUnknownError):
        ledger.step(*ownership, operation, _INPUT_DIGEST)
    with pytest.raises(DurableConflictError):
        ledger.save_ask_handoff(run, "{}")


@pytest.mark.parametrize("policy", ["durable-ask/1", "durable-ask/2"])
def test_capture_recovery_after_generation_change_keeps_old_policy_behavior(
    ledger, policy
):
    run = _admit_ask(ledger, policy=policy)
    original_owner = (run.run_id, run.owner_id, run.owner_generation)
    ledger.step(*original_owner, _ASK_CAPTURE, _INPUT_DIGEST)
    before = _raw_run(ledger, run.run_id)["operations"][_ASK_CAPTURE]
    ledger.redis.delete(ledger._lease_key(run.run_id))
    next_owner = ledger.claim(run.run_id, "worker-b")
    recovered = (next_owner.run_id, next_owner.owner_id, next_owner.owner_generation)

    with pytest.raises(LeaseLostError):
        ledger.exclude_capture(
            *original_owner, _ASK_CAPTURE, _INPUT_DIGEST, "unconfirmed"
        )
    with pytest.raises(LeaseLostError):
        ledger.step(
            *original_owner, _ASK_CAPTURE, _INPUT_DIGEST, complete=True, output={}
        )
    if policy == "durable-ask/1":
        with pytest.raises(OutcomeUnknownError):
            ledger.step(*recovered, _ASK_CAPTURE, _INPUT_DIGEST)
        with pytest.raises(DurableConflictError):
            ledger.exclude_capture(
                *recovered, _ASK_CAPTURE, _INPUT_DIGEST, "unconfirmed"
            )
    else:
        with pytest.raises(DurableConflictError):
            ledger.step(
                *recovered, _ASK_CAPTURE, _INPUT_DIGEST, complete=True, output={}
            )
        assert ledger.step(*recovered, _ASK_CAPTURE, _INPUT_DIGEST) == (
            True,
            {"ask_excluded": "unconfirmed"},
        )
    assert _raw_run(ledger, run.run_id)["operations"][_ASK_CAPTURE] == before
    assert ledger.has_pending_dispatch(run.run_id, exclude_ask_captures=True) is (
        policy == "durable-ask/1"
    )


@pytest.mark.parametrize("terminal", ["cancel", "delete"])
def test_terminal_state_blocks_late_capture_exclusion(ledger, terminal):
    run = _admit_ask(ledger)
    ownership = (run.run_id, run.owner_id, run.owner_generation)
    ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST)
    getattr(ledger, terminal)(run.run_id)
    with pytest.raises(LeaseLostError):
        ledger.exclude_capture(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, "unconfirmed")
    assert "capture_exclusions" not in _raw_run(ledger, run.run_id)


def test_capture_decision_and_original_intent_survive_backup_restore(ledger):
    run = _admit_ask(ledger)
    ownership = (run.run_id, run.owner_id, run.owner_generation)
    ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST)
    ledger.exclude_capture(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, "skipped")
    original = _raw_run(ledger, run.run_id)["operations"][_ASK_CAPTURE]
    snapshot = ledger.export_snapshot()
    _delete_namespace(ledger.redis, ledger.namespace)
    assert ledger.restore_snapshot(snapshot) == len(snapshot["keys"])

    restored = ledger.claim(run.run_id, "restored")
    assert restored.owner_generation == run.owner_generation + 1
    assert ledger.step(
        restored.run_id,
        restored.owner_id,
        restored.owner_generation,
        _ASK_CAPTURE,
        _INPUT_DIGEST,
    ) == (True, {"ask_excluded": "skipped"})
    assert _raw_run(ledger, run.run_id)["operations"][_ASK_CAPTURE] == original
    assert ledger.has_pending_dispatch(run.run_id)
    assert not ledger.has_pending_dispatch(run.run_id, exclude_ask_captures=True)
    ledger.save_ask_handoff(restored, "{}")


def test_atomic_browser_skip_survives_reclaim_without_recording_dispatch(ledger):
    run = _admit_ask(ledger)
    ownership = (run.run_id, run.owner_id, run.owner_generation)
    key = ledger._run_key(run.run_id)
    ledger.redis.pexpire(key, 4000)
    expected = (True, {"ask_excluded": "skipped"})
    assert (
        ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, skip_browser=True)
        == expected
    )
    assert 0 < ledger.redis.pttl(key) <= 4000
    durable = _raw_run(ledger, run.run_id)
    assert _ASK_CAPTURE not in durable["operations"]
    assert durable["capture_exclusions"] == {
        _ASK_CAPTURE: {"input_digest": _INPUT_DIGEST, "reason": "skipped"}
    }
    assert not ledger.has_pending_dispatch(run.run_id)
    with pytest.raises(DurableConflictError):
        ledger.step(*ownership, _ASK_CAPTURE, "different-input")
    with pytest.raises(DurableConflictError):
        ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, complete=True, output={})

    ledger.redis.delete(ledger._lease_key(run.run_id))
    next_owner = ledger.claim(run.run_id, "worker-b")
    recovered = (next_owner.run_id, next_owner.owner_id, next_owner.owner_generation)
    assert ledger.step(*recovered, _ASK_CAPTURE, _INPUT_DIGEST) == expected
    assert ledger.ask_acquisition_receipts(next_owner) == {}
    ledger.save_ask_handoff(next_owner, "{}")


@pytest.mark.parametrize("state", ["receipt", "owned_intent", "lost_intent"])
def test_browser_skip_reuses_normal_begin_rules_for_existing_operations(ledger, state):
    run = _admit_ask(ledger)
    ownership = (run.run_id, run.owner_id, run.owner_generation)
    ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST)
    if state == "receipt":
        receipt = {"response": {"success": True}}
        ledger.step(
            *ownership, _ASK_CAPTURE, _INPUT_DIGEST, complete=True, output=receipt
        )
        expected = (True, receipt)
    elif state == "owned_intent":
        with pytest.raises(OutcomeUnknownError):
            ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, skip_browser=True)
        assert "capture_exclusions" not in _raw_run(ledger, run.run_id)
        return
    else:
        ledger.redis.delete(ledger._lease_key(run.run_id))
        next_owner = ledger.claim(run.run_id, "worker-b")
        ownership = (
            next_owner.run_id,
            next_owner.owner_id,
            next_owner.owner_generation,
        )
        expected = (True, {"ask_excluded": "unconfirmed"})
    assert (
        ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, skip_browser=True)
        == expected
    )


@pytest.mark.parametrize(
    ("policy", "operation"),
    [
        ("durable-ask/1", _ASK_CAPTURE),
        ("durable-ask/2", _SECOND_CAPTURE),
        ("durable-ask/2", "ask:scrape:invalid:browser"),
        ("durable-ask/2", "ask:model:1"),
    ],
)
def test_atomic_skip_requires_the_current_ask_policy_and_browser_identity(
    ledger, policy, operation
):
    run = _admit_ask(ledger, policy=policy)
    ownership = (run.run_id, run.owner_id, run.owner_generation)
    with pytest.raises(DurableConflictError):
        ledger.step(*ownership, operation, _INPUT_DIGEST, skip_browser=True)
    assert "capture_exclusions" not in _raw_run(ledger, run.run_id)


def test_skips_count_toward_the_ledger_operation_limit(ledger):
    run = _admit_ask(ledger)
    ownership = (run.run_id, run.owner_id, run.owner_generation)
    for number in range(71):
        identity = f"ask:scrape:{number:064x}:browser"
        assert ledger.step(*ownership, identity, _INPUT_DIGEST, skip_browser=True) == (
            True,
            {"ask_excluded": "skipped"},
        )
    assert ledger.step(*ownership, "ask:search", _INPUT_DIGEST) == (False, None)
    with pytest.raises(DurableConflictError):
        ledger.step(*ownership, _ASK_CAPTURE, _INPUT_DIGEST, skip_browser=True)
    with pytest.raises(DurableConflictError):
        ledger.step(*ownership, _SECOND_CAPTURE, _INPUT_DIGEST)
