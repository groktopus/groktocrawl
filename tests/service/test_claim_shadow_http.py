"""The public deep job and configured outputs exclude shadow-only evidence."""

import asyncio
import json
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import httpx
import pytest
from agent import app as application
from agent import worker
from agent.experimental.source_scope import SourceScope
from agent.job_execution import JobExecutionCoordinator
from agent.llm import LLMClient, LLMCompletion
from agent.research.claim_challenge import ChallengeBudget
from agent.research.claim_shadow import ShadowAdapters, ShadowJob, run_shadow_challenge
from agent.research.claim_shadow_store import read_shadow_receipt, write_shadow_receipt
from agent.research.claim_verifier import VerifierRoute
from agent.research.loop import run_research
from agent.scraper_client import ScraperClient
from agent.searxng_client import SearchHealth
from agent.settings import AgentSettings

from .test_issue621_final_synthesis import clients
from .test_issue624_source_registry import _patch_research_clients
from .test_job_execution_recovery import valkey_url as valkey_url
from .test_output_destinations import settings

MARKER = "M13_SHADOW_ONLY_SELECTED_TENANTS"
ORIGINAL = "Public release announcement."
SHADOW_URL = "https://archive.example.test/exact-release-note"
PROPOSAL = {
    "claim": "The release is generally available.",
    "relevance": "Access determines whether users can install the release.",
    "alternatives": ["Invite-only preview."],
    "disconfirming_or_narrowing_evidence": "An exact release note restricting eligibility.",
    "obligation": {
        "authority": "Release notes",
        "temporal_scope": "Current release",
        "applicability": "All users",
        "independence": "Identify the publisher.",
    },
}


