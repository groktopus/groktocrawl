"""Crawl audit restart, cache and ordinary-reader compatibility."""

import asyncio
import json
from collections import Counter

import httpx
import pytest

from tests.service.test_crawl_audit_api import audit_app as audit_app
from tests.service.test_crawl_audit_api import start
from tests.service.test_crawl_audit_baseline import EXPECTED, ROOT
from tests.service.test_job_execution_recovery import valkey_url as valkey_url


@pytest.mark.asyncio
@pytest.mark.parametrize("audit", [None, False, True])
async def test_cache_ledger(audit_app, audit):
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
            report = (await client.get(path + "/audit?format=json")).json()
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
async def test_limits_surface_omissions_and_refuse_report_fragments():
    from agent.crawl_audit import (
        MAX_PROJECTION,
        MAX_REPORT,
        AuditLimitError,
        Evidence,
        analyze,
        render,
    )
    from agent.crawl_observations import CrawlObservations
    from agent.crawler import CrawlOptions

    capture = CrawlObservations(ROOT, CrawlOptions())
    markup = ("<h2>" + "x" * 256 + "</h2>") * 33
    html = markup.ljust(262144)
    await capture.response(
        ROOT, httpx.Response(200, text=html, request=httpx.Request("GET", ROOT))
    )
    first = capture.rows[ROOT]
    assert len(first.headings) == 32 and "heading_limit" in first.omissions
    for i in range(127):
        url = ROOT + str(i)
        capture.rows[url] = first.model_copy(update={"url": url})
    raw = capture.finish([], [], [], {}, False)
    assert len(raw.encode()) <= MAX_PROJECTION
    evidence = Evidence.model_validate_json(raw)
    assert "projection_limit" in evidence.omissions and len(evidence.pages) < 128
    report = analyze({"id": "limit"}, evidence)
    for fmt in ("json", "markdown"):
        report.pages[0].description = ""
        report.pages[0].description = "x" * (MAX_REPORT - len(render(report, fmt)))
        assert len(render(report, fmt)) == MAX_REPORT
        report.pages[0].description += "x"
        with pytest.raises(AuditLimitError):
            render(report, fmt)
