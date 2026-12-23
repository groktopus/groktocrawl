"""
Shared helper utilities for site adapters.

Auto-registration is explicitly skipped for this module in base.py.
"""

from __future__ import annotations

import logging

from common.capture_destination import DestinationError

from ..source_http import (
    SourceTransportConfigurationError,
    source_get,
    source_httpx_client,
)

logger = logging.getLogger(__name__)


async def scrape_page(url: str, timeout: float = 15.0) -> str | None:
    """Fetch a URL and extract readable content via the shared pipeline.

    Delegates to ``fetch_quality.html_to_markdown`` so adapters benefit from
    the same readability + low-yield-recovery behavior as the standard tier
    pipeline (issue #587: card-style pages no longer lose their bodies).
    Returns markdown text, or ``None`` on failure.
    """
    try:
        async with source_httpx_client(
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 (compatible; GroktoCrawl/0.7.0)"},
        ) as client:
            resp = await source_get(client, url)
            if resp.status_code != 200:
                return None

            from ..fetch_quality import html_to_markdown

            html = resp.text
            markdown = html_to_markdown(html)

            if not markdown:
                return None

            # Only prepend the title when the shared pipeline didn't already
            # emit it (structural fallback and full-page recovery paths both
            # start with an H1 of the page title).
            from bs4 import BeautifulSoup

            title_tag = BeautifulSoup(html, "html.parser").title
            title_text = title_tag.get_text(strip=True) if title_tag else ""

            first_line = markdown.split("\n", 1)[0].strip()
            starts_with_title = bool(title_text) and (
                first_line.startswith(f"# {title_text}")
                or first_line == f"# {title_text}"
            )
            if not starts_with_title:
                markdown = f"# {title_text}\n\n{markdown}"

            return markdown

    except (DestinationError, SourceTransportConfigurationError):
        raise
    except Exception as exc:
        logger.debug("Readability fallback failed for %s: %s", url, exc)
        return None
