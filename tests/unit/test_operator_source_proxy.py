"""Exercise numeric proxy tunnels through a synthetic loopback response."""

import asyncio
import errno
from unittest.mock import AsyncMock

import pytest
from scraper import public_source
from scraper.operator_proxy import SourceResponseTooLargeError, source_body_size

from common.capture_destination import resolve_and_validate
from tests.outcome_governance import governed_skip


@pytest.mark.asyncio
@pytest.mark.parametrize("content_type", ["text/html", "application/pdf"])
async def test_operator_proxy_preserves_origin_and_bounds_retention(
    monkeypatch, content_type
):
    from scraper import operator_proxy

    observed = []
    body = b"Fixture response content"

    async def proxy(reader, writer):
        observed.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        observed.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(
            f"HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    try:
        server = await asyncio.start_server(proxy, "127.0.0.1", 0)
    except OSError as exc:
        if exc.errno not in {errno.EACCES, errno.EPERM}:
            raise
        governed_skip(
            "sandbox does not permit local fixture sockets",
            owner="repository-maintainer",
            issue="#436",
            classification="retained",
            environment="restricted test sandbox denies loopback bind",
        )
    endpoint = server.sockets[0].getsockname()[1]
    monkeypatch.delenv("SCRAPER_CAPTURE_EGRESS_PROXY_URL", raising=False)
    monkeypatch.setenv(
        "SCRAPER_PROXY_URL", f"http://proxy-user:fixture@127.0.0.1:{endpoint}"
    )
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(
        operator_proxy.load_settings(), "scraper_proxy_max_text_bytes", 8
    )
    resolver = AsyncMock(return_value=["93.184.215.14"])

    async def vet(authority, **kwargs):
        return await resolve_and_validate(authority, resolver=resolver, **kwargs)

    monkeypatch.setattr(public_source, "resolve_and_validate", vet)
    try:
        if content_type == "text/html":
            with pytest.raises(SourceResponseTooLargeError) as failure:
                await public_source.PublicSourceClient().get(
                    "http://public.example/article"
                )
            assert "more than 8 bytes" in failure.value.detail
        else:
            response = await public_source.PublicSourceClient().get(
                "http://public.example/article"
            )
            assert response.status_code == 200
            assert source_body_size(response) == len(body)
            assert response.content == b""
    finally:
        server.close()
        await server.wait_closed()

    assert observed[0].startswith(b"CONNECT 93.184.215.14:80 HTTP/")
    assert b"Proxy-Authorization:" in observed[0]
    assert observed[1].startswith(b"GET /article HTTP/")
    assert b"Host: public.example\r\n" in observed[1]
    assert b"Proxy-Authorization" not in observed[1]


@pytest.mark.asyncio
async def test_operator_tls_preserves_sni_and_cancellation_closes_tunnel(monkeypatch):
    observed = []
    ready = asyncio.Event()
    closed = asyncio.Event()

    async def proxy(reader, writer):
        try:
            observed.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            record = await reader.readexactly(5)
            observed.append(await reader.readexactly(int.from_bytes(record[3:], "big")))
            ready.set()
            # The test cancels before a TLS server can send data. EOF then
            # proves that the stalled proxy process released the tunnel.
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
            closed.set()

    try:
        server = await asyncio.start_server(proxy, "127.0.0.1", 0)
    except OSError as exc:
        if exc.errno not in {errno.EACCES, errno.EPERM}:
            raise
        governed_skip(
            "sandbox does not permit local fixture sockets",
            owner="repository-maintainer",
            issue="#436",
            classification="retained",
            environment="restricted test sandbox denies loopback bind",
        )
    port = server.sockets[0].getsockname()[1]
    monkeypatch.delenv("SCRAPER_CAPTURE_EGRESS_PROXY_URL", raising=False)
    monkeypatch.setenv("SCRAPER_PROXY_URL", f"http://127.0.0.1:{port}")
    resolver = AsyncMock(return_value=["93.184.215.14"])

    async def vet(authority, **kwargs):
        return await resolve_and_validate(authority, resolver=resolver, **kwargs)

    monkeypatch.setattr(public_source, "resolve_and_validate", vet)
    request = asyncio.create_task(
        public_source.PublicSourceClient().get("https://public.example/article")
    )
    try:
        await asyncio.wait_for(ready.wait(), 5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        await asyncio.wait_for(closed.wait(), 5)
    finally:
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)
        server.close()
        await server.wait_closed()

    assert observed[0].startswith(b"CONNECT 93.184.215.14:443 HTTP/")
    assert b"public.example" in observed[1]
