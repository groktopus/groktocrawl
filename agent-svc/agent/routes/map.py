"""Map route handler — discover links on a page."""

import asyncio
import os
import socket
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Request

from common.url import is_private_host_literal

from ..exceptions import InvalidRequestError, UpstreamError
from ..link_extractor import extract_links, filter_links
from ..models import MapRequest, MapResponse

_MAX_REDIRECTS = 5
_FIXTURE_PIN = Path("/run/map-test-site.ip")

router = APIRouter()


async def _checked_request(url: httpx.URL) -> httpx.Request:
    host = url.raw_host.decode("ascii")
    if (
        url.scheme not in ("http", "https")
        or not host
        or url.userinfo
        or "%" in host
        or is_private_host_literal(host.rstrip("."))
    ):
        raise InvalidRequestError("Unsupported map destination")

    answers = await asyncio.get_running_loop().getaddrinfo(
        host,
        url.port or (443 if url.scheme == "https" else 80),
        type=socket.SOCK_STREAM,
    )
    if not answers:
        raise UpstreamError()
    addresses = [ip_address(str(answer[4][0])) for answer in answers]
    # Only the isolated integration stack opts into this exact fixture origin.
    fixture = (
        os.getenv("MAP_ALLOW_TEST_SITE") == "1"
        and url.scheme == "http"
        and host == "test-site"
        and url.port == 8000
    )
    if fixture:
        if not _FIXTURE_PIN.is_file() or {str(addr) for addr in addresses} != {
            _FIXTURE_PIN.read_text().strip()
        }:
            raise InvalidRequestError("Unsupported map destination")
    elif any(
        not addr.is_global or is_private_host_literal(str(addr)) for addr in addresses
    ):
        raise InvalidRequestError("Unsupported map destination")

    # Pin the socket to the vetted IP, retaining the origin for HTTP and TLS.
    return httpx.Request(
        "GET",
        url.copy_with(host=str(addresses[0])),
        headers={"Host": url.netloc.decode("ascii")},
        extensions={"sni_hostname": host},
    )


async def _fetch_page(raw_url: str) -> tuple[str, str]:
    async with httpx.AsyncClient(
        trust_env=False,
        follow_redirects=False,
        timeout=15,
        limits=httpx.Limits(max_keepalive_connections=0),
    ) as client:
        url = httpx.URL(raw_url)
        for _ in range(_MAX_REDIRECTS + 1):
            response = await client.send(await _checked_request(url))
            if response.status_code == 200:
                return response.text, str(url)
            if not response.has_redirect_location:
                raise UpstreamError(f"Site returned HTTP {response.status_code}")
            url = url.join(response.headers["location"])
        raise UpstreamError("Too many redirects")


@router.post("/v2/map", response_model=MapResponse)
async def map_site(request: Request, body: MapRequest) -> MapResponse:
    try:
        async with asyncio.timeout(30):
            html, final_url = await _fetch_page(body.url)
    except (InvalidRequestError, UpstreamError):
        raise
    except (httpx.InvalidURL, ValueError) as exc:
        raise InvalidRequestError("Invalid map URL") from exc
    except (httpx.HTTPError, OSError) as exc:
        raise UpstreamError() from exc

    all_links = extract_links(html, final_url)
    # Filter links by domain scope (default: same-origin only)
    base_domain = (urlparse(final_url).hostname or "").lower()
    filtered = filter_links(
        all_links,
        base_domain=base_domain,
        allow_subdomains=body.allow_subdomains,
        allow_external_links=body.allow_external_links,
    )

    # Apply limit (truncates AFTER filtering)
    result = filtered[: body.limit]

    # Apply search filter (case-insensitive substring match)
    if body.search:
        result = [link for link in result if body.search.lower() in link.lower()]

    return MapResponse(links=result)
