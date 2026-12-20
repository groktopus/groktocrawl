"""Verify authorization at the public retained-research and archive routes."""

import asyncio
import json
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from agent import auth
from agent.experimental.export_jobs import Exports, UnavailableError
from agent.outputs.artifacts import PrivateDownload
from agent.portal_owner import retained_owner_middleware
from agent.routes import experimental_research, offline_exports
from fastapi import Depends

from common.portal_owner import OWNER_TOKEN_HEADER, SCOPE_PREFIX, SUBJECT_HEADER
from tests.service import test_experimental_research_runs as research_cases
from tests.service.test_experimental_research_runs import (
    _client,
    _wait_for_terminal,
)

pytestmark = pytest.mark.asyncio

research_app = research_cases.app

PREFIX = "/experimental/research/v1"
PORTAL_KEY = {"Authorization": "Bearer fixture-shared-agent-key"}


@pytest.fixture
def portal_headers(monkeypatch, tmp_path, research_app):
    token_file = tmp_path / "owner"
    token_file.write_text("fixture-owner-token-for-agent-bridge\n")
    monkeypatch.setenv("PORTAL_RESEARCH_OWNER_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_OWNERS", "true")
    monkeypatch.setattr(auth, "API_KEY", "fixture-shared-agent-key")
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    research_app.middleware("http")(retained_owner_middleware)
    research_app.include_router(
        offline_exports.router, dependencies=[Depends(auth.verify_api_key)]
    )
    return {
        name: {
            **PORTAL_KEY,
            OWNER_TOKEN_HEADER: token_file.read_text().strip(),
            SUBJECT_HEADER: name,
            "Idempotency-Key": "same-button",
        }
        for name in ("alice", "bob")
    }


async def test_portal_workspace_run_and_artifacts_are_owner_scoped(
    research_app, portal_headers
):
    alice = portal_headers["alice"]
    bob = portal_headers["bob"]
    async with await _client(research_app) as client:
        owned = []
        for headers in (alice, bob):
            # Seed historical retained exercise material before checking the
            # current public authorization boundary. The portal cannot admit
            # process-local fixtures after durable profiles are introduced.
            subject = headers[SUBJECT_HEADER]
            record = experimental_research._RunRecord(
                run_id=str(uuid4()),
                research_id=str(uuid4()),
                scope_id=SCOPE_PREFIX + sha256(subject.encode("ascii")).hexdigest(),
                objective="Same question",
                request_digest="fixture",
            )
            experimental_research._event(record, "accepted", "accepted")
            experimental_research._RUNS[record.run_id] = record
            await experimental_research._execute_run(record)
            owned.append(experimental_research._record_projection(record))

        admitted = await client.post(
            f"{PREFIX}/runs",
            headers={**PORTAL_KEY, "Idempotency-Key": "same-button"},
            json={"objective": "Same question"},
        )
        assert admitted.status_code == 202
        mine, theirs = owned
        legacy = admitted.json()
        assert len({run["run_id"] for run in (mine, theirs, legacy)}) == 3
        status = await _wait_for_terminal(client, mine["run_id"], alice)
        assert status["state"] == "completed"
        listing = await client.get(f"{PREFIX}/workspace", headers=bob)
        assert [row["run_id"] for row in listing.json()["items"]] == [theirs["run_id"]]
        assert listing.headers["cache-control"] == "private, no-store"
        assert (
            await client.get(legacy["status_url"], headers=PORTAL_KEY)
        ).status_code == 200
        assert (
            await client.get(legacy["status_url"], headers=alice)
        ).status_code == 404

        workspace = f"{PREFIX}/workspace/{mine['run_id']}"
        selected = (await client.get(workspace, headers=alice)).json()
        assert "attach" not in selected["actions"]
        assert not selected["document_context"]["available"]
        evidence = selected["evidence"][0]["url"]
        for path in (
            workspace,
            mine["status_url"],
            mine["events_url"],
            status["result"]["manifest_url"],
            *status["result"]["artifacts"].values(),
            evidence,
        ):
            assert (await client.get(path, headers=alice)).status_code == 200
            assert (await client.get(path, headers=bob)).status_code == 404
            assert (await client.get(path, headers=PORTAL_KEY)).status_code == 404

        root = f"{PREFIX}/research/{mine['research_id']}"
        assert (
            await client.post(f"{mine['status_url']}/cancel", headers=bob)
        ).status_code == 404
        action = {"action": "delete", "expected_revision": selected["revision"]}
        assert (
            await client.post(workspace + "/actions", headers=bob, json=action)
        ).status_code == 404
        assert (await client.delete(root, headers=bob)).status_code == 404
        assert (await client.delete(root, headers=alice)).status_code == 202
        assert (await client.get(workspace, headers=alice)).status_code == 410


