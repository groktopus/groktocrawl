"""Audit projection lifetime and complete capture."""

import httpx
import pytest
from agent.crawl_audit import Evidence
from agent.crawl_observations import CrawlObservations
from agent.crawler import CrawlOptions
from agent.job_execution import JobExecutionCoordinator
from agent.store import _EXECUTION_CONTEXT, JobStore
from agent.tasks import TaskTracker

from tests.service.test_job_execution_recovery import valkey_url as valkey_url


@pytest.mark.parametrize("mode", ["enabled", "disabled", "cancelled", "stale"])
def test_projection_follows_completion(valkey_url, mode, monkeypatch):
    monkeypatch.setattr("agent.store._AUDIT_CHARS", 3)
    store = JobStore(valkey_url)
    job = store.create_job("crawl", {"audit": mode != "disabled"})
    coordinator = JobExecutionCoordinator(store, TaskTracker(), None)
    owner, fence = coordinator.claim(job)
    key = f"job:{job}:audit"
    parent = f"job:{job}:meta"
    store.redis.pexpire(parent, 30000)
    if mode == "cancelled":
        assert store.cancel_job(job)
    token = _EXECUTION_CONTEXT.set((job, owner, fence + int(mode == "stale")))
    data = {"pages": []}
    if mode != "disabled":
        data["_crawl_observations"] = '{"pages":[]}'
    try:
        assert store.complete_job(job, data) == (mode in ("enabled", "disabled"))
        assert not store.complete_job(job, {"_crawl_observations": "overwrite"})
    finally:
        _EXECUTION_CONTEXT.reset(token)
    if mode == "enabled":
        assert "".join(store.redis.lrange(key, 0, -1)) == '{"pages":[]}'
        assert 0 < store.redis.pttl(key) <= 30000
        assert "_crawl_observations" not in store.redis.get(f"job:{job}:data")
    else:
        assert not store.redis.exists(key)


@pytest.mark.asyncio
async def test_complete_capture():
    seed = "https://fixture.test/"
    capture = CrawlObservations(seed, CrawlOptions())
    for i, body in enumerate(
        [
            '<base href="/dir/"><img alt=" ">'
            + "".join(f'<a href="{j}">a</a>' for j in range(33)),
            "x" * 262145 + "<title>" + "T" * 600 + "</title>" + "<h2>Heading</h2>" * 50,
        ]
    ):
        url = seed + str(i)
        await capture.response(
            url, httpx.Response(200, text=body, request=httpx.Request("GET", url))
        )
    for i in range(150):
        capture.failure(
            seed + "z" + str(i),
            {"error_code": "UPSTREAM_ERROR", "details": {"http_status": 410}},
        )
    raw = capture.finish([], [], [], {}, False)
    evidence = Evidence.model_validate_json(raw)
    assert len(evidence.pages) == 152
    assert not evidence.omissions
    page, large, error = evidence.pages[:3]
    assert len(page.links) == 33
    assert page.links[0].url == seed + "dir/0"
    assert page.images.whitespace == 1
    assert len(large.headings) == 50 and large.title == "T" * 600
    assert not page.omissions and not large.omissions
    assert error.status == 410


@pytest.mark.asyncio
async def test_empty_query_is_a_distinct_audit_identity():
    from agent.crawl_audit import analyze

    seed = "https://fixture.test/"
    capture = CrawlObservations(seed, CrawlOptions())
    await capture.response(
        seed,
        httpx.Response(
            200,
            text='<a href="/page">one</a><a href="/page?#top">two</a>',
            request=httpx.Request("GET", seed),
        ),
    )
    capture.failure(seed + "page?", {"http_status": 404})
    data = Evidence.model_validate_json(capture.finish([], [], [], {}, False))
    report = analyze({"id": "test", "payload": {"url": seed}}, data)
    assert [(link.url, link.outcome) for link in report.pages[0].links] == [
        (seed + "page", "unvisited"),
        (seed + "page?redacted=1", "broken"),
    ]
