"""HTTP acquisition with bounded redirects and a vetted destination per hop."""

from __future__ import annotations

import asyncio
import os
from urllib.parse import urlsplit

from curl_cffi import requests
from curl_cffi.const import CurlInfo, CurlOpt

from common.capture_destination import (
    DestinationAuthority,
    DestinationConnectionError,
    DestinationDeniedError,
    IPAddress,
    resolve_and_validate,
)
from common.source_http import parse_source_url, redirect_source_url

from .operator_proxy import fetch_through_operator_proxy, validate_operator_proxy
from .settings import load_settings
from .source_http import (
    SourceCurlOptions,
    capture_egress_proxy_url,
    capture_gateway_hostname_is_public,
    source_curl_options,
)

_REDIRECTS = {301, 302, 303, 307, 308}
_MAX_HOPS = 6


def private_url_allowlisted(url: str) -> bool:
    """Match an explicitly trusted fixture hostname."""
    host = urlsplit(url).hostname or ""
    return any(
        host == allowed.strip().lower()
        for allowed in load_settings().scraper_private_url_allowlist.split(",")
        if allowed.strip()
    )


def source_client_for(url: str) -> PublicSourceClient:
    return PublicSourceClient(
        private_origin=url if private_url_allowlisted(url) else None
    )


def _authority_for_resolution(url: str, port: int) -> str:
    authority = urlsplit(url).netloc
    if ":" not in authority.rsplit("]", 1)[-1]:
        return f"{authority}:{port}"
    return authority


class PublicSourceClient:
    def __init__(self, *, private_origin: str | None = None) -> None:
        origin = (
            urlsplit(parse_source_url(private_origin)[0]) if private_origin else None
        )
        self._private_origin = (origin.scheme, origin.netloc) if origin else None

    async def _options(
        self, url: str, *, allow_private: bool
    ) -> tuple[
        str, SourceCurlOptions, tuple[DestinationAuthority, IPAddress, str] | None
    ]:
        url, authority = parse_source_url(url)
        proxy = capture_egress_proxy_url()
        split = urlsplit(url)
        host_port = _authority_for_resolution(url, authority.port)
        if proxy is not None:
            # The gateway revalidates names at dial time. Preflight also
            # guards cache reuse, where no connection would reach the gateway.
            if authority.literal is None:
                if not await capture_gateway_hostname_is_public(authority.host):
                    raise DestinationDeniedError()
            else:
                await resolve_and_validate(host_port)
            return url, source_curl_options(compatibility_proxy=None), None

        operator_proxy = os.getenv("SCRAPER_PROXY_URL")
        if operator_proxy:
            operator_proxy = validate_operator_proxy(operator_proxy)
        private_origin = (
            operator_proxy is None
            and allow_private
            and self._private_origin
            == (
                split.scheme,
                split.netloc,
            )
        )
        _, addresses = await (
            resolve_and_validate(host_port, allow_private_networks=True)
            if private_origin
            else resolve_and_validate(host_port)
        )
        if operator_proxy:
            return url, {}, (authority, addresses[0], operator_proxy)
        # Passing a numeric peer through RESOLVE preserves the original
        # HTTP Host and TLS SNI/certificate verification.
        options: dict = {CurlOpt.NOPROXY: "*"}
        if authority.literal is None:
            peers = ",".join(
                f"[{ip}]" if ip.version == 6 else str(ip) for ip in addresses
            )
            options[CurlOpt.RESOLVE] = [f"{authority.host}:{authority.port}:{peers}"]
        return url, {"trust_env": False, "curl_options": options}, None

    async def validate(self, url: str, *, allow_private: bool = True) -> str:
        """Vet a destination even when there is no outbound HTTP request."""
        canonical, _, _ = await self._options(url, allow_private=allow_private)
        return canonical

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        allow_redirects: bool = True,
        timeout: float = 15,
    ) -> requests.Response:
        return await self._request(
            "get",
            url,
            headers=headers,
            allow_redirects=allow_redirects,
            timeout=timeout,
        )

    async def head(
        self,
        url: str,
        *,
        allow_redirects: bool = True,
        timeout: float = 10,
    ) -> requests.Response:
        return await self._request(
            "head", url, headers=None, allow_redirects=allow_redirects, timeout=timeout
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None,
        allow_redirects: bool,
        timeout: float,
    ) -> requests.Response:
        try:
            async with asyncio.timeout(timeout):
                for hop in range(_MAX_HOPS):
                    url, options, operator_proxy = await self._options(
                        url, allow_private=hop == 0
                    )
                    if operator_proxy is not None:
                        response = await fetch_through_operator_proxy(
                            method,
                            url,
                            *operator_proxy,
                            headers=headers,
                        )
                    else:
                        response = await self._send_curl(method, url, options, headers)
                    location = response.headers.get("location")
                    if (
                        not allow_redirects
                        or response.status_code not in _REDIRECTS
                        or not location
                    ):
                        return response
                    url = redirect_source_url(url, location)
        except TimeoutError as exc:
            if os.getenv("SCRAPER_PROXY_URL") or capture_egress_proxy_url():
                raise DestinationConnectionError() from exc
            raise
        raise DestinationDeniedError()

    async def _send_curl(
        self,
        method: str,
        url: str,
        options: SourceCurlOptions,
        headers: dict[str, str] | None,
    ) -> requests.Response:
        guarded = bool(options.get("proxy"))
        curl_infos = [CurlInfo.HTTP_CONNECTCODE] if guarded else None
        # Use a new handle per hop so DNS cache, cookies and
        # connections are scoped to the validated request.
        async with requests.AsyncSession(
            impersonate="chrome131", curl_infos=curl_infos, **options
        ) as client:
            try:
                send = client.get if method == "get" else client.head
                response = await send(url, headers=headers, allow_redirects=False)
            except requests.RequestsError as exc:
                if not guarded:
                    raise
                if (
                    exc.response is not None
                    and exc.response.infos.get(CurlInfo.HTTP_CONNECTCODE) == 403
                ):
                    raise DestinationDeniedError() from exc
                raise DestinationConnectionError() from exc
        if (
            guarded
            and response.status_code >= 400
            and response.headers.get("Capture-Egress-Error")
            == str(response.status_code)
        ):
            if response.status_code == 403:
                raise DestinationDeniedError()
            raise DestinationConnectionError()

        return response