@pytest.mark.parametrize("extra_progress", [False, True])
async def test_owned_replay_wait_returns_terminal_without_cancelling_worker(
    research_app, portal_headers, monkeypatch, extra_progress
):
    alice = portal_headers["alice"]
    record = experimental_research._RunRecord(
        run_id=str(uuid4()),
        research_id=str(uuid4()),
        scope_id=SCOPE_PREFIX + sha256(b"alice").hexdigest(),
        objective="Wait for a saved answer",
        request_digest="fixture",
        profile="ask",
        execution_mode="live",
    )
    experimental_research._RUNS[record.run_id] = record
    experimental_research._event(record, "accepted", "accepted")
    record.state = "running"
    progress = experimental_research._event(
        record, "progress", "running", stage="acquisition"
    )
    path = f"{PREFIX}/runs/{record.run_id}/events"
    cursor = {**alice, "Last-Event-ID": progress.event_id}
    release = asyncio.Event()
    located = asyncio.Event()
    check_ledger = experimental_research._check_retained_ledger

    def traced_check(checked):
        check_ledger(checked)
        located.set()

    monkeypatch.setattr(experimental_research, "_check_retained_ledger", traced_check)

    async def work():
        await release.wait()
        record.state = "completed"
        experimental_research._event(
            record, "done", "completed", result={"research_id": record.research_id}
        )

    worker = asyncio.create_task(work())
    try:
        async with await _client(research_app) as client:
            # Another worker instance has no local task to wait for.
            response = await client.get(f"{path}?wait_ms=800", headers=cursor)
            assert response.status_code == 200
            assert response.text == ""

            record.task = worker
            unread = await client.get(f"{path}?wait_ms=800", headers=alice)
            assert "event: progress" in unread.text
            assert "event: done" not in unread.text
            unauthorized = await client.get(
                f"{path}?wait_ms=800", headers=portal_headers["bob"]
            )
            assert unauthorized.status_code == 404
            invalid = await client.get(f"{path}?wait_ms=1001", headers=cursor)
            assert invalid.status_code == 422
            foreign = await client.get(
                f"{path}?wait_ms=800", headers={**alice, "Last-Event-ID": "other:2"}
            )
            assert foreign.status_code == 400

            if extra_progress:
                experimental_research._event(
                    record, "progress", "running", stage="sources_pending"
                )
            timed_out = await client.get(f"{path}?wait_ms=1", headers=cursor)
            assert timed_out.status_code == 200
            assert ("event: progress" in timed_out.text) is extra_progress
            assert "event: done" not in timed_out.text
            assert not worker.done()

            located.clear()
            abandoned = asyncio.create_task(
                client.get(f"{path}?wait_ms=800", headers=cursor)
            )
            await asyncio.wait_for(located.wait(), timeout=1)
            abandoned.cancel()
            with pytest.raises(asyncio.CancelledError):
                await abandoned
            assert not worker.done()

            located.clear()
            replay = asyncio.create_task(
                client.get(f"{path}?wait_ms=800", headers=cursor)
            )
            await asyncio.wait_for(located.wait(), timeout=1)
            release.set()
            events = await replay
            assert events.status_code == 200
            assert "event: done" in events.text
            assert ("event: progress" in events.text) is extra_progress
            assert progress.event_id not in events.text
    finally:
        release.set()
        await worker


