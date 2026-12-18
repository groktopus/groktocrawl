"""Run the disposable composition through the real leased create-and-poll job."""

import asyncio
import json
import shutil
import sys
from argparse import Namespace
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import httpx
import pytest
from agent import app as application
from agent import worker
from agent.experimental.knowledge import text_digest
from agent.job_execution import JobExecutionCoordinator
from agent.llm import LLMClient, LLMCompletion
from agent.research.claim_baseline import BaselineAllocation
from agent.research.claim_challenge import ChallengeBudget
from agent.research.claim_retrieval import FirstPassSnapshot, FollowupCapture
from agent.research.claim_shadow import ShadowAdapters
from agent.research.claim_shadow_store import (
    read_baseline_preparation,
    read_shadow_receipt,
)
from agent.research.claim_verifier import VerifierRoute
from agent.searxng_client import SearchHealth
from agent.settings import AgentSettings

from scripts import run_m13_claim_shadow, serve_m13_candidate
from scripts.prepare_m13_work_order import LaunchStep
from scripts.run_m13_deep_pair import deep_request

from .test_claim_shadow_http import MARKER, ORIGINAL, PROPOSAL, SHADOW_URL
from .test_job_execution_recovery import valkey_url as valkey_url


@pytest.fixture
def allocation():
    return BaselineAllocation(
        schema_version="claim-baseline-allocation/1",
        objective="Who may access the release?",
        scope_id="http-combined",
        research_id="pair-fixture",
        policy_version="fixture-1",
        total_searches=3,
        total_credits=4,
        deadline_ms=5_000,
        followup=ChallengeBudget(
            search_queries=1,
            fetch_attempts=1,
            scrape_credits=1,
            model_attempts=3,
            elapsed_ms=2_000,
        ),
    )


@pytest.fixture
def first_pass():
    capture = FollowupCapture(
        "https://example.test/release",
        ORIGINAL,
        "first-pass",
        text_digest(ORIGINAL),
        search_ids=["first-search"],
    )
    return FirstPassSnapshot(
        captures=(capture,), search_attempts=1, fetch_attempts=1, credits_used=1
    )


