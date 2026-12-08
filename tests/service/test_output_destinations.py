"""Output capture through public research routes and the durable handoff."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import httpx
import pytest
from agent import app as application
from agent import worker
from agent.outputs.adapters import ADAPTERS, Document, LightRAG
from agent.outputs.config import load_configuration
from agent.outputs.queue import Entry, OutputQueue
from agent.outputs.service import OutputService, Routing
from agent.settings import AgentSettings
from redis.asyncio import Redis

from .test_job_execution_recovery import valkey_url as valkey_url


def settings(*, defaults=None, queue_bytes=None) -> str:
    value = {
        "default_destinations": ["library"] if defaults is None else defaults,
        "destinations": [
            {
                "name": "library",
                "type": "lightrag",
                "url": "http://lightrag:9621",
                "api_key_env": "OUTPUT_TEST_KEY",
                "content": {"synthesis": True, "sources": True},
            },
            {
                "name": "reports",
                "type": "lightrag",
                "url": "https://reports.invalid",
                "api_key_env": "OUTPUT_TEST_KEY",
                "content": {"synthesis": True, "sources": False},
            },
        ],
    }
    if queue_bytes is not None:
        value["max_queue_bytes"] = queue_bytes
    return json.dumps(value)


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        ({"default_destinations": ["missing"]}, "unknown"),
        ({"default_destinations": ["library", "library"]}, "duplicate"),
        ({"admission_timeout_seconds": -1}, "admission_timeout_seconds"),
    ],
)
def test_invalid_config(monkeypatch, replacement, expected):
    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    raw = json.loads(settings())
    raw.update(replacement)
    with pytest.raises(ValueError, match=expected):
        load_configuration(json.dumps(raw))


@pytest.mark.asyncio
async def test_preexisting_job_never_inherits_newly_enabled_defaults(monkeypatch):
    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    service = OutputService("redis://unused.invalid", settings())
    assert service.defaults.names == ("library",)
    assert service.restore(None).names == ()
    await service.redis.aclose()


@pytest.mark.asyncio
async def test_adapter_stops_at_receipt_and_classifies_ambiguous_outcomes(monkeypatch):
    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    adapter = LightRAG("http://lightrag:9621", "OUTPUT_TEST_KEY")
    document = Document("id", "source", "# Article")
    replies = iter(
        [
            httpx.Response(200, json={"status": "success", "track_id": "accepted"}),
            httpx.Response(
                409,
                json={
                    "detail": "Document storage already contains 'groktocrawl-source-id.md' (Status: processed). Delete the existing record before re-inserting."
                },
            ),
            httpx.Response(409, json={"detail": "scan in progress"}),
            httpx.Response(429),
            httpx.Response(401),
            httpx.Response(200, json={"status": "success"}),
            httpx.Response(307, headers={"Location": "https://other.invalid"}),
            httpx.ReadTimeout("uncertain"),
        ]
    )

    def respond(request):
        assert request.url.host == "lightrag"
        assert request.url.path == "/documents/texts"
        assert request.headers["X-API-Key"] == "fixture"
        assert json.loads(request.content) == {
            "texts": ["# Article"],
            "file_sources": ["groktocrawl-source-id.md"],
        }
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert [await adapter.submit(client, document) for _ in range(8)] == [
            "accepted",
            "accepted",
            "failed",
            "retryable",
            "failed",
            "unconfirmed",
            "failed",
            "unconfirmed",
        ]
        monkeypatch.delenv("OUTPUT_TEST_KEY")
        assert await adapter.submit(client, document) == "failed"


@pytest.mark.asyncio
async def test_queue_limits_fencing_and_restart(valkey_url):
    redis = Redis.from_url(valkey_url, decode_responses=True)
    now = time.time()
    first = Entry(Document("a", "source", "page"), "revision", now)
    second = Entry(Document("b", "source", "page"), "revision", now)
    queue = OutputQueue(redis, len(first.encode()), 60)
    assert await queue.admit("library", first) == "admitted"
    assert await queue.admit("library", first) == "duplicate"
    assert await queue.admit("library", second) == "failed"
    claim = await queue.claim("library", now, now + 5, "first")
    assert claim is not None
    assert not claim.interrupted
    assert await queue.claim("library", now, now + 5, "other") is None

    reopened = OutputQueue(redis, len(first.encode()), 60)
    successor = await reopened.claim("library", now + 6, now + 11, "second")
    assert successor is not None
    assert successor.interrupted
    assert successor.entry == first
    assert not await queue.settle("library", claim, None)
    assert await reopened.settle("library", successor, None)
    assert await reopened.admit("library", second) == "admitted"
    await redis.aclose()


@pytest.mark.asyncio
async def test_retry_reopens_without_retargeting_or_replaying_claim(
    valkey_url, monkeypatch
):
    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    service = OutputService(valkey_url, settings())
    target = service.destinations["library"]
    document = Document("one", "synthesis", "brief")
    await service.enqueue(document, [target])
    hits = 0

    def respond(request):
        nonlocal hits
        hits += 1
        return httpx.Response(429)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert await service.drain_one(client, target)
        restarted = OutputService(valkey_url, settings())
        keys = restarted.queue._keys("library")
        await restarted.redis.zadd(keys[1], {target.revision + ":one": time.time() - 1})
        assert await restarted.drain_one(client, replace(target, revision="new"))
        assert not await restarted.drain_one(client, target)
        assert hits == 1
        await restarted.redis.aclose()
    await service.redis.aclose()


@pytest.mark.asyncio
async def test_named_routing_and_schedule_through_agent_route(valkey_url, monkeypatch):
    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    monkeypatch.setenv("GROKTOCRAWL_OUTPUT_OPERATOR_KEY", "operator")
    monkeypatch.setenv(
        "GROKTOCRAWL_OUTPUTS_JSON", settings(defaults=["library", "reports"])
    )
    port = urlsplit(valkey_url).port
    config = AgentSettings.model_validate(
        {"VALKEY_HOST": "127.0.0.1", "VALKEY_PORT": port}
    )
    monkeypatch.setattr(application, "load_settings", lambda: config)
    monkeypatch.setattr(worker, "_get_worker_settings", lambda: config)
    app = application.create_app()
    app.state.research_memory = None
    service = app.state.output_service

    async def scrape(_request):
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "An extracted page",
                    "metadata": {"title": "Page"},
                },
            },
        )

    await app.state.scraper_client._client.aclose()
    app.state.scraper_client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(scrape)
    )

    async def research(**kwargs):
        await app.state.scraper_client.scrape("https://example.org/technology")
        return {
            "result": "Daily technology synthesis",
            "sources": ["https://example.org/technology"],
            "source_details": [
                {"url": "https://example.org/technology", "title": "Page"}
            ],
        }

    research_mock = AsyncMock(side_effect=research)
    monkeypatch.setattr(worker, "run_research", research_mock)
    transport = httpx.ASGITransport(app=app, root_path="/prefix")
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as api:
        headers = {
            "X-GroktoCrawl-Output-Key": "operator",
            "X-GroktoCrawl-Output-Schedule": "daily-technology",
        }
        request = {"prompt": "Technology developments today", "force_fresh": True}
        unauthorized = await api.post(
            "/prefix/v2/agent",
            headers={"X-GroktoCrawl-Output-Destinations": "reports"},
            json=request,
        )
        assert unauthorized.status_code == 403
        invalid = await api.post(
            "/v2/agent",
            headers={**headers, "X-GroktoCrawl-Output-Destinations": "unknown"},
            json=request,
        )
        assert invalid.status_code == 422
        suppressed = await api.post(
            "/v2/scrape",
            headers={**headers, "X-GroktoCrawl-Output-Destinations": ""},
            json={"url": "https://example.org/excluded"},
        )
        assert suppressed.is_success, suppressed.text
        scraped = await api.post(
            "/v2/scrape", json={"url": "https://example.org/direct"}
        )
        assert scraped.is_success, scraped.text
        run_ids = []
        for _ in range(2):
            created = await api.post("/v2/agent", headers=headers, json=request)
            assert created.is_success, created.text
            run_ids.append(created.json()["id"])
        async with asyncio.timeout(5):
            for run_id in run_ids:
                while True:
                    status = await api.get(f"/v2/agent/{run_id}")
                    if status.json()["status"] == "completed":
                        break
                    assert status.json()["status"] == "processing", status.text
                    await asyncio.sleep(0.02)
    await app.state.task_tracker.shutdown()

    observed: dict[str, list[str]] = {"lightrag": [], "reports.invalid": []}
    filenames: dict[str, list[str]] = {"lightrag": [], "reports.invalid": []}

    def receive(request):
        payload = json.loads(request.content)
        observed[request.url.host].extend(payload["texts"])
        filenames[request.url.host].extend(payload["file_sources"])
        return httpx.Response(200, json={"status": "success", "track_id": "ignored"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
        for destination in service.destinations.values():
            while await service.drain_one(client, destination):
                pass
    assert research_mock.await_count == 2
    assert len(observed["lightrag"]) == 4
    assert len(observed["reports.invalid"]) == 2
    for run_id in run_ids:
        assert f"groktocrawl-synthesis-{run_id}.md" in filenames["reports.invalid"]
        assert any(
            f"Run: {run_id}" in body and "Schedule: daily-technology" in body
            for body in observed["reports.invalid"]
        )
    assert any(
        "https://example.org/technology" in body and "An extracted page" in body
        for body in observed["lightrag"]
    )
    assert any("https://example.org/direct" in body for body in observed["lightrag"])
    assert all(
        "https://example.org/excluded" not in body for body in observed["lightrag"]
    )
    assert len({name for name in filenames["lightrag"] if "-source-" in name}) == 2
    await service.redis.aclose()
    await app.state.scraper_client.close()
    await app.state.llm_client.close()
    await app.state.searxng_client.close()


@pytest.mark.asyncio
async def test_held_queue_does_not_hold_capture_indefinitely(valkey_url, monkeypatch):
    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    service = OutputService(valkey_url, settings())
    never = asyncio.Event()

    async def hold(*_args):
        await never.wait()
        raise AssertionError("capture did not enforce its budget")

    monkeypatch.setattr(service.queue, "admit", hold)
    async with asyncio.timeout(1):
        await service.enqueue(
            Document("one", "source", "text"), list(service.destinations.values())
        )
    await service.redis.aclose()


@pytest.mark.asyncio
async def test_second_adapter_registers_without_dispatch_changes(
    valkey_url, monkeypatch
):
    class TestAdapter:
        def __init__(self, url, api_key_env):
            assert url == "https://reports.invalid"
            assert api_key_env == "OUTPUT_TEST_KEY"

        async def submit(self, _client, document):
            observed.append(document)
            return "accepted"

    observed = []
    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    monkeypatch.setitem(ADAPTERS, "test", TestAdapter)
    data = json.loads(settings())
    data["destinations"][1]["type"] = "test"
    service = OutputService(valkey_url, json.dumps(data))
    document = Document("extension", "synthesis", "normalized")
    await service.enqueue(document, service.targets(Routing(("reports",)), "synthesis"))
    async with httpx.AsyncClient() as client:
        assert await service.drain_one(client, service.destinations["reports"])
    assert observed == [document]
    await service.redis.aclose()


@pytest.mark.asyncio
async def test_answer_sse_exports_completed_synthesis_only(valkey_url, monkeypatch):
    from agent import research

    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    monkeypatch.setenv("GROKTOCRAWL_OUTPUTS_JSON", settings())
    app = application.create_app()
    service = app.state.output_service
    app.state.valkey_url = valkey_url
    await service.redis.aclose()
    service.redis = Redis.from_url(valkey_url, decode_responses=True)
    service.queue.redis = service.redis

    async def events(*, query, **_kwargs):
        yield {"type": "token", "content": "partial draft"}
        if query == "failure":
            yield {"type": "error", "content": "rejected"}
        else:
            yield {
                "type": "done",
                "answer": "Accepted synthesis [1]",
                "citations": [{"index": 1, "url": "https://example.org/source"}],
                "latency_ms": 1,
            }

    monkeypatch.setattr(research, "run_answer_stream", events)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://agent"
    ) as endpoint:
        for query, expected in (
            ("failure", "rejected"),
            ("success", "Accepted synthesis"),
        ):
            result = await endpoint.post(
                "/v2/answer", json={"query": query, "stream": True}
            )
            assert result.is_success, result.text
            assert expected in result.text

    exports = []

    def receive(request):
        exports.extend(json.loads(request.content)["texts"])
        return httpx.Response(200, json={"status": "success", "track_id": "received"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
        while await service.drain_one(client, service.destinations["library"]):
            pass
    assert len(exports) == 1
    assert "Accepted synthesis [1]" in exports[0]
    assert "https://example.org/source" in exports[0]
    assert "partial draft" not in exports[0]
    await service.redis.aclose()
    await app.state.scraper_client.close()
    await app.state.llm_client.close()
    await app.state.searxng_client.close()


@pytest.mark.asyncio
async def test_durable_report_filenames_and_evidence_metadata(valkey_url, monkeypatch):
    from agent.experimental.consolidated_example import example_journey
    from agent.routes.experimental_research import _export_published_reports, _RunRecord

    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    service = OutputService(valkey_url, settings())
    journey = await example_journey().run()
    record = _RunRecord("parent-run", "research", "scope", "question", "request-digest")
    with service.bind():
        await _export_published_reports(record, journey)

    filenames = []
    bodies = []

    def receive(request):
        payload = json.loads(request.content)
        filenames.extend(payload["file_sources"])
        bodies.extend(payload["texts"])
        return httpx.Response(200, json={"status": "success", "track_id": "received"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
        while await service.drain_one(client, service.destinations["library"]):
            pass
    assert set(filenames) == {
        f"groktocrawl-synthesis-{report.artifact.artifact_id}.md"
        for report in journey.reports
    }
    assert len(bodies) == 3
    assert all("Run: parent-run" in body for body in bodies)
    assert any('"snapshot_id":' in body and '"sha256":' in body for body in bodies)
    await service.redis.aclose()
