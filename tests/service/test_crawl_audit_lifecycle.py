"""Crawl audit restart, cache and ordinary-reader compatibility."""

import asyncio
import json
from collections import Counter

import httpx
import pytest

from tests.service.test_crawl_audit_api import audit_app as audit_app
from tests.service.test_crawl_audit_api import start
from tests.service.test_crawl_audit_baseline import EXPECTED, ROOT
from tests.service.test_crawl_audit_baseline import discovery_dns as discovery_dns
from tests.service.test_job_execution_recovery import valkey_url as valkey_url


@pytest.mark.asyncio
@pytest.mark.parametrize("audit", [None, False, True])
async def test_cache_ledger(audit_app, audit, monkeypatch):
    state = audit_app.state
    site = state.site
    options = {"scrape_options": {"maxAge": 60000, "formats": ["markdown"]}}
    if audit is not None:
        options["audit"] = audit
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=audit_app),
        base_url="http://fixture",
        headers={"X-API-Key": state.token},
    ) as client:
        for warm in (False, True):
            site.scrapes.clear()
            site.discovery.clear()
            job = await start(client, False, **options)
            assert site.scrapes == (Counter({"/private": 1}) if warm else EXPECTED)
            assert site.discovery == Counter(
                {"/": 1, "/a": 2, "/b": 1, "/old": 1, "/gone": 1}
            )
            path = f"/v2/crawl/{job}"
            ordinary = (await client.get(path)).json()
            assert len(
                ordinary["data"]
            ) == 4 and "_crawl_observations" not in json.dumps(ordinary)
            key = f"job:{job}:audit"
            store = state.job_store
            ttl = store.redis.pttl(key)
            assert (ttl > 0) == bool(audit)
            # The pre-audit reader consumes only these ordinary JSON keys.
            meta = store.redis.get(f"job:{job}:meta")
            data = store.redis.get(f"job:{job}:data")
            assert json.loads(meta)["status"] == "completed"
            assert len(json.loads(data)["pages"]) == 4
            assert "_crawl_observations" not in data
            assert not list(store.redis.scan_iter(f"job:{job}:audit-stage:*"))
            before = site.scrapes.copy(), site.discovery.copy()
            writes = store.redis.info("persistence")["rdb_changes_since_last_save"]
            calls = []

            def deny(self, request, calls=calls):
                calls.append(request.url.host)
                raise AssertionError("report attempted outbound transport")

            with monkeypatch.context() as guard:
                guard.setattr(httpx.HTTPTransport, "handle_request", deny)
                guard.setattr(httpx.AsyncHTTPTransport, "handle_async_request", deny)
                for fmt in ("markdown", "json"):
                    route = path + "/audit?format=" + fmt
                    first = await client.get(route)
                    assert first.status_code == 200
                    assert (await client.get(route)).content == first.content
                report = first.json()
            assert not calls
            assert before == (site.scrapes, site.discovery)
            assert (
                store.redis.info("persistence")["rdb_changes_since_last_save"] == writes
            )
            assert store.redis.get(f"job:{job}:meta") == meta
            assert store.redis.get(f"job:{job}:data") == data
            assert report["coverage"]["source"] == ("observed" if audit else "legacy")
            assert store.redis.pttl(key) <= ttl
            assert (await client.get(path)).json() == ordinary
        await state.task_tracker.shutdown()


@pytest.mark.asyncio
async def test_restart_preserves_opt_in_without_replaying_claimed_work(audit_app):
    state = audit_app.state
    store = state.job_store
    payload = {"url": ROOT, "audit": True, "sitemap": "skip", "max_depth": 0}
    interrupted = store.create_job("crawl", payload)
    assert state.job_executor.claim(interrupted)
    key = f"job:{interrupted}:meta"
    meta = json.loads(store.redis.get(key))
    meta["execution"]["lease_expires_at"] = 1
    store.redis.set(key, json.dumps(meta), keepttl=True)
    queued = store.create_job("crawl", payload)
    await state.job_executor.recover_queued_jobs()
    async with asyncio.timeout(15):
        while store.get_job(queued)["status"] == "processing":
            await asyncio.sleep(0.02)
    await state.job_executor.recover_queued_jobs()
    await state.task_tracker.shutdown()
    assert store.get_job(interrupted)["status"] == "failed"
    assert not store.redis.exists(f"job:{interrupted}:audit")
    assert store.get_job(queued)["status"] == "completed"
    assert store.redis.exists(f"job:{queued}:audit")
    assert state.site.scrapes == state.site.discovery == Counter({"/": 1})


@pytest.mark.asyncio
async def test_complete_large_unicode_report(audit_app):
    import hashlib

    from agent.crawl_observations import CrawlObservations
    from agent.crawler import CrawlOptions
    from agent.store import _EXECUTION_CONTEXT

    capture = CrawlObservations(ROOT, CrawlOptions())
    html = (("<h2>" + "雪" * 400 + "</h2>") * 45).ljust(262145)
    await capture.response(
        ROOT, httpx.Response(200, text=html, request=httpx.Request("GET", ROOT))
    )
    first = capture.rows[ROOT]
    assert len(first.headings) == 45 and not first.omissions
    for i in range(140):
        url = ROOT + str(i)
        capture.rows[url] = first.model_copy(update={"url": url, "final_url": url})
    raw = capture.finish([], [], [], {}, False)
    assert len(raw.encode()) > 4 * 1024 * 1024
    state = audit_app.state
    store = state.job_store
    job = store.create_job("crawl", {"url": ROOT, "audit": True})
    owner, fence = state.job_executor.claim(job)
    context = _EXECUTION_CONTEXT.set((job, owner, fence))
    try:
        assert store.complete_job(job, {"_crawl_observations": raw})
    finally:
        _EXECUTION_CONTEXT.reset(context)
    assert store.redis.llen(f"job:{job}:audit") > 1
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=audit_app),
        base_url="http://fixture",
        headers={"X-API-Key": state.token},
    ) as client:
        for fmt in ("markdown", "json"):
            report = await client.get(f"/v2/crawl/{job}/audit?format={fmt}")
            assert report.status_code == 200 and len(report.content) > 4194304
            assert (
                report.headers["x-audit-sha256"]
                == hashlib.sha256(report.content).hexdigest()
            )
            assert report.text.count("雪" * 400) == 141 * 45
            if fmt == "json":
                assert len(report.json()["pages"]) == 141


@pytest.mark.asyncio
async def test_busy_reader_recovers(audit_app, monkeypatch):
    from threading import BoundedSemaphore

    slots = BoundedSemaphore(1)
    monkeypatch.setattr("agent.routes.crawl_audit._SLOTS", slots)
    state = audit_app.state
    job = state.job_store.create_job("crawl")
    assert state.job_store.complete_job(job, {"pages": []})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=audit_app),
        base_url="http://fixture",
        headers={"X-API-Key": state.token},
    ) as client:
        path = f"/v2/crawl/{job}/audit"
        with slots:
            busy = await client.get(path)
            assert busy.status_code == 503 and busy.headers["retry-after"] == "1"
        assert (await client.get(path)).status_code == 200