async def test_direct_ask_stream_waits_for_worker_and_delivers_scoped_presentation(
    research_app, portal_headers, monkeypatch
):
    record = experimental_research._RunRecord(
        run_id=str(uuid4()),
        research_id=str(uuid4()),
        scope_id=SCOPE_PREFIX + sha256(b"alice").hexdigest(),
        objective="Wait for the canonical Ask answer",
        request_digest="fixture",
        profile="ask",
        execution_mode="live",
        state="running",
    )
    saved = {"answer_markdown": "Result [1]", "copy_markdown": "Result with references"}
    read = AsyncMock(
        return_value=SimpleNamespace(run_id=record.run_id, model_dump=lambda **_: saved)
    )
    record.artifact_authority = SimpleNamespace(read_portal_presentation=read)
    record.ask_stream = experimental_research.AskStream(record.run_id)
    record.ask_stream.emit("progress", stage="acquisition")
    experimental_research._RUNS[record.run_id] = record
    path = f"{PREFIX}/runs/{record.run_id}/ask-stream"
    alice = portal_headers["alice"]

    async with await _client(research_app) as client:
        monkeypatch.delenv("FEATURE_PORTAL_RETAINED_RESEARCH_ASK_STREAM", raising=False)
        assert (await client.get(path, headers=alice)).status_code == 404
        monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_ASK_STREAM", "true")
        assert (
            await client.get(path, headers=portal_headers["bob"])
        ).status_code == 404
        assert (await client.get(path, headers=PORTAL_KEY)).status_code == 404
        record.profile = "deep"
        assert (await client.get(path, headers=alice)).status_code == 404
        record.profile = "ask"
        assert read.await_count == 0

        entered = asyncio.Event()
        release = asyncio.Event()
        original_wait = record.ask_stream.wait

        async def trace_wait(worker):
            entered.set()
            return await original_wait(worker)

        monkeypatch.setattr(record.ask_stream, "wait", trace_wait)

        async def work():
            await release.wait()
            record.ask_stream.emit("sources", sources=[{"url": "https://example.org"}])
            record.state = "completed"

        worker = record.task = asyncio.create_task(work())
        try:
            disconnected = asyncio.create_task(client.get(path, headers=alice))
            await asyncio.wait_for(entered.wait(), timeout=2)
            disconnected.cancel()
            with pytest.raises(asyncio.CancelledError):
                await disconnected
            assert not worker.done()

            entered.clear()
            connected = asyncio.create_task(client.get(path, headers=alice))
            await asyncio.wait_for(entered.wait(), timeout=2)
            assert read.await_count == 0
            release.set()
            response = await asyncio.wait_for(connected, timeout=2)
            assert response.headers["cache-control"] == "private, no-store"
            assert response.headers["x-accel-buffering"] == "no"
            frames = response.text.strip().split("\n\n")
            assert [frame.splitlines()[0] for frame in frames] == [
                "event: progress",
                "event: sources",
                "event: answer",
            ]
            payloads = [
                json.loads(frame.splitlines()[1].removeprefix("data: "))
                for frame in frames
            ]
            assert all(payload["run_id"] == record.run_id for payload in payloads)
            assert payloads[-1] == {
                "run_id": record.run_id,
                "research_id": record.research_id,
                "state": "saved",
                "presentation": saved,
            }
            read.assert_awaited_once()
            assert (await client.get(path, headers=alice)).text == response.text
        finally:
            release.set()
            await worker


async def test_delegation_requires_the_bridge_credential_and_fails_closed(
    research_app, portal_headers, monkeypatch
):
    headers = portal_headers["alice"]
    workspace = f"{PREFIX}/workspace"
    async with await _client(research_app) as client:
        for denied in (
            {**PORTAL_KEY, SUBJECT_HEADER: "alice"},
            {**PORTAL_KEY, OWNER_TOKEN_HEADER: headers[OWNER_TOKEN_HEADER]},
            {**headers, OWNER_TOKEN_HEADER: "fixture-denied"},
            {**headers, SUBJECT_HEADER: "alice,bob"},
            {**headers, "X-API-Key": auth.API_KEY},
            {**headers, "Authorization": "Bearer wrong"},
            [*headers.items(), (SUBJECT_HEADER, "bob")],
            [*headers.items(), (OWNER_TOKEN_HEADER, headers[OWNER_TOKEN_HEADER])],
            [*headers.items(), ("Authorization", PORTAL_KEY["Authorization"])],
        ):
            response = await client.get(workspace, headers=denied)
            assert response.status_code == 403
            assert response.headers["cache-control"] == "private, no-store"
        assert (await client.get("/v2/activity", headers=headers)).status_code == 404
        monkeypatch.delenv("PORTAL_RESEARCH_OWNER_TOKEN_FILE")
        assert (await client.get(workspace, headers=headers)).status_code == 403
        monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_OWNERS", "false")
        assert (await client.get(workspace, headers=headers)).status_code == 404
        assert (await client.get(workspace, headers=PORTAL_KEY)).status_code == 200


