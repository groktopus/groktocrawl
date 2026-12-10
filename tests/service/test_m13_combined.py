"""Run the disposable composition through the real leased create-and-poll job."""

import asyncio
import json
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
from agent.research.claim_shadow_store import read_shadow_receipt
from agent.research.claim_verifier import VerifierRoute
from agent.searxng_client import SearchHealth
from agent.settings import AgentSettings

from scripts import serve_m13_candidate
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


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_verdict", [True, False])
async def test_disposable_combined_job_checks_and_polls(
    valkey_url, monkeypatch, tmp_path, valid_verdict, allocation, first_pass
):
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
        await planner_started.wait()
        ordinary_continued.set()
        return {"result": synthesis, "sources": [], "source_details": []}

    planner = AsyncMock(spec=LLMClient)
    planner.model = "planner"

    async def plan(**_kwargs):
        planner_started.set()
        await ordinary_continued.wait()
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
        valid = valid_verdict or packet["claim"] != second_claim
        falsely_supported = packet["claim"] != second_claim
        span = next(
            item["span_id"] for item in packet["evidence"] if MARKER in item["text"]
        )
        return LLMCompletion(
            json.dumps(
                {
                    "schema_version": "claim-challenge-verdict/1",
                    "verdict": "supported" if falsely_supported else "contradicted",
                    "evidence_span_ids": [span] if falsely_supported else [],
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
        assert ordinary_calls == [(2, 3)]
        search.assert_awaited_once()
        fetch.assert_awaited_once()
        assert verifier.generate_with_provenance.await_count == 2
        assert (receipt_dir / "provider-calls.json").is_file()
        bundle = read_shadow_receipt(
            receipt_dir,
            scope_id=allocation.scope_id,
            research_id=allocation.research_id,
            arm="targeted_followup",
        )
        if valid_verdict:
            assert status["status"] == "completed", status
            report = status["data"]["result"]
            assert report.startswith(f"{synthesis}\n\n")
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
