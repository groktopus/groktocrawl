"""HTTP acquisition with a public destination policy at the transport boundary."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from .capture_destination import (
    DestinationAuthority,
    DestinationConnectionError,
    DestinationDeniedError,
    IPAddress,
    parse_authority,
    resolve_and_validate,
)

_PRIVATE_FIRST_HOP = "source_private_first_hop"
_REDIRECT_HEADERS = {"accept", "accept-language", "user-agent"}
PrivatePeer = Callable[[DestinationAuthority, str], Awaitable[IPAddress | None]]


def _check_url_text(value: str) -> None:
    if any(ch.isspace() or ord(ch) < 32 or ch in "\\\x7f" for ch in value):
        raise DestinationDeniedError()


def parse_source_url(raw_url: str) -> tuple[str, DestinationAuthority]:
    """Canonicalize an explicit HTTP(S) URL before any HTTP-client parsing."""
    _check_url_text(raw_url)
    try:
        parts = urlsplit(raw_url)
    except ValueError as exc:
        raise DestinationDeniedError() from exc
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise DestinationDeniedError()
    default_port = 443 if parts.scheme == "https" else 80
    host_port = parts.netloc
    if ":" not in host_port.rsplit("]", 1)[-1]:
        host_port += f":{default_port}"
    authority = parse_authority(host_port)
    if authority.host == "localhost" or authority.host.endswith(
        (".localhost", ".docker.internal")
    ):
        raise DestinationDeniedError()
    host = f"[{authority.host}]" if ":" in authority.host else authority.host
    netloc = host if authority.port == default_port else f"{host}:{authority.port}"
    url = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
    return url, authority


def redirect_source_url(url: str, location: str) -> str:
    """Reject ambiguous redirect text before URL joining can normalize it."""
    _check_url_text(location)
    try:
        return parse_source_url(urljoin(url, location))[0]
    except ValueError as exc:
        raise DestinationDeniedError() from exc


class SourceHTTPTransport(httpx.AsyncBaseTransport):
    """Validate each request and pin direct connections to a vetted numeric IP.

    The optional proxy must be a configured public-destination gateway. An
    injected transport receives only the pinned request, without a redirect loop.
    """

    def __init__(
        self,
        *,
        proxy_url: str | None = None,
        private_peer: PrivatePeer | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if proxy_url is not None and (
            transport is not None or private_peer is not None
        ):
            raise ValueError("The guarded proxy must own destination resolution")
        self._proxy_url = proxy_url
        self._private_peer = private_peer
        self._transport = (
            transport
            if transport is not None
            else httpx.AsyncHTTPTransport(
                proxy=proxy_url,
                trust_env=False,
                # A shared numeric IP must never reuse another authority's TLS
                # connection. Resolve and bind anew for every request.
                limits=httpx.Limits(max_keepalive_connections=0),
            )
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raw_url, authority = parse_source_url(str(request.url))
        url = httpx.URL(raw_url)
        headers = httpx.Headers(request.headers)
        headers["Host"] = url.netloc.decode("ascii")
        extensions = dict(request.extensions)
        allow_private = extensions.pop(_PRIVATE_FIRST_HOP, False)
        host = authority.host
        host_port = (
            f"[{host}]:{authority.port}" if ":" in host else f"{host}:{authority.port}"
        )
        targets: tuple[httpx.URL, ...] = (url,)
        if self._proxy_url is None:
            peer = None
            if allow_private and self._private_peer is not None:
                peer = await self._private_peer(authority, url.scheme)
            if peer is None:
                _, addresses = await resolve_and_validate(host_port)
            else:
                addresses = [peer]
            targets = tuple(url.copy_with(host=str(address)) for address in addresses)
            extensions["sni_hostname"] = host
        elif authority.literal is not None:
            await resolve_and_validate(host_port)

        def outbound(target: httpx.URL) -> httpx.Request:
            return httpx.Request(
                request.method,
                target,
                headers=headers,
                stream=request.stream,
                extensions=extensions,
            )

        # These failures occur before HTTPX sends the request. A write, read,
        # or remote-protocol failure must not dispatch it to another peer.
        for target in targets[:-1]:
            try:
                return await self._transport.handle_async_request(outbound(target))
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
        try:
            response = await self._transport.handle_async_request(outbound(targets[-1]))
        except httpx.HTTPError as exc:
            if self._proxy_url is not None:
                raise DestinationConnectionError() from exc
            raise
        if self._proxy_url is not None and response.headers.get(
            "Capture-Egress-Error"
        ) == str(response.status_code):
            await response.aclose()
            if response.status_code == 403:
                raise DestinationDeniedError()
            raise DestinationConnectionError()
        return response

    async def aclose(self) -> None:
        await self._transport.aclose()


async def get_source(
    client: httpx.AsyncClient,
    url: str,
    *,
    timeout: float = 15,
    allow_private_origin: bool = False,
    headers: dict[str, str] | None = None,
    params: Any = None,
    stream: bool = False,
    max_redirects: int = 5,
) -> httpx.Response:
    """Follow guarded GET redirects without reading redirect bodies.

    The caller owns the final response when stream is enabled.
    """
    async with asyncio.timeout(timeout):
        include_credentials = True
        history: list[httpx.Response] = []
        for hop in range(max_redirects + 1):
            url, _ = parse_source_url(url)
            if include_credentials:
                request_options: dict[str, Any] = {}
                if hop == 0 and params is not None:
                    request_options["params"] = params
                request = client.build_request(
                    "GET",
                    url,
                    headers=headers,
                    extensions={_PRIVATE_FIRST_HOP: hop == 0 and allow_private_origin},
                    **request_options,
                )
                response = await client.send(
                    request, stream=True, follow_redirects=False
                )
            else:
                safe_headers = {
                    key: value
                    for key, value in (headers or {}).items()
                    if key.lower() in _REDIRECT_HEADERS
                }
                response = await client.send(
                    httpx.Request("GET", url, headers=safe_headers),
                    auth=None,
                    stream=True,
                    follow_redirects=False,
                )
            if response.status_code not in {
                301,
                302,
                303,
                307,
                308,
            } or not response.headers.get("location"):
                response.history = history
                if not stream:
                    try:
                        await response.aread()
                    finally:
                        await response.aclose()
                return response
            await response.aclose()
            if hop == max_redirects:
                break
            target = redirect_source_url(
                str(response.url), response.headers["location"]
            )
            if urlsplit(url).netloc != urlsplit(target).netloc or (
                urlsplit(url).scheme != urlsplit(target).scheme
            ):
                include_credentials = False
            history.append(response)
            url = target
        raise httpx.TooManyRedirects("Too many redirects")