async def test_portal_export_status_retry_and_download_require_the_same_owner(
    research_app, portal_headers, monkeypatch, tmp_path
):
    for flag in ("DURABLE", "POSTGRES_ARTIFACTS"):
        monkeypatch.setenv(f"FEATURE_EXPERIMENTAL_RESEARCH_{flag}", "true")
    target = PrivateDownload("fixture", tmp_path / "artifacts", 1024)
    research_app.state.output_service = SimpleNamespace(artifact_destination=target)
    research_app.state.research_postgres_dsn = "fixture"
    create_job = Mock(return_value=False)
    research_app.state.job_store = SimpleNamespace(create_job=create_job)
    export_id, job_id, run_id = uuid4(), uuid4(), uuid4()
    bundle = target.store(export_id, b"fixture archive")
    owning_scope = None

    async def admit(_self, scope, run, *_args):
        nonlocal owning_scope
        assert run == run_id
        if owning_scope is not None and scope != owning_scope:
            raise UnavailableError()
        owning_scope = scope
        return export_id, job_id, True

    async def status(_self, scope, identity, _revision):
        if scope != owning_scope or identity != export_id:
            raise UnavailableError()
        return {
            "export_id": export_id,
            "run_id": run_id,
            "selection": "{}",
            "generation": 1,
            "delivery": "available",
            "expires_at": "fixture",
            "omissions": [],
            "failure": None,
            "size": bundle.size,
            "digest": bundle.digest,
        }

    monkeypatch.setattr(Exports, "admit", admit)
    monkeypatch.setattr(Exports, "status", status)
    alice = portal_headers["alice"]
    bob = portal_headers["bob"]
    async with await _client(research_app) as client:
        endpoint = f"{PREFIX}/exports"
        response = await client.post(
            endpoint, headers=alice, json={"run_id": str(run_id)}
        )
        assert response.status_code == 202
        assert create_job.call_args.args[1]["portal_owned"] is True
        saved = response.json()["status_url"]
        assert (await client.get(saved, headers=alice)).status_code == 200
        download = await client.get(saved + "/download", headers=alice)
        assert download.content == b"fixture archive"
        assert download.headers["cache-control"] == "private, no-store"

        for denied in (bob, {**PORTAL_KEY, "Idempotency-Key": "same-button"}):
            assert (await client.get(saved, headers=denied)).status_code == 404
            assert (
                await client.get(saved + "/download", headers=denied)
            ).status_code == 404
            assert (
                await client.post(saved + "/retry", headers=denied, json={})
            ).status_code == 404
        assert (
            await client.post(endpoint, headers=bob, json={"run_id": str(run_id)})
        ).status_code == 404
        assert create_job.call_count == 1
        assert (
            await client.post(saved + "/retry", headers=alice, json={})
        ).status_code == 202


async def test_direct_ask_displays_pending_handoff_during_publication(monkeypatch):
    from starlette.requests import Request

    run_id, research_id = str(uuid4()), str(uuid4())
    record = experimental_research._RunRecord(
        run_id,
        research_id,
        "owner",
        "question",
        "digest",
        state="running",
        profile="ask",
        execution_mode="live",
    )
    draft = {"answer_markdown": "Finding [1].", "copy_markdown": "Finding [1].\n"}
    handoff = SimpleNamespace(ask_handoff=json.dumps({"presentation": draft}))
    committed = {**draft, "schema_version": "portal-research-result/1"}
    read = AsyncMock(
        return_value=SimpleNamespace(run_id=run_id, model_dump=lambda **_: committed)
    )
    record.artifact_authority = SimpleNamespace(read_portal_presentation=read)

    monkeypatch.setattr(experimental_research, "_require_runs", lambda: None)
    monkeypatch.setattr(experimental_research, "portal_scope", lambda _: "owner")
    monkeypatch.setattr(
        experimental_research,
        "_select_workspace_record",
        AsyncMock(return_value=record),
    )
    monkeypatch.setattr(
        experimental_research,
        "_check_retained_ledger",
        lambda _: handoff if record.state == "running" else None,
    )
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_ASK_STREAM", "true")

    response = await experimental_research.stream_portal_ask(
        run_id, Request({"type": "http"})
    )
    stream = response.body_iterator
    async with record.lock:
        early = await asyncio.wait_for(anext(stream), timeout=1)
        assert early.startswith("event: answer\n")
        payload = json.loads(early.splitlines()[1].removeprefix("data: "))
        assert payload["state"] == "saving"
        assert payload["presentation"] == draft
        read.assert_not_awaited()
        record.state = "completed"
    saved = await asyncio.wait_for(anext(stream), timeout=1)
    assert saved.startswith("event: saved\n")
    payload = json.loads(saved.splitlines()[1].removeprefix("data: "))
    assert payload["state"] == "saved"
    assert payload["presentation"] == committed
    read.assert_awaited_once()
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
