"""Exercise map with controlled DNS and no network I/O."""

import asyncio
import socket
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from agent.exceptions import InvalidRequestError, UpstreamError
from agent.models import MapRequest
from agent.routes.map import map_site

pytestmark = pytest.mark.asyncio
PUBLIC = "93.184.216.34"


def answers(*addresses):
    return [
        (socket.AF_INET6 if ":" in addr else socket.AF_INET, 0, 0, "", (addr, 80))
        for addr in addresses
    ]


@pytest_asyncio.fixture
async def network(monkeypatch):
    monkeypatch.delenv("MAP_ALLOW_TEST_SITE", raising=False)
    dns = AsyncMock(return_value=answers(PUBLIC))
    send = AsyncMock(
        return_value=httpx.Response(
            200, stream=httpx.ByteStream(b'<a href="child">ok</a>')
        )
    )
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return dns, send


async def run(url):
    return await map_site(None, MapRequest(url=url))


@pytest.mark.parametrize(
    "url",
    [
        "file:///x",
        "http://127.0.0.1",
        "http://[::1]",
        "https://user@example.org",
        "http://[::ffff:127.0.0.1]",
    ],
)
async def test_invalid_destination(network, url):
    dns, send = network
    with pytest.raises(InvalidRequestError):
        await run(url)
    dns.assert_not_called()
    send.assert_not_called()


async def test_mixed_answers(network):
    dns, send = network
    dns.return_value = answers(PUBLIC, "fd00::1")
    with pytest.raises(InvalidRequestError):
        await run("https://example.org")
    send.assert_not_called()


async def test_redirect_rechecked(network):
    dns, send = network
    dns.side_effect = [answers(PUBLIC), answers("10.0.0.1")]
    send.return_value = httpx.Response(302, headers={"Location": "/next"})
    with pytest.raises(InvalidRequestError):
        await run("https://example.org")
    send.assert_awaited_once()
    request = send.call_args.args[0]
    assert request.url.host == PUBLIC
    assert (
        request.headers["host"] == request.extensions["sni_hostname"] == "example.org"
    )


async def test_public_redirect(network):
    dns, send = network
    send.side_effect = [
        httpx.Response(301, headers={"Location": "https://other.example/path/"}),
        send.return_value,
    ]
    result = await run("https://example.org")
    assert result.links == ["https://other.example/path/child"]
    assert dns.await_count == 2


async def test_no_dns_answer(network):
    dns, send = network
    dns.return_value = []
    with pytest.raises(UpstreamError):
        await run("https://example.org")
    send.assert_not_called()


async def test_fixture_scoped(network, monkeypatch, tmp_path):
    dns, send = network
    dns.return_value = answers("172.18.0.2")
    with pytest.raises(InvalidRequestError):
        await run("http://test-site:8000")
    monkeypatch.setenv("MAP_ALLOW_TEST_SITE", "1")
    with pytest.raises(InvalidRequestError):
        await run("http://test-site:8001")
    pin = tmp_path / "fixture.ip"
    monkeypatch.setattr("agent.discovery._FIXTURE_PIN", pin)
    with pytest.raises(InvalidRequestError):
        await run("http://test-site:8000")
    pin.write_text("172.18.0.3")
    with pytest.raises(InvalidRequestError):
        await run("http://test-site:8000")
    pin.write_text("172.18.0.2")
    await run("http://test-site:8000")
    send.assert_awaited_once()


async def test_fixture_grant_does_not_follow_redirect(network, monkeypatch, tmp_path):
    dns, send = network
    dns.return_value = answers("172.18.0.2")
    monkeypatch.setenv("MAP_ALLOW_TEST_SITE", "1")
    pin = tmp_path / "fixture.ip"
    pin.write_text("172.18.0.2")
    monkeypatch.setattr("agent.discovery._FIXTURE_PIN", pin)
    send.return_value = httpx.Response(302, headers={"location": "/next"})

    with pytest.raises(InvalidRequestError):
        await run("http://test-site:8000")
    send.assert_awaited_once()


async def test_redirect_budget(network):
    _, send = network
    send.return_value = httpx.Response(302, headers={"Location": "/again"})
    with pytest.raises(UpstreamError, match="Too many redirects"):
        await run("https://example.org")
    assert send.await_count == 6


async def test_transport_dials_checked_address(monkeypatch):
    dns = AsyncMock(return_value=answers(PUBLIC))
    dial = AsyncMock(side_effect=OSError("offline"))
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr("anyio.connect_tcp", dial)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    with pytest.raises(UpstreamError):
        await run("https://example.org")
    dns.assert_awaited_once()
    dial.assert_awaited_once()
    assert dial.call_args.kwargs["remote_host"] == PUBLIC


@pytest.mark.parametrize("encoding", ["identity", "gzip"])
async def test_page_limit_and_recovery(network, monkeypatch, encoding):
    import gzip

    _, send = network
    page = b'<a href="child">ok</a>' + b" " * 256
    monkeypatch.setattr("agent.discovery._PAGE_BYTES", len(page))

    def reply(data):
        wire = gzip.compress(data) if encoding == "gzip" else data
        return httpx.Response(
            200, headers={"Content-Encoding": encoding}, stream=httpx.ByteStream(wire)
        )

    rejected = reply(page + b" ")
    send.side_effect = [rejected, reply(page)]
    with pytest.raises(UpstreamError):
        await run("https://site.test/")
    assert rejected.is_closed
    assert (await run("https://site.test/")).links == ["https://site.test/child"]


@pytest.mark.parametrize("encoding", ["gzip, gzip", "unknown", "gzip"])
async def test_encoding_failure_is_upstream_error(network, encoding):
    _, send = network
    response = httpx.Response(
        200, headers={"Content-Encoding": encoding}, stream=httpx.ByteStream(b"invalid")
    )
    send.return_value = response
    with pytest.raises(UpstreamError):
        await run("https://site.test/")
    assert response.is_closed


async def test_page_wire_limit_closes_before_reading(network, monkeypatch):
    _, send = network
    monkeypatch.setattr("agent.discovery._PAGE_BYTES", 8)
    response = httpx.Response(
        200, headers={"Content-Length": "9"}, stream=httpx.ByteStream(b"")
    )
    send.return_value = response
    with pytest.raises(UpstreamError):
        await run("https://site.test/")
    assert response.is_closed and not response.is_stream_consumed


async def test_cancelled_page_closes_response(network):
    _, send = network
    started = asyncio.Event()

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            started.set()
            await asyncio.Event().wait()
            yield b""

    response = httpx.Response(200, stream=SlowStream())
    send.return_value = response
    task = asyncio.create_task(run("https://site.test/"))
    try:
        await asyncio.wait_for(started.wait(), 2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert response.is_closed
