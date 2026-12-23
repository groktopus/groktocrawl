"""Map route handler — discover links on a page."""

import asyncio
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Request

from common.capture_destination import DestinationDeniedError, DestinationError

from ..discovery import DiscoveryClient
from ..exceptions import InvalidRequestError, UpstreamError
from ..link_extractor import extract_links, filter_links
from ..models import MapRequest, MapResponse

router = APIRouter()


async def _fetch_page(raw_url: str) -> tuple[str, str]:
    async with DiscoveryClient() as client:
        response = await client.fetch(
            raw_url, timeout=30, allow_private_origin=True, max_redirects=5
        )
    if response.status_code != 200:
        raise UpstreamError(f"Site returned HTTP {response.status_code}")
    return response.text, str(response.url)


@router.post("/v2/map", response_model=MapResponse)
async def map_site(request: Request, body: MapRequest) -> MapResponse:
    try:
        async with asyncio.timeout(30):
            html, final_url = await _fetch_page(body.url)
    except (InvalidRequestError, UpstreamError):
        raise
    except DestinationDeniedError as exc:
        raise InvalidRequestError("Unsupported map destination") from exc
    except httpx.TooManyRedirects as exc:
        raise UpstreamError("Too many redirects") from exc
    except (httpx.InvalidURL, ValueError) as exc:
        raise InvalidRequestError("Invalid map URL") from exc
    except (DestinationError, httpx.HTTPError, OSError, TimeoutError) as exc:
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