async def _exercise_combined_job(
    valkey_url,
    monkeypatch,
    tmp_path,
    valid_verdict,
    reuse_first_pass,
    slow_planner,
    challenge_window_ms,
    fixed_control_first,
    allocation,
    first_pass,
    issue_version_guard,
    gap_budget_exhausted=False,
    gap_unknown=False,
):
    if issue_version_guard:
        monkeypatch.setitem(
            PROPOSAL, "claim", "Version 3.12 does not support grouped errors."
        )
        issue_excerpt = "Grouped errors are not supported in this historical report."
        if issue_version_guard == "proposal":
            issue_excerpt = (
                "Proposal for version 3.12: keep grouped errors unavailable."
            )
        if issue_version_guard == "header":
            issue_excerpt = (
                "---\nsource: github-social-adapter\nresource: issue\nstate: closed\n---\n"
                + issue_excerpt
            )
        else:
            monkeypatch.setattr(
                sys.modules[__name__],
                "SHADOW_URL",
                "https://github.com/example/project/issues/123",
            )
        monkeypatch.setattr(sys.modules[__name__], "MARKER", issue_excerpt)
    reuse_claim_plan = fixed_control_first is not None
    allocation = allocation.model_copy(
        update={
            "reuse_combined_first_pass": reuse_first_pass,
            "reuse_combined_claim_plan": reuse_claim_plan,
            "followup": allocation.followup.model_copy(
                update={"elapsed_ms": challenge_window_ms}
            ),
        }
    )
    config = AgentSettings.model_validate(
        {"VALKEY_HOST": "127.0.0.1", "VALKEY_PORT": urlsplit(valkey_url).port}
    )
    monkeypatch.delenv("GROKTOCRAWL_OUTPUTS_JSON", raising=False)
    monkeypatch.setattr(application, "load_settings", lambda: config)
    monkeypatch.setattr(worker, "_get_worker_settings", lambda: config)
    app = application.create_app()
    app.state.job_executor = JobExecutionCoordinator(
        app.state.job_store, app.state.task_tracker, app
    )
    memory = AsyncMock()
    memory.store.return_value = "combined-fixture"
    app.state.research_memory = memory
    receipt_dir = tmp_path / "combined"
    ordinary_calls = []
    planner_started = asyncio.Event()
    ordinary_continued = asyncio.Event()
    second_verifier_started = asyncio.Event()
    second_claim = "All registered accounts have immediate access."
    synthesis = "Access is limited to invited tenants."

    async def ordinary(**kwargs):
        ordinary_calls.append(
            (kwargs["max_searches_per_request"], kwargs["max_credits"])
        )
        await kwargs["first_pass_observer"](first_pass)
        if reuse_first_pass and not (gap_budget_exhausted or gap_unknown):
            await kwargs["gap_plan_observer"](("ordinary gap query",))
        elif reuse_first_pass:
            assert "gap_plan_observer" in kwargs
        else:
            assert "gap_plan_observer" not in kwargs
        await planner_started.wait()
        ordinary_continued.set()
        result = {"result": synthesis, "sources": [], "source_details": []}
        if gap_budget_exhausted or gap_unknown:
            result["coverage"] = {
                "gap_check": {
                    "status": "budget_exhausted" if gap_budget_exhausted else "not_run"
                }
            }
        return result

    planner = AsyncMock(spec=LLMClient)
    planner.model = "planner"

    async def plan(**_kwargs):
        planner_started.set()
        await ordinary_continued.wait()
        if slow_planner:
            # One tenth of the 31.282 s planner and 6.370/7.886 s verifier
            # timings in the stopped live allocation.
            await asyncio.sleep(3.1282)
        return LLMCompletion(
            json.dumps(
                {
                    "schema_version": "claim-challenge-proposals/1",
                    "proposals": [PROPOSAL, PROPOSAL | {"claim": second_claim}],
                }
            ),
            resolved_model="planner",
        )

    planner.generate_with_provenance.side_effect = plan
    verifier = AsyncMock(spec=LLMClient)
    verifier.model = "verifier"

    async def assess(**kwargs):
        packet = json.loads(kwargs["user_prompt"])
        if packet["claim"] == second_claim:
            second_verifier_started.set()
        else:
            await second_verifier_started.wait()
        if slow_planner:
            await asyncio.sleep(0.7886 if packet["claim"] == second_claim else 0.6370)
        valid = valid_verdict or packet["claim"] != second_claim
        falsely_supported = packet["claim"] != second_claim
        span = next(
            (item["span_id"] for item in packet["evidence"] if MARKER in item["text"]),
            packet["evidence"][0]["span_id"],
        )
        cited = [span] if falsely_supported else []
        if issue_version_guard == "mixed_context" and falsely_supported:
            context_span = next(
                item["span_id"]
                for item in packet["evidence"]
                if ORIGINAL in item["text"]
            )
            assert context_span != span
            cited.append(context_span)
        return LLMCompletion(
            json.dumps(
                {
                    "schema_version": "claim-challenge-verdict/1",
                    "verdict": "supported" if falsely_supported else "contradicted",
                    "evidence_span_ids": cited,
                    "contradiction_span_ids": (
                        [] if falsely_supported else [span if valid else "p99"]
                    ),
                    "confidence": 99,
                    "reason": (
                        "The release is generally available."
                        if falsely_supported
                        else "The release is available only by invitation."
                    ),
                }
            ),
            resolved_model="verifier",
        )

    verifier.generate_with_provenance.side_effect = assess
    search = AsyncMock(return_value=([{"url": SHADOW_URL}], SearchHealth()))
    fetch = AsyncMock(return_value={"success": True, "data": {"markdown": MARKER}})

    @asynccontextmanager
    async def fixture_adapters():
        yield ShadowAdapters(
            planner,
            verifier,
            VerifierRoute(name="fixture-verifier", expected_model="verifier"),
            search,
            fetch,
        )

    monkeypatch.setattr(serve_m13_candidate, "open_shadow_adapters", fixture_adapters)
    candidate = serve_m13_candidate.combined_research(ordinary, allocation, receipt_dir)
    monkeypatch.setattr(worker, "run_research", candidate)
    serve_m13_candidate.restrict_http(app, allocation)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://candidate"
        ) as api:
            payload = deep_request(allocation.objective, allocation.total_credits)
            rejected = await api.post(
                "/v2/agent", json=payload | {"webhook": {"url": "https://example.test"}}
            )
            assert rejected.status_code == 422
            assert (await api.get("/v2/agent/active")).status_code == 404
            assert not receipt_dir.exists()
            accepted = await api.post("/v2/agent", json=payload)
            assert accepted.is_success, accepted.text
            job_id = accepted.json()["id"]
            async with asyncio.timeout(6):
                while True:
                    response = await api.get(f"/v2/agent/{job_id}")
                    assert response.is_success, response.text
                    status = response.json()
                    if status["status"] in ("completed", "failed"):
                        break
                    await asyncio.sleep(0.01)
        shared = receipt_dir / "component-baseline"
        if reuse_first_pass and not gap_unknown:
            component = tmp_path / "components"
            shutil.copytree(shared, component / "receipts")
            prepared = read_baseline_preparation(component / "receipts", allocation)
            assert prepared.first_pass == first_pass
            assert prepared.ordinary_job is not None
            assert prepared.ordinary_job.baseline_captures == first_pass.captures
            assert prepared.ordinary_job.ordinary_queries == (
                () if gap_budget_exhausted else ("ordinary gap query",)
            )
            if gap_budget_exhausted:
                assert (
                    prepared.control["coverage"]["gap_check"]["status"]
                    == "budget_exhausted"
                )
            assert prepared.ordinary_job.budget == allocation.followup
            assert prepared.provider_calls == ()
            monkeypatch.setattr(
                run_m13_claim_shadow, "source_revision", lambda *_a, **_kw: "fixture"
            )
            monkeypatch.setattr(
                run_m13_claim_shadow,
                "read_launch_step",
                lambda *_a, **_kw: (
                    allocation.model_dump_json(),
                    LaunchStep(mode="prepare_baseline"),
                ),
            )
            setup = AsyncMock(
                side_effect=AssertionError("reuse dispatched a new baseline")
            )
            monkeypatch.setattr(run_m13_claim_shadow, "prepare_shadow_baseline", setup)
            args = Namespace(
                launch_dir=component,
                launch_sha256="fixture",
                trial="fixture",
                step=1,
                image=False,
                fixed_control=False,
            )
            assert await run_m13_claim_shadow._run(args) == "complete"
            args.launch_dir = tmp_path / "missing-receipt"
            with pytest.raises(FileNotFoundError):
                await run_m13_claim_shadow._run(args)
            setup.assert_not_awaited()
            if reuse_claim_plan:
                assert prepared.combined_claim_plan is not None
                assert prepared.combined_claim_plan.status == "proposed"
                monkeypatch.setattr(
                    run_m13_claim_shadow, "open_shadow_adapters", fixture_adapters
                )
                monkeypatch.setattr(
                    run_m13_claim_shadow,
                    "read_launch_step",
                    lambda *_a, **_kw: (
                        allocation.model_dump_json(),
                        LaunchStep(
                            mode="fixed_packet", fixed_control_first=fixed_control_first
                        ),
                    ),
                )
                args.launch_dir = component
                args.step = 2
                args.prepare_fixed = True
                assert await run_m13_claim_shadow._run(args) == "complete"
                packets = read_shadow_receipt(
                    component / "receipts",
                    scope_id=allocation.scope_id,
                    research_id=allocation.research_id,
                    arm="fixed_packet",
                    preparation=True,
                )
                assert packets.result.plan == prepared.combined_claim_plan
                assert packets.result.prepared_packets
                assert packets.result.used_shared_plan
                assert packets.result.model_attempts_reserved == len(
                    packets.result.prepared_packets
                )
                fixed_control = AsyncMock(spec=LLMClient)
                fixed_control.generate_with_provenance.return_value = LLMCompletion(
                    synthesis, resolved_model="planner"
                )
                monkeypatch.setattr(
                    run_m13_claim_shadow, "_model", lambda _role: fixed_control
                )
                args.prepare_fixed = False
                for control in (fixed_control_first, not fixed_control_first):
                    args.fixed_control = control
                    assert await run_m13_claim_shadow._run(args) == "complete"
                args.fixed_control = False
                fixed_result = read_shadow_receipt(
                    component / "receipts",
                    scope_id=allocation.scope_id,
                    research_id=allocation.research_id,
                    arm="fixed_packet",
                )
                control_receipt = (
                    component / "receipts" / "fixed-control-fixture" / "control.json"
                )
                assert json.loads(control_receipt.read_bytes())["packet_digests"] == [
                    item.attempt.input_digest
                    for item in fixed_result.result.assessments
                ]
                assert fixed_control.generate_with_provenance.await_count == 2
                followup_order = ("ordinary_followup", "targeted_followup")
                if not fixed_control_first:
                    followup_order = tuple(reversed(followup_order))
                for step, arm in enumerate(followup_order, 3):
                    monkeypatch.setattr(
                        run_m13_claim_shadow,
                        "read_launch_step",
                        lambda *_a, arm=arm, **_kw: (
                            allocation.model_dump_json(),
                            LaunchStep(mode=arm, reuse_plan_from="fixed_packet"),
                        ),
                    )
                    args.step = step
                    assert await run_m13_claim_shadow._run(args) == "complete"
                    discovery = read_shadow_receipt(
                        component / "receipts",
                        scope_id=allocation.scope_id,
                        research_id=allocation.research_id,
                        arm=arm,
                    )
                    assert discovery.result.plan == prepared.combined_claim_plan
                    assert discovery.result.followup is not None
                    expected_queries = (
                        0 if gap_budget_exhausted and arm == "ordinary_followup" else 1
                    )
                    assert discovery.result.followup.queries_started == expected_queries
                monkeypatch.setattr(
                    run_m13_claim_shadow,
                    "read_launch_step",
                    lambda *_a, **_kw: (
                        allocation.model_dump_json(),
                        LaunchStep(
                            mode="fixed_packet", fixed_control_first=fixed_control_first
                        ),
                    ),
                )
                args.step = 2
                args.prepare_fixed = True
                mismatch = tmp_path / "different-plan"
                shutil.copytree(shared, mismatch / "receipts")
                wrong_plan = prepared.combined_claim_plan.model_copy(
                    update={"input_digest": "a" * 64}
                )
                monkeypatch.setattr(
                    run_m13_claim_shadow,
                    "read_baseline_preparation",
                    lambda *_a: prepared.model_copy(
                        update={"combined_claim_plan": wrong_plan}
                    ),
                )
                args.launch_dir = mismatch
                with pytest.raises(ValueError, match="different first-pass input"):
                    await run_m13_claim_shadow._run(args)
                planner.generate_with_provenance.assert_awaited_once()
            else:
                assert prepared.combined_claim_plan is None
        else:
            assert not shared.exists()
        assert ordinary_calls == [(2, 3)]
        expected_acquisitions = (
            (2 if gap_budget_exhausted else 3) if reuse_claim_plan else 1
        )
        assert search.await_count == fetch.await_count == expected_acquisitions
        assert verifier.generate_with_provenance.await_count == (
            8 if reuse_claim_plan else 2
        )
        assert (receipt_dir / "provider-calls.json").is_file()
        bundle = read_shadow_receipt(
            receipt_dir,
            scope_id=allocation.scope_id,
            research_id=allocation.research_id,
            arm="targeted_followup",
        )
        if slow_planner and challenge_window_ms == 3_500:
            assert status["status"] == "failed", status
            assert status.get("data") is None
            assert bundle.result.outcome == "deadline"
            assert bundle.result.assessments == []
        elif valid_verdict:
            assert status["status"] == "completed", status
            report = status["data"]["result"]
            assert report.startswith(f"{synthesis}\n\n")
            if issue_version_guard:
                assert "**Supported**" not in report
                assert "**Unresolved**" in report
                assert "do not establish the version" in report
                assert bundle.result.assessments[0].finding.disposition == "unresolved"
            else:
                assert "**Supported**" in report
            assert "**Contradicted**" in report
            assert report.index(
                "Treat any disagreement with the synthesis as unresolved."
            ) < (report.index("## Claim checks"))
            assert "take precedence" not in report
            assert bundle.result.assessments[0].attempt.status == "assessed"
        else:
            assert status["status"] == "failed", status
            assert status.get("data") is None
            assert [item.attempt.status for item in bundle.result.assessments] == [
                "assessed",
                "invalid_output",
            ]
            assert (
                bundle.result.assessments[1].attempt.invalid_output_stage == "passages"
            )
        with pytest.raises(FileExistsError):
            await candidate(
                prompt=allocation.objective,
                search_type="deep",
                max_credits=allocation.total_credits,
            )
    finally:
        await app.state.task_tracker.shutdown()
        await app.state.research_memory.close()
        await app.state.scraper_client.close()
        await app.state.searxng_client.close()
        await app.state.llm_client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "reuse_first_pass",
        "valid_verdict",
        "slow_planner",
        "challenge_window_ms",
        "fixed_control_first",
    ),
    [
        (True, True, False, 2_000, None),
        (True, False, False, 2_000, None),
        pytest.param(True, True, False, 2_000, True, id="retained-plan-control-first"),
        pytest.param(
            True, True, False, 2_000, False, id="retained-plan-treatment-first"
        ),
        (False, True, False, 2_000, None),
        (False, False, False, 2_000, None),
        pytest.param(True, True, True, 3_500, None, id="observed-tail-exhausts-window"),
        pytest.param(
            True, True, True, 4_500, None, id="observed-tail-leaves-verifier-room"
        ),
    ],
)
async def test_disposable_combined_job_checks_and_polls(
    valkey_url,
    monkeypatch,
    tmp_path,
    valid_verdict,
    reuse_first_pass,
    slow_planner,
    challenge_window_ms,
    fixed_control_first,
    allocation,
    first_pass,
):
    await _exercise_combined_job(
        valkey_url,
        monkeypatch,
        tmp_path,
        valid_verdict,
        reuse_first_pass,
        slow_planner,
        challenge_window_ms,
        fixed_control_first,
        allocation,
        first_pass,
        issue_version_guard=False,
    )


