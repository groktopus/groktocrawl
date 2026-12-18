"""Exercise private tools and resource reads over authenticated Streamable HTTP."""

import asyncio
import base64
import hashlib
import json
import socket
from uuid import uuid4

import httpx
import mcp_server as server
import pytest
import uvicorn
from groktocrawl_client import GroktocrawlClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


@pytest.mark.asyncio
async def test_private_mcp_transport(monkeypatch):
    identity = str(uuid4())
    body = b"PK\x03\x04private archive"
    token = str(uuid4())
    headers = {"Authorization": f"Bearer {token}"}
    monkeypatch.setattr(server, "API_KEY", token)
    monkeypatch.setenv("MCP_PRIVATE_EXPORTS", "single-principal")
    requests = []

    def backend(request):
        requests.append(request)
        if request.url.path.endswith("/audit"):
            return httpx.Response(
                200,
                text="😀" * 8300,
                headers={
                    "X-Audit-Sha256": hashlib.sha256(("😀" * 8300).encode()).hexdigest()
                },
            )
        if request.url.path.endswith("/download"):
            return httpx.Response(200, content=body)
        if request.method == "POST":
            return httpx.Response(202, json={"export_id": identity})
        return httpx.Response(
            200,
            json={
                "delivery": "available",
                "size": len(body),
                "digest": hashlib.sha256(body).hexdigest(),
            },
        )

    client = GroktocrawlClient(base_url="http://fixture", api_key=token)
    client._client = httpx.AsyncClient(
        base_url="http://fixture", transport=httpx.MockTransport(backend)
    )
    monkeypatch.setattr(server, "_client", client)
    app = server.mcp.streamable_http_app()
    app.add_middleware(server._AuthMiddleware, api_key=token)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    sock.setblocking(False)
    url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
    service = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    task = asyncio.create_task(service.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(15):
            while not service.started:
                if task.done():
                    await task
                    pytest.fail("transport failed to start")
                await asyncio.sleep(0.01)
            async with httpx.AsyncClient(headers=headers) as http:
                assert (
                    await http.post(url, headers={"Authorization": "Bearer other"})
                ).status_code == 401
                assert not requests
                async with (
                    streamable_http_client(url, http_client=http) as (read, write, _),
                    ClientSession(read, write) as session,
                ):
                    await session.initialize()
                    tools = {
                        tool.name: tool for tool in (await session.list_tools()).tools
                    }
                    assert tools["get_crawl_audit"].annotations.readOnlyHint
                    created = await session.call_tool(
                        "crawl", {"url": "https://fixture.test", "audit": True}
                    )
                    assert not created.isError
                    assert json.loads(requests[-1].content)["audit"] is True
                    page = await session.call_tool(
                        "get_crawl_audit", {"job_id": identity}
                    )
                    first = json.loads(page.content[0].text)
                    page = await session.call_tool(
                        "get_crawl_audit",
                        {"job_id": identity, "offset": first["next_offset"]},
                    )
                    last = json.loads(page.content[0].text)
                    assert last["next_offset"] is None
                    assert first["content"] + last["content"] == "😀" * 8300
                    assert (
                        first["sha256"]
                        == last["sha256"]
                        == hashlib.sha256(("😀" * 8300).encode()).hexdigest()
                    )
                    assert not tools["research_export_create"].annotations.readOnlyHint
                    assert tools["research_export_status"].annotations.readOnlyHint
                    create = await session.call_tool(
                        "research_export_create",
                        {
                            "run_id": str(uuid4()),
                            "snapshots": ["source-1"],
                            "idempotency_key": "first",
                        },
                    )
                    assert not create.isError
                    assert json.loads(requests[-1].content)["snapshots"] == ["source-1"]
                    status = await session.call_tool(
                        "research_export_status", {"export_id": identity}
                    )
                    details = json.loads(status.content[0].text)
                    assert "private archive" not in status.content[0].text
                    resource = await session.read_resource(details["resource_uri"])
                    assert base64.b64decode(resource.contents[0].blob) == body
                    retry = await session.call_tool(
                        "research_export_retry",
                        {"export_id": identity, "idempotency_key": "retry"},
                    )
                    assert not retry.isError
                    assert requests[-1].url.path.endswith("/retry")
                    monkeypatch.delenv("MCP_PRIVATE_EXPORTS")
                    assert (
                        await session.call_tool(
                            "research_export_status", {"export_id": identity}
                        )
                    ).isError
    finally:
        service.should_exit = True
        await task
        sock.close()
        await client.close()
