"""Exercise the existing creator, owner, worker, streaming and read routes together."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from agent import auth, worker
from agent.crawler import CrawlEngine
from agent.discovery import DiscoveryClient
from agent.job_execution import JobExecutionCoordinator
from agent.routes.crawl import router
from agent.scraper_client import ScraperClient
from agent.store import JobStore
from agent.tasks import TaskTracker
from fastapi import Depends, FastAPI

from tests.service.test_crawl_audit_baseline import ROOT, Site
from tests.service.test_crawl_audit_baseline import discovery_dns as discovery_dns
from tests.service.test_job_execution_recovery import valkey_url as valkey_url


@pytest.fixture
def audit_app(valkey_url, monkeypatch):
    app = FastAPI()
    state = app.state
    token = str(uuid4())
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "API_KEY", token)
    state.token = token
    state.job_store = JobStore(valkey_url)
    state.task_tracker = TaskTracker()
    state.job_executor = JobExecutionCoordinator(
        state.job_store, state.task_tracker, app
    )
    state.rate_limiter = SimpleNamespace(
        check=AsyncMock(return_value=(True, 100)), enabled=False
    )
    state.scraper_url = "http://fixture.invalid"
    config = SimpleNamespace(
        valkey_host="127.0.0.1",
        valkey_port=urlsplit(valkey_url).port,
        valkey_db=0,
        crawl_max_duration_seconds=60,
        crawl_idle_timeout_seconds=30,
    )
    monkeypatch.setattr(worker, "_get_worker_settings", lambda: config)
    state.site = Site(fixed=True)

    async def scrape(self, url, **kwargs):
        return await state.site.scrape(url, **kwargs)

    monkeypatch.setattr(ScraperClient, "scrape", scrape)
    init = CrawlEngine.__init__

    def capture(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self._html_client = DiscoveryClient(
            transport=httpx.MockTransport(state.site.origin)
        )

    monkeypatch.setattr(CrawlEngine, "__init__", capture)
    app.include_router(router, dependencies=[Depends(auth.verify_api_key)])
    return app


async def start(client, stream, **extra):
    response = await client.post(
        "/v2/crawl",
        json={
            "url": ROOT,
            "sitemap": "skip",
            "max_depth": 1,
            "max_concurrency": 1,
            "exclude_paths": ["/skip"],
            "stream": stream,
            **extra,
        },
    )
    assert response.status_code == 200, response.text
    if stream:
        assert (
            "data: [DONE]" in response.text
            and "_crawl_observations" not in response.text
        )
        return response.headers["location"].split("/")[-2]
    job = response.json()["id"]
    async with asyncio.timeout(20):
        while True:
            state = (await client.get(f"/v2/crawl/{job}")).json()
            if state["status"] != "processing":
                assert state["status"] == "completed", state
                return job
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stream,audit", [(True, True), (False, True), (False, False), (False, None)]
)
async def test_audit_routes(audit_app, stream, audit):
    state = audit_app.state
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=audit_app), base_url="http://fixture"
    ) as client:
        client.headers["Authorization"] = f"Bearer {state.token}"
        job = await start(
            client, stream, **({"audit": audit} if audit is not None else {})
        )
        store = state.job_store
        assert bool(store.redis.exists(f"job:{job}:audit")) == bool(audit)
        assert ("audit" in store.get_job(job)["payload"]) == bool(audit)
        path = f"/v2/crawl/{job}/audit"
        before = state.site.scrapes.copy(), state.site.discovery.copy()
        state.site = None
        raw = await client.get(path + "?format=json")
        assert raw.status_code == 200, raw.text
        data = raw.json()
        assert data["coverage"]["source"] == ("observed" if audit else "legacy")
        assert data["summary"]["missing_alt"] == int(bool(audit))
        assert "BODY_SENTINEL" not in raw.text
        md = await client.get(path)
        assert md.text.startswith("---") and md.headers["content-type"].startswith(
            "text/markdown"
        )
        assert raw.content == (await client.get(path + "?format=json")).content
        assert md.content == (await client.get(path)).content
        assert sum(before[0].values()) == sum(before[1].values()) == 6
        assert (await client.get(path + "?format=html")).status_code == 422
        store.redis.delete(f"job:{job}:meta")
        assert (await client.get(path)).status_code == 404
        await state.task_tracker.shutdown()


@pytest.mark.asyncio
async def test_read_guards(audit_app):
    state = audit_app.state
    store = state.job_store
    job = store.create_job("crawl", {"audit": True})
    path = f"/v2/crawl/{job}/audit"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=audit_app), base_url="http://fixture"
    ) as client:
        assert (await client.get(path)).status_code == 403
        client.headers["Authorization"] = f"Bearer {state.token}"
        assert (await client.get(path)).status_code == 409
        other = store.create_job("agent")
        assert (await client.get(path.replace(job, other))).status_code == 404
        with pytest.raises(RuntimeError, match="lease"):
            store.complete_job(job, {"_crawl_observations": "unleased"})
        assert store.get_job(job)["status"] == "processing"
        assert not store.redis.exists(f"job:{job}:audit")
        assert store.complete_job(job, {"pages": [{"url": ROOT}]})
        report = (await client.get(path + "?format=json")).json()
        assert "observations_unavailable" in report["coverage"]["omissions"]
        store.redis.rpush(f"job:{job}:audit", json.dumps({"version": "future"}))
        assert (await client.get(path)).status_code == 409
        store.redis.delete(f"job:{job}:audit")
        store.redis.set(
            f"job:{job}:data",
            json.dumps({"pages": [{"url": ROOT, "markdown": "x" * 8388609}]}),
        )
        assert (await client.get(path)).status_code == 200


@pytest.mark.asyncio
async def test_audit_reads_beyond_status_page(audit_app):
    state = audit_app.state
    store = state.job_store
    job = store.create_job("crawl", {"url": ROOT})
    last = ROOT + "a-last"
    assert store.complete_job(
        job, {"pages": [{"url": ROOT + f"z{i}"} for i in range(1024)] + [{"url": last}]}
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=audit_app),
        base_url="http://fixture",
        headers={"X-API-Key": state.token},
    ) as client:
        path = f"/v2/crawl/{job}"
        status = (await client.get(path)).json()
        assert status["next"] and last not in json.dumps(status)
        report = (await client.get(path + "/audit?format=json")).json()
        assert report["pages"][0]["url"] == last
        assert len(report["pages"]) == 1025
        assert report["coverage"]["partial"]


@pytest.mark.asyncio
async def test_delivery_holds_slot_through_disconnect(audit_app, monkeypatch):
    from threading import BoundedSemaphore

    from agent.routes.crawl_audit import get_crawl_audit
    from fastapi import HTTPException, Request

    state = audit_app.state
    job = state.job_store.create_job("crawl")
    assert state.job_store.complete_job(job, {"pages": []})
    slots = BoundedSemaphore(1)
    monkeypatch.setattr("agent.routes.crawl_audit._SLOTS", slots)
    scope = {"type": "http", "app": audit_app, "asgi": {"spec_version": "2.4"}}
    request = Request(scope)
    response = get_crawl_audit(request, job)
    with pytest.raises(HTTPException) as busy:
        get_crawl_audit(request, job)
    assert busy.value.status_code == 503

    async def interrupted(message):
        assert not slots.acquire(blocking=False)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await response(scope, AsyncMock(), interrupted)
    assert slots.acquire(blocking=False)
    slots.release()


def test_explicit_audit_capture_keeps_page_formats():
    from unittest.mock import MagicMock

    from tests.service.test_cli import _cli_ns

    args = _cli_ns["make_parser"]().parse_args(
        [
            "crawl",
            "https://fixture.test",
            "--audit",
            "--no-poll",
            "--format",
            "markdown",
        ]
    )
    client = MagicMock(dry_run=False)
    client.crawl.return_value = {"id": "fixture"}
    _cli_ns["cmd_crawl"](client, args)
    assert client.crawl.call_args.kwargs["audit"] is True
    assert client.crawl.call_args.kwargs["scrape_options"] == {"formats": ["markdown"]}