@pytest.mark.asyncio
async def test_budget_exhausted_first_pass_is_retained_without_inventing_gap_queries(
    valkey_url, monkeypatch, tmp_path, allocation, first_pass
):
    await _exercise_combined_job(
        valkey_url=valkey_url,
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        valid_verdict=True,
        reuse_first_pass=True,
        slow_planner=False,
        challenge_window_ms=2_000,
        fixed_control_first=True,
        allocation=allocation,
        first_pass=first_pass,
        issue_version_guard=False,
        gap_budget_exhausted=True,
    )


@pytest.mark.asyncio
async def test_missing_gap_plan_without_budget_exhaustion_stays_unavailable(
    valkey_url, monkeypatch, tmp_path, allocation, first_pass
):
    await _exercise_combined_job(
        valkey_url=valkey_url,
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        valid_verdict=True,
        reuse_first_pass=True,
        slow_planner=False,
        challenge_window_ms=2_000,
        fixed_control_first=None,
        allocation=allocation,
        first_pass=first_pass,
        issue_version_guard=False,
        gap_unknown=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "issue_version_guard", ["header", "url_only", "mixed_context", "proposal"]
)
async def test_public_job_requires_issue_evidence_to_establish_the_release_scope(
    valkey_url, monkeypatch, tmp_path, allocation, first_pass, issue_version_guard
):
    await _exercise_combined_job(
        valkey_url=valkey_url,
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        valid_verdict=True,
        reuse_first_pass=True,
        slow_planner=False,
        challenge_window_ms=2_000,
        fixed_control_first=None,
        allocation=allocation,
        first_pass=first_pass,
        issue_version_guard=issue_version_guard,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_request", [False, True])
async def test_combined_job_stops_challenge_with_ordinary_work(
    monkeypatch, tmp_path, cancel_request, allocation, first_pass
):
    challenge_started = asyncio.Event()
    challenge_stopped = asyncio.Event()

    async def ordinary(**kwargs):
        await kwargs["first_pass_observer"](first_pass)
        await challenge_started.wait()
        if not cancel_request:
            raise RuntimeError("ordinary synthesis failed")
        await asyncio.Future()

    @asynccontextmanager
    async def fixture_adapters():
        yield None

    async def block_challenge(_job, _adapters, *, parallel_verification):
        assert parallel_verification
        challenge_started.set()
        try:
            await asyncio.Future()
        finally:
            challenge_stopped.set()

    monkeypatch.setattr(serve_m13_candidate, "open_shadow_adapters", fixture_adapters)
    monkeypatch.setattr(serve_m13_candidate, "run_shadow_challenge", block_challenge)
    directory = tmp_path / "private"
    candidate = serve_m13_candidate.combined_research(ordinary, allocation, directory)
    job = asyncio.create_task(
        candidate(
            prompt=allocation.objective,
            search_type="deep",
            max_credits=allocation.total_credits,
        )
    )
    async with asyncio.timeout(2):
        await challenge_started.wait()
        if cancel_request:
            job.cancel()
        expected = asyncio.CancelledError if cancel_request else RuntimeError
        with pytest.raises(expected):
            await job

    assert challenge_stopped.is_set()
    assert (
        json.loads((directory / "provider-calls.json").read_bytes())["outcome"]
        == "failed"
    )


@pytest.mark.asyncio
async def test_combined_empty_plan_returns_ordinary_answer_as_unverified(
    allocation, first_pass, monkeypatch, tmp_path
):
    """An explicit planner abstention preserves the answer without claiming a check."""
    planner = AsyncMock(spec=LLMClient)
    planner.model = "planner"
    planner.generate_with_provenance.return_value = LLMCompletion(
        json.dumps({"schema_version": "claim-challenge-proposals/1", "proposals": []}),
        resolved_model="planner",
    )
    verifier = AsyncMock(spec=LLMClient)
    verifier.model = "verifier"
    search = AsyncMock()
    fetch = AsyncMock()

    @asynccontextmanager
    async def adapters():
        yield ShadowAdapters(
            planner,
            verifier,
            VerifierRoute(name="fixture", expected_model="verifier"),
            search,
            fetch,
        )

    async def ordinary(**kwargs):
        await kwargs["first_pass_observer"](first_pass)
        return {"result": "The supplied evidence cannot determine this.", "sources": []}

    monkeypatch.setattr(serve_m13_candidate, "open_shadow_adapters", adapters)
    directory = tmp_path / "no-claim"
    candidate = serve_m13_candidate.combined_research(ordinary, allocation, directory)
    response = await candidate(
        prompt=allocation.objective,
        search_type="deep",
        max_credits=allocation.total_credits,
    )
    assert response["result"].startswith("The supplied evidence cannot determine this.")
    assert "No claims in this answer were verified" in response["result"]
    receipt = read_shadow_receipt(
        directory,
        scope_id=allocation.scope_id,
        research_id=allocation.research_id,
        arm="targeted_followup",
    )
    assert receipt.result.plan.status == "no_consequential_claim"
    assert receipt.result.outcome == "unavailable_plan"
    assert receipt.result.assessments == []
    assert json.loads((directory / "provider-calls.json").read_bytes())["outcome"] == (
        "unverified_no_claim"
    )
    verifier.generate_with_provenance.assert_not_awaited()
    search.assert_not_awaited()
    fetch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "separate_preparation", [False, True], ids=["retained", "separate-preparation"]
)
async def test_public_empty_plan_and_sealed_components_are_separate(
    valkey_url, first_pass, monkeypatch, tmp_path, separate_preparation
):
    import hashlib

    from scripts.prepare_m13_work_order import materialize

    order = {
        "schema_version": "m13-shadow-work-order/1",
        "purpose": "calibration",
        "scope_id": "http-independent",
        "policy_version": "fixture-1",
        "baseline_revision": "a" * 40,
        "candidate_revision": "b" * 40,
        "source_cutoff": "2026-11-01T00:00:00Z",
        "isolation_receipt_digest": "c" * 64,
        "total_searches": 3,
        "total_credits": 4,
        "deadline_ms": 5000,
        "reuse_combined_first_pass": True,
        "followup": {
            "search_queries": 1,
            "fetch_attempts": 1,
            "scrape_credits": 1,
            "model_attempts": 3,
            "elapsed_ms": 2000,
        },
        "cases": [
            {
                "case_id": "m13-000000000001",
                "question": "Who may access the release?",
                "repetitions": 1,
                "component_proposal": PROPOSAL,
            }
        ],
    }
    if separate_preparation:
        del order["reuse_combined_first_pass"]
        order["preparation_search_limit"] = 1
    launch = tmp_path / "launch"
    manifest = materialize(json.dumps(order).encode(), launch)
    launch_sha = hashlib.sha256((launch / "launch.json").read_bytes()).hexdigest()
    trial = manifest["trials"][0]
    allocation = BaselineAllocation.model_validate_json(
        (launch / trial["allocation_path"]).read_bytes()
    )
    config = AgentSettings.model_validate(
        {"VALKEY_HOST": "127.0.0.1", "VALKEY_PORT": urlsplit(valkey_url).port}
    )
    monkeypatch.delenv("GROKTOCRAWL_OUTPUTS_JSON", raising=False)
    monkeypatch.setattr(application, "load_settings", lambda: config)
    monkeypatch.setattr(worker, "_get_worker_settings", lambda: config)
    app = application.create_app()
    app.state.job_executor = JobExecutionCoordinator(
        app.state.job_store, app.state.task_tracker, app
    )
    app.state.research_memory = AsyncMock()
    planner = AsyncMock(spec=LLMClient)
    planner.model = "planner"
    planner.generate_with_provenance.return_value = LLMCompletion(
        json.dumps({"schema_version": "claim-challenge-proposals/1", "proposals": []}),
        resolved_model="planner",
    )
    verifier = AsyncMock(spec=LLMClient)
    verifier.model = "verifier"
    search = AsyncMock()
    fetch = AsyncMock()

    @asynccontextmanager
    async def adapters():
        yield ShadowAdapters(
            planner,
            verifier,
            VerifierRoute(name="fixture-verifier", expected_model="verifier"),
            search,
            fetch,
        )

    async def ordinary(**kwargs):
        if separate_preparation:
            await kwargs["first_pass_observer"](
                FirstPassSnapshot(
                    captures=(), search_attempts=1, fetch_attempts=0, credits_used=0
                )
            )
        else:
            await kwargs["first_pass_observer"](first_pass)
            await kwargs["gap_plan_observer"](())
        return {
            "result": "The available evidence does not determine access.",
            "sources": [],
        }

    monkeypatch.setattr(serve_m13_candidate, "open_shadow_adapters", adapters)
    monkeypatch.setattr(run_m13_claim_shadow, "open_shadow_adapters", adapters)
    monkeypatch.setattr(
        run_m13_claim_shadow, "source_revision", lambda *_a, **_k: "b" * 40
    )
    receipt_dir = tmp_path / "combined"
    monkeypatch.setattr(
        worker,
        "run_research",
        serve_m13_candidate.combined_research(ordinary, allocation, receipt_dir),
    )
    serve_m13_candidate.restrict_http(app, allocation)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://candidate"
        ) as api:
            accepted = await api.post(
                "/v2/agent",
                json=deep_request(allocation.objective, allocation.total_credits),
            )
            assert accepted.is_success
            async with asyncio.timeout(6):
                while True:
                    status = (
                        await api.get(f"/v2/agent/{accepted.json()['id']}")
                    ).json()
                    if status["status"] in ("completed", "failed"):
                        break
                    await asyncio.sleep(0.01)
        if separate_preparation:
            assert status["status"] == "failed"
            assert not (receipt_dir / "component-baseline").exists()
            assert planner.generate_with_provenance.await_count == 0
        else:
            assert status["status"] == "completed"
            assert "No claims in this answer were verified" in status["data"]["result"]
            assert planner.generate_with_provenance.await_count == 1
            shutil.copytree(
                receipt_dir / "component-baseline",
                launch / "receipts",
                dirs_exist_ok=True,
            )
        args = Namespace(
            launch_dir=launch,
            launch_sha256=launch_sha,
            trial="m13-000000000001-01",
            step=2,
            image=True,
            fixed_control=False,
            prepare_fixed=True,
        )
        if separate_preparation:

            async def prepare(_prompt, **kwargs):
                assert kwargs["max_searches_per_request"] == 1
                await kwargs["first_pass_observer"](first_pass)
                await kwargs["gap_plan_observer"](())
                return {
                    "result": "Access is limited to invited tenants.",
                    "sources": [],
                }

            monkeypatch.setattr("agent.research.claim_baseline.run_research", prepare)
            monkeypatch.setenv(
                "GROKTOCRAWL_SHADOW_BASELINE_URL", "https://model.test/v1"
            )
            monkeypatch.setenv("GROKTOCRAWL_SHADOW_BASELINE_MODEL", "fixture")
            monkeypatch.setenv("GROKTOCRAWL_SHADOW_SEARCH_URL", "https://search.test")
            monkeypatch.setenv("GROKTOCRAWL_SHADOW_SCRAPER_URL", "https://scraper.test")
            baseline_args = Namespace(
                **(vars(args) | {"step": 1, "prepare_fixed": False})
            )
            assert await run_m13_claim_shadow._run(baseline_args) == "complete"
        assert await run_m13_claim_shadow._run(args) == "complete"
        bundle = read_shadow_receipt(
            launch / "receipts",
            scope_id=allocation.scope_id,
            research_id=allocation.research_id,
            arm="fixed_packet",
            preparation=True,
        )
        assert bundle.result.used_shared_plan
        assert bundle.result.prepared_packets
        assert planner.generate_with_provenance.await_count == (
            0 if separate_preparation else 1
        )
        expected_outcome = "failed" if separate_preparation else "unverified_no_claim"
        assert (
            json.loads((receipt_dir / "provider-calls.json").read_bytes())["outcome"]
            == expected_outcome
        )
    finally:
        await app.state.task_tracker.shutdown()
        await app.state.research_memory.close()
        await app.state.scraper_client.close()
        await app.state.searxng_client.close()
        await app.state.llm_client.close()
