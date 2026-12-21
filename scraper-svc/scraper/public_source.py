"""Bound public URL acquisition to validated peers, including redirect hops."""

import asyncio
import os
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

from curl_cffi import requests
from curl_cffi.const import CurlOpt

from common.capture_destination import (
    DestinationDeniedError,
    parse_authority,
    resolve_and_validate,
)

from .source_http import (
    SourceCurlOptions,
    SourceTransportConfigurationError,
    capture_egress_proxy_url,
    source_curl_options,
)

_REDIRECTS = {301, 302, 303, 307, 308}
_MAX_HOPS = 6


class PublicSourceClient:
    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        allow_redirects: bool = True,
        timeout: float = 15,
    ) -> requests.Response:
        async with asyncio.timeout(timeout):
            for _ in range(_MAX_HOPS):
                if any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in url):
                    raise DestinationDeniedError()
                parsed = urlsplit(url)
                if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                    raise DestinationDeniedError()
                default_port = 443 if parsed.scheme == "https" else 80
                host_port = parsed.netloc
                if ":" not in host_port.rsplit("]", 1)[-1]:
                    host_port += f":{default_port}"
                authority = parse_authority(host_port)
                host = (
                    f"[{authority.host}]" if ":" in authority.host else authority.host
                )
                netloc = (
                    host
                    if authority.port == default_port
                    else f"{host}:{authority.port}"
                )
                url = urlunsplit(
                    (parsed.scheme, netloc, parsed.path or "/", parsed.query, "")
                )

                options: SourceCurlOptions
                if capture_egress_proxy_url() is not None:
                    # The configured gateway binds its own vetted connection.
                    options = source_curl_options(compatibility_proxy=None)
                else:
                    if os.getenv("SCRAPER_PROXY_URL"):
                        raise SourceTransportConfigurationError(
                            "public-seed-requires-guarded-source-proxy"
                        )
                    _, addresses = await resolve_and_validate(host_port)
                    curl_options: dict[CurlOpt, Any] = {CurlOpt.NOPROXY: "*"}
                    if authority.literal is None:
                        peers = ",".join(
                            f"[{ip}]" if ip.version == 6 else str(ip)
                            for ip in addresses
                        )
                        curl_options[CurlOpt.RESOLVE] = [
                            f"{authority.host}:{authority.port}:{peers}"
                        ]
                    options = {"trust_env": False, "curl_options": curl_options}

                # A new handle per hop cannot reuse another hop's DNS cache,
                # connection or cookies. Keep the real hostname for Host and TLS.
                async with requests.AsyncSession(
                    impersonate="chrome131", **options
                ) as client:
                    response = await client.get(
                        url, headers=headers, allow_redirects=False
                    )
                location = response.headers.get("location")
                if (
                    not allow_redirects
                    or response.status_code not in _REDIRECTS
                    or not location
                ):
                    return response
                url = urljoin(url, location)
        raise DestinationDeniedError()
