"""Run explicitly on an idle host with agent dependencies and isolated Valkey."""

import asyncio
import json
import resource
import sys
import time

import httpx
import pytest
from agent.crawl_audit import Evidence, Heading, Link, unknown

from tests.service.test_crawl_audit_api import audit_app as audit_app
from tests.service.test_job_execution_recovery import valkey_url as valkey_url


def peak():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (
        1048576 if sys.platform == "darwin" else 1024
    )


def full_projection():
    pages = []
    for i in range(128):
        row = unknown(f"https://fixture.test/{i}", "retained")
        row.headings = [Heading(level=1, text="heading" * 8) for _ in range(32)]
        row.links = [
            Link(
                url=f"https://fixture.test/{j}",
                relation="internal",
                outcome="unvisited",
            )
            for j in range(32)
        ]
        pages.append(row)
    return Evidence(
        version="crawl-observations/1",
        pages=pages,
        counts={"retained": 128},
        reason="frontier_exhausted",
        omissions=[],
    ).model_dump_json()


async def measure(client, path, label, count):
    async def one(i):
        start = time.perf_counter()
        response = await client.get(
            path, params={"format": "json" if i % 2 else "markdown"}
        )
        assert response.status_code == 200, response.text[:100]
        return time.perf_counter() - start, len(response.content)

    base = peak()
    pending = asyncio.gather(*(one(i) for i in range(count)))
    delay = 0.0
    while not pending.done():
        tick = time.perf_counter()
        await asyncio.sleep(0.005)
        delay = max(delay, time.perf_counter() - tick - 0.005)
    results = await pending
    extra = peak() - base
    elapsed = max(r[0] for r in results)
    print(
        label,
        count,
        "read_s",
        round(elapsed, 3),
        "delay_ms",
        round(delay * 1000, 1),
        "peak_delta_MiB",
        round(extra, 1),
        "bytes",
        [r[1] for r in results],
    )
    assert elapsed < 5 and delay < 0.25 and extra < 256


@pytest.mark.asyncio
async def test_budget(audit_app):
    base = peak()
    state = audit_app.state
    store = state.job_store
    job = store.create_job("crawl")
    assert store.complete_job(job, {"pages": []})
    path = f"/v2/crawl/{job}/audit"
    meta = store.redis.get(f"job:{job}:meta")
    projection = full_projection()
    print("projection bytes before padding", len(projection))
    data = json.dumps(
        {
            "pages": [
                {"url": f"https://fixture.test/{i}", "markdown": "X" * 62000}
                for i in range(128)
            ]
        }
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=audit_app),
        base_url="http://fixture",
        headers={"X-API-Key": state.token},
    ) as client:
        await measure(client, path, "baseline", 1)
        for kind, raw, limit in [
            ("meta", meta, 262144),
            ("data", data, 8388608),
            ("audit", projection, 1048576),
        ]:
            assert len(raw) <= limit
            key = f"job:{job}:{kind}"
            if kind == "audit":
                padded = raw.ljust(limit)
                store.redis.rpush(
                    key, *(padded[i : i + 262144] for i in range(0, limit, 262144))
                )
                store.redis.expire(key, 60)
            else:
                store.redis.set(key, raw.ljust(limit), ex=60)
            if kind != "meta":
                await measure(client, path, kind, 4)
        print("total incremental high water MiB", round(peak() - base, 1))
        assert peak() - base < 256
