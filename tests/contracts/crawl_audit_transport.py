"""Explicit cross-environment acceptance with agent + MCP dependencies on PYTHONPATH."""

import asyncio
import hashlib
import json
import os
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import mcp_server as server
import pytest
import uvicorn
from groktocrawl_client import GroktocrawlClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tests.service.test_crawl_audit_api import audit_app as audit_app
from tests.service.test_crawl_audit_api import start
from tests.service.test_job_execution_recovery import valkey_url as valkey_url


@asynccontextmanager
async def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        sock.setblocking(False)
        service = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        task = asyncio.create_task(service.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(60):
                while not service.started:
                    if task.done():
                        await task
                        pytest.fail("server stopped")
                    await asyncio.sleep(0.02)
                yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            service.should_exit = True
            await task


async def cli(url, token, *args, ok=True):
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).resolve().parents[2] / "groktocrawl"),
        "--server",
        url,
        "audit",
        *args,
        env={**os.environ, "GROKTOCRAWL_API_KEY": token},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    assert (proc.returncode == 0) == ok, err
    return out


async def collect(session, job, fmt, expected):
    offset = 0
    parts = []
    while offset is not None:
        result = await session.call_tool(
            "get_crawl_audit", {"job_id": job, "format": fmt, "offset": offset}
        )
        assert not result.isError, result.content
        chunk = json.loads(result.content[0].text)
        assert (
            chunk["offset"] == offset
            and chunk["sha256"] == hashlib.sha256(expected).hexdigest()
        )
        parts.append(chunk["content"])
        offset = chunk["next_offset"]
    assert "".join(parts).encode() == expected


@pytest.mark.asyncio
async def test_all_interfaces(audit_app, monkeypatch, tmp_path):
    state = audit_app.state
    token = state.token
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        serve(audit_app) as url,
        httpx.AsyncClient(base_url=url, headers=headers, timeout=30) as api,
    ):
        state.site.fixed = False
        old = await start(api, False, audit=True)
        before = (await api.get(f"/v2/crawl/{old}/audit?format=json")).content
        state.site.fixed = True
        new = await start(api, False, audit=True)
        state.site = None
        async with GroktocrawlClient(base_url=url, api_key=token) as client:
            monkeypatch.setattr(server, "_client", client)
            monkeypatch.setattr(server, "API_KEY", token)
            app = server.mcp.streamable_http_app()
            app.add_middleware(server._AuthMiddleware, api_key=token)
            async with (
                serve(app) as mcp_url,
                httpx.AsyncClient(headers=headers) as transport,
                streamable_http_client(mcp_url + "/mcp", http_client=transport) as (
                    read,
                    write,
                    _,
                ),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                for job in (old, new):
                    path = f"/v2/crawl/{job}/audit"
                    raw = (await api.get(path + "?format=json")).content
                    if job == old:
                        assert raw == before
                    rules = {f["rule"] for f in json.loads(raw)["findings"]}
                    assert rules == (
                        {
                            "broken_link",
                            "broken_canonical",
                            "duplicate_title",
                            "missing_alt",
                        }
                        if job == old
                        else {"missing_alt"}
                    )
                    md = (await api.get(path)).content
                    assert await cli(url, token, job) == md
                    output = tmp_path / job
                    args = (job, "--format", "json", "--output", str(output))
                    await cli(url, token, *args)
                    await cli(url, token, *args, ok=False)
                    assert output.read_bytes() == raw
                    await collect(session, job, "json", raw)
                    await collect(session, job, "markdown", md)
                    print(
                        md.decode().split("## Findings")[1].split("## Pages")[0][:800]
                    )
                await verify_large_report(state, session, api, url, token)
                assert not await cli(url, "wrong", old, ok=False)
    await state.task_tracker.shutdown()


async def verify_large_report(state, session, api, url, token):
    from agent.crawl_observations import CrawlObservations
    from agent.crawler import CrawlOptions
    from agent.store import _EXECUTION_CONTEXT

    seed = "https://migration.test/"
    store = state.job_store
    job = store.create_job("crawl", {"url": seed, "audit": True})
    capture = CrawlObservations(seed, CrawlOptions(crawl_entire_domain=True))
    for i in range(135):
        location = seed + f"page{i:03}"
        html = f"<title>Page {i}</title>"
        if i == 134:
            html += "".join(f'<a href="/page{j:03}">ok</a>' for j in range(64))
            html += '<a href="/z-gone">Broken</a>'
        await capture.response(
            location,
            httpx.Response(200, request=httpx.Request("GET", location), text=html),
        )
    capture.failure(seed + "z-gone", {"http_status": 410})
    owner, fence = state.job_executor.claim(job)
    context = _EXECUTION_CONTEXT.set((job, owner, fence))
    try:
        assert store.complete_job(
            job, {"_crawl_observations": capture.finish([], [], [], {}, False)}
        )
    finally:
        _EXECUTION_CONTEXT.reset(context)
    for fmt in ("json", "markdown"):
        raw = (await api.get(f"/v2/crawl/{job}/audit?format={fmt}")).content
        assert len(raw) > 8192
        if fmt == "json":
            report = json.loads(raw)
            assert len(report["pages"]) == 136
            assert report["summary"]["broken_link"] == 1
            assert report["findings"][0]["urls"] == [seed + "page134"]
        else:
            assert b"ERROR" in raw and b"broken link" in raw and b"page134" in raw
        assert await cli(url, token, job, "--format", fmt) == raw
        await collect(session, job, fmt, raw)
