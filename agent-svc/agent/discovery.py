"""Public HTTP discovery transport for homepage and sitemap reads."""

import asyncio
import os
import socket
import zlib
from collections.abc import AsyncIterable, AsyncIterator, Callable
from ipaddress import IPv4Address, ip_address, ip_network
from pathlib import Path

import httpx

from common.capture_destination import (
    DestinationAuthority,
    DestinationDeniedError,
    resolve_and_validate,
)
from common.source_http import SourceHTTPTransport, get_source, parse_source_url

_FIXTURE_PIN = Path("/run/map-test-site.ip")
_FIXTURE_NETWORKS = tuple(
    ip_network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_PAGE_BYTES = 10 * 1024 * 1024
_DECODE_CHUNK_BYTES = 64 * 1024


class DiscoveryBodyError(ValueError):
    """A discovery document exceeded policy or could not be decoded."""


async def _fixture_peer(
    authority: DestinationAuthority, scheme: str
) -> IPv4Address | None:
    """Allow the isolated integration stack's exact fixture origin and peer."""
    if not (
        os.getenv("MAP_ALLOW_TEST_SITE") == "1"
        and scheme == "http"
        and authority.host == "test-site"
        and authority.port == 8000
    ):
        return None
    try:
        pin = ip_address(_FIXTURE_PIN.read_text().strip())
    except (OSError, ValueError) as exc:
        raise DestinationDeniedError() from exc
    if not isinstance(pin, IPv4Address) or not any(
        pin in net for net in _FIXTURE_NETWORKS
    ):
        raise DestinationDeniedError()
    async with asyncio.timeout(2):
        answers = await asyncio.get_running_loop().getaddrinfo(
            authority.host, authority.port, type=socket.SOCK_STREAM
        )
    if {str(answer[4][0]) for answer in answers} != {str(pin)}:
        raise DestinationDeniedError()
    return pin


async def validate_cached_source(url: str) -> None:
    """Recheck destination policy before serving an existing crawl response."""
    canonical, authority = parse_source_url(url)
    parsed = httpx.URL(canonical)
    if await _fixture_peer(authority, parsed.scheme) is None:
        host = f"[{authority.host}]" if ":" in authority.host else authority.host
        await resolve_and_validate(f"{host}:{authority.port}")


class DiscoveryClient(httpx.AsyncClient):
    """Route every HTTP request through the discovery destination policy."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(
            transport=SourceHTTPTransport(
                private_peer=_fixture_peer, transport=transport
            ),
            trust_env=False,
            follow_redirects=False,
            timeout=15,
        )

    async def fetch(
        self,
        url: str,
        *,
        timeout: float = 15,
        allow_private_origin: bool = False,
        stream: bool = False,
        max_redirects: int = 20,
    ) -> httpx.Response:
        async with asyncio.timeout(timeout):
            response = await get_source(
                self,
                url,
                timeout=timeout,
                allow_private_origin=allow_private_origin,
                headers={"Accept-Encoding": "gzip, identity"},
                stream=True,
                max_redirects=max_redirects,
            )
            if stream:
                return response
            try:
                body = bytearray()
                if response.status_code not in {204, 205, 304}:
                    async for chunk in discovery_document_chunks(
                        response,
                        max_bytes=_PAGE_BYTES,
                        charge_wire=lambda _: None,
                        charge_decoded=lambda _: None,
                        gzip_file=False,
                    ):
                        body.extend(chunk)
                # As with HTTPX.aread(), retain the wire headers alongside decoded
                # bytes. Attach them after construction to avoid a second decode.
                buffered = httpx.Response(
                    response.status_code,
                    request=response.request,
                    history=response.history,
                    extensions=response.extensions,
                    content=bytes(body),
                )
                buffered.headers = response.headers.copy()
                return buffered
            except DiscoveryBodyError as exc:
                raise httpx.DecodingError(
                    "Invalid or oversized discovery response", request=response.request
                ) from exc
            finally:
                await response.aclose()


async def _bounded_chunks(
    chunks: AsyncIterable[bytes], limit: int, charge: Callable[[int], None]
) -> AsyncIterator[bytes]:
    size = 0
    async for chunk in chunks:
        charge(len(chunk))
        size += len(chunk)
        if size > limit:
            raise DiscoveryBodyError("Discovery document exceeds its byte limit")
        await asyncio.sleep(0)
        yield chunk


async def _inflate_gzip(chunks: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    decoder = zlib.decompressobj(wbits=31)
    try:
        async for chunk in chunks:
            while chunk:
                if decoder.eof:
                    decoder = zlib.decompressobj(wbits=31)
                decoded = decoder.decompress(chunk, _DECODE_CHUNK_BYTES)
                chunk = decoder.unused_data if decoder.eof else decoder.unconsumed_tail
                if decoded:
                    yield decoded
    except zlib.error as exc:
        raise DiscoveryBodyError("Invalid gzip payload") from exc
    if not decoder.eof:
        raise DiscoveryBodyError("Truncated gzip payload")


async def discovery_document_chunks(
    response: httpx.Response,
    *,
    max_bytes: int,
    charge_wire: Callable[[int], None],
    charge_decoded: Callable[[int], None],
    gzip_file: bool = True,
) -> AsyncIterator[bytes]:
    """Read a bounded HTTP body, decoding HTTP gzip and a possible gzip file."""
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding == "x-gzip":
        encoding = "gzip"
    if encoding not in {"identity", "gzip"}:
        raise DiscoveryBodyError("Unsupported discovery content encoding")
    content_length = response.headers.get("content-length")
    expected = None
    if content_length is not None:
        if (
            len(content_length) > 20
            or not content_length.isascii()
            or not content_length.isdecimal()
        ):
            raise DiscoveryBodyError("Invalid discovery content length")
        expected = int(content_length)
        if expected > max_bytes:
            raise DiscoveryBodyError("Discovery document exceeds its wire limit")

    async def raw_body() -> AsyncIterator[bytes]:
        wire_bytes = 0
        async for chunk in _bounded_chunks(
            response.aiter_raw(), max_bytes, charge_wire
        ):
            wire_bytes += len(chunk)
            yield chunk
        if expected is not None and wire_bytes != expected:
            raise DiscoveryBodyError(
                "Discovery body length does not match Content-Length"
            )

    chunks = raw_body()
    if encoding == "gzip":
        chunks = _bounded_chunks(_inflate_gzip(chunks), max_bytes, charge_decoded)

    # Servers may encode a gzip file with HTTP gzip as well. Inspect only the
    # prefix and unwind at most those two explicitly bounded layers.
    prefix = b""
    while len(prefix) < 2:
        chunk = await anext(chunks, None)
        if chunk is None:
            break
        prefix += chunk

    async def prefixed() -> AsyncIterator[bytes]:
        if prefix:
            yield prefix
        async for chunk in chunks:
            yield chunk

    if gzip_file and prefix.startswith(b"\x1f\x8b"):
        output = _bounded_chunks(_inflate_gzip(prefixed()), max_bytes, charge_decoded)
    elif encoding == "identity":
        output = _bounded_chunks(prefixed(), max_bytes, charge_decoded)
    else:
        output = prefixed()
    async for chunk in output:
        yield chunk