@pytest.mark.asyncio
async def test_public_job_keeps_shadow_evidence_out_of_response_memory_and_outputs(
    valkey_url, monkeypatch, tmp_path, caplog
):
    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    monkeypatch.setenv("GROKTOCRAWL_OUTPUTS_JSON", settings(defaults=["library"]))
    config = AgentSettings.model_validate(
        {"VALKEY_HOST": "127.0.0.1", "VALKEY_PORT": urlsplit(valkey_url).port}
    )
    monkeypatch.setattr(application, "load_settings", lambda: config)
    monkeypatch.setattr(worker, "_get_worker_settings", lambda: config)
    app = application.create_app()
    app.state.job_executor = JobExecutionCoordinator(
        app.state.job_store, app.state.task_tracker, app
    )
    memory = AsyncMock()
    memory.query.return_value = {"hit": False}
    memory.store.return_value = "fixture-memory"
    app.state.research_memory = memory
    output_service = app.state.output_service
    callbacks = AsyncMock()
    monkeypatch.setattr(worker, "deliver_webhook", callbacks)
    receipt_dir = tmp_path / "receipts"
    receipt_dir.mkdir(mode=0o700)

    planner = AsyncMock(spec=LLMClient)
    planner.model = "planner-alias"
    planner.generate_with_provenance.return_value = LLMCompletion(
        json.dumps(
            {"schema_version": "claim-challenge-proposals/1", "proposals": [PROPOSAL]}
        ),
        resolved_model="planner-actual",
    )
    verifier = AsyncMock(spec=LLMClient)
    verifier.model = "verifier-alias"

    async def assess(**kwargs):
        payload = json.loads(kwargs["user_prompt"])
        decisive = next(
            e["span_id"] for e in payload["evidence"] if MARKER in e["text"]
        )
        result = {
            "schema_version": "claim-challenge-verdict/1",
            "verdict": "contradicted",
            "evidence_span_ids": [decisive],
            "contradiction_span_ids": [decisive],
            "confidence": 98,
            "reason": "The retained release note restricts eligibility.",
        }
        return LLMCompletion(json.dumps(result), resolved_model="verifier-actual")

    verifier.generate_with_provenance.side_effect = assess
    forwarded_scrapes = []
    captured_inputs = []
    observed_research = False

    def scrape(request):
        body = json.loads(request.content)
        forwarded_scrapes.append(body["url"])
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": MARKER if body["url"] == SHADOW_URL else ORIGINAL,
                    "metadata": {"title": "Fixture source", "sourceURL": body["url"]},
                },
            },
        )

    async def observed_worker_research(**kwargs):
        baseline_search, _, baseline_model = clients()
        baseline_search.search_attempts = 2
        scraper = ScraperClient("http://scraper-fixture")
        await scraper._client.aclose()
        scraper._client = httpx.AsyncClient(transport=httpx.MockTransport(scrape))

        async def shadow_search(_query, _limit):
            return [{"url": SHADOW_URL}], SearchHealth()

        async def shadow_fetch(url):
            return await scraper.scrape(url, lightweight_only=True)

        async def first_pass(snapshot):
            captured_inputs.append(snapshot)
            job = ShadowJob(
                objective=kwargs["prompt"],
                scope_id="disposable-http",
                research_id="fixture-job",
                policy_version="m13-http-fixture-1",
                source_scope=SourceScope(),
                baseline_captures=snapshot.captures,
                budget=ChallengeBudget(
                    search_queries=1,
                    fetch_attempts=1,
                    scrape_credits=1,
                    model_attempts=2,
                    elapsed_ms=5000,
                ),
                arm="targeted_followup",
            )
            result = await run_shadow_challenge(
                job,
                ShadowAdapters(
                    planner=planner,
                    verifier=verifier,
                    verifier_route=VerifierRoute(
                        name="disposable-verifier", expected_model="verifier-actual"
                    ),
                    search=shadow_search,
                    fetch=shadow_fetch,
                ),
            )
            write_shadow_receipt(receipt_dir, job, result)

        with _patch_research_clients(
            baseline_search, scraper, baseline_model, gaps=True
        ):
            return await run_research(
                **kwargs, first_pass_observer=first_pass if observed_research else None
            )

    monkeypatch.setattr(worker, "run_research", observed_worker_research)

    async def create_and_poll(api):
        created = await api.post(
            "/v2/agent",
            json={
                "prompt": "Who may access the release?",
                "webhook": {"url": "https://callback.example.test/research"},
                "max_credits": 4,
            },
        )
        assert created.is_success, created.text
        async with asyncio.timeout(6):
            while True:
                status = await api.get(f"/v2/agent/{created.json()['id']}")
                assert status.is_success, status.text
                if status.json()["status"] == "completed":
                    stored_job = app.state.job_store.get_job(created.json()["id"])
                    assert stored_job["execution"]["checkpoint"]["kind"] == "terminal"
                    assert stored_job["execution"]["state"] == "completed"
                    return status.json()["data"]
                assert status.json()["status"] == "processing", status.text
                await asyncio.sleep(0.01)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://agent"
        ) as api:
            baseline = await create_and_poll(api)
            planner.generate_with_provenance.assert_not_awaited()
            observed_research = True
            with_shadow = await create_and_poll(api)
            stored = memory.store.await_args.kwargs
            memory.query.return_value = {
                "hit": True,
                "freshness": "fresh",
                "artifact": {
                    "artifact": stored["artifact"],
                    "sources": stored["sources"],
                    "metadata": stored["metadata"],
                },
            }
            replayed = await create_and_poll(api)
            metrics = await api.get("/metrics")
            assert metrics.is_success
            assert "# EOF" in metrics.text
            assert MARKER not in metrics.text and SHADOW_URL not in metrics.text
        await app.state.task_tracker.shutdown()
        assert replayed["from_cache"] is True
        assert replayed["result"] == baseline["result"]
        assert MARKER not in json.dumps(replayed)
        assert memory.query.await_args.kwargs["fingerprint"] == stored["fingerprint"]
        planner.generate_with_provenance.assert_awaited_once()
        assert captured_inputs and captured_inputs[0].search_attempts == 2
        assert with_shadow["result"] == baseline["result"]
        assert with_shadow["sources"] == baseline["sources"]
        assert MARKER not in json.dumps(with_shadow)
        assert MARKER not in str(memory.store.await_args_list)
        assert memory.store.await_count == 2
        assert SHADOW_URL in forwarded_scrapes
        assert MARKER not in caplog.text
        assert all(
            MARKER not in str(call.args[3]) for call in callbacks.await_args_list
        )
        outbox = app.state.job_store.list_pending_webhooks()
        assert len(outbox) == 3
        assert all(MARKER not in event["body"] for event in outbox)

        output_bodies = []

        def receive(request):
            output_bodies.extend(json.loads(request.content)["texts"])
            return httpx.Response(
                200, json={"status": "success", "track_id": "fixture"}
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(receive)
        ) as receiver:
            for destination in output_service.destinations.values():
                while await output_service.drain_one(receiver, destination):
                    pass
        assert any(ORIGINAL in body for body in output_bodies)
        assert all(
            MARKER not in body and SHADOW_URL not in body for body in output_bodies
        )

        receipt = read_shadow_receipt(
            receipt_dir,
            scope_id="disposable-http",
            research_id="fixture-job",
            arm="targeted_followup",
        )
        finding = receipt.result.assessments[0].finding
        assert finding.disposition == "contradicted"
        assert finding.passages[0].quote == MARKER
    finally:
        await app.state.task_tracker.shutdown()
        await output_service.redis.aclose()
        await app.state.scraper_client.close()
        await app.state.llm_client.close()
        await app.state.searxng_client.close()
