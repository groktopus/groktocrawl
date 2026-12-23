"""FastAPI application for the scraper service.

Single endpoint: POST /scrape — takes a URL, returns clean markdown.
"""

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from enum import StrEnum

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict

from common.capture_destination import DestinationDeniedError, DestinationError
from common.logging import setup_logging
from common.metrics import METRICS
from common.middleware import add_request_id_middleware
from common.service_auth import SERVICE_AUTH_HEADER, service_authorized
from common.stage_metrics import inc_counter, observe_elapsed

from .browser_recovery import stop_container_recycle
from .cookie_store import close_client, get_client
from .exceptions import (
    BarrierDetectedError,
    BrowserError,
    CaptchaError,
    DestinationValidationUnavailableError,
    GroktoCrawlError,
    PrivateURLBlockedError,
    SourceResponseLimitError,
    UpstreamError,
)
from .fetch import _private_destination_error, scrape_public_seed, smart_scrape
from .meta import fetch_meta_tags
from .operator_proxy import SourceResponseTooLargeError
from .process_health import process_capacity
from .source_http import SourceTransportConfigurationError

setup_logging()
logger = logging.getLogger(__name__)

# Cache for Playwright browser availability — probed at startup.
_browser_available: bool | None = None
_BROWSER_POOL_SHUTDOWN_TIMEOUT_SECONDS = 10.0
_browser_probe_lock = asyncio.Lock()


async def _probe_browser() -> bool | None:
    """Attempt to launch a minimal Playwright browser and report success.

    Uses the same stealth launch args as Tier 3 (``create_stealth_browser``)
    so the probe accurately reflects whether the real scraping pipeline
    can start Chromium — including Docker-specific requirements like
    ``--no-sandbox`` and ``--disable-dev-shm-usage``.

    Runs once per service startup. Does NOT install system deps — that
    must happen in the Dockerfile. This detects missing shared libraries
    (libglib-2.0.so.0 etc.) or other runtime failures that prevent
    Chromium from starting.
    """
    if process_capacity()["state"] == "degraded":
        logger.warning("Skipping Playwright startup probe: process capacity is low")
        return None
    try:
        from playwright.async_api import async_playwright

        from .stealth import STEALTH_BROWSER_ARGS

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=STEALTH_BROWSER_ARGS)
            await browser.close()
        return True
    except Exception as exc:
        logger.warning("Playwright browser probe failed: %s", exc)
        return False


async def _refresh_browser_probe_if_capacity_available() -> None:
    """Retry a startup probe skipped for low capacity once headroom recovers."""
    global _browser_available
    if _browser_available is not None or process_capacity()["state"] != "ok":
        return
    async with _browser_probe_lock:
        if _browser_available is not None or process_capacity()["state"] != "ok":
            return
        _browser_available = await _probe_browser()
        logger.info("Playwright browser availability refreshed: %s", _browser_available)


class VerbosityLevel(StrEnum):
    compact = "compact"  # ~300 chars of body text
    standard = "standard"  # Current behavior (readability extraction)
    full = "full"  # Complete page text including structural markup


class SectionCategory(StrEnum):
    header = "header"
    navigation = "navigation"
    banner = "banner"
    body = "body"
    sidebar = "sidebar"
    footer = "footer"
    metadata = "metadata"


class ExtrasOptions(BaseModel):
    links: int | None = None  # Max external links to extract
    imageLinks: int | None = None  # Max image URLs to extract
    codeBlocks: int | None = None  # Max code blocks to extract


class ContentsOptions(BaseModel):
    text: bool | dict | None = None  # True = full text, or dict with verbosity/sections
    highlights: bool | dict | None = (
        None  # True = auto highlights, or dict with query/maxCharacters
    )
    summary: bool | dict | None = (
        None  # True = auto summary, or dict with query/maxTokens
    )
    extras: ExtrasOptions | None = None


@asynccontextmanager
async def lifespan(app):
    """Connect to Valkey on startup, close on shutdown.

    Also loads site adapters (YouTube, etc.) — safe to call even
    if the adapters package is not yet installed. Probes Playwright
    browser availability for health check reporting.
    """
    global _browser_available

    from .adapters.base import get_registry
    from .browser_pool import close_browser_pool, get_browser_pool

    try:
        registry = get_registry()
        registry.load_all()
        logger.info("Loaded %d site adapters", len(registry._entries))
    except Exception as exc:
        logger.warning("Failed to load adapters: %s", exc)

    # Probe Playwright browser at startup (non-blocking — failure is logged, not fatal)
    try:
        _browser_available = await _probe_browser()
        logger.info("Playwright browser available: %s", _browser_available)
    except Exception as exc:
        _browser_available = False
        logger.warning("Playwright browser probe raised: %s", exc)

    pool = get_browser_pool()
    if pool.enabled:
        try:
            await pool.start()
        except Exception as exc:
            logger.warning("Browser pool startup failed; requests will retry: %s", exc)

    await get_client()
    try:
        yield
    finally:
        from .browser_pool import get_browser_pool

        close_task = asyncio.create_task(
            close_browser_pool(), name="scraper-browser-pool-shutdown"
        )
        done, _ = await asyncio.wait(
            {close_task}, timeout=_BROWSER_POOL_SHUTDOWN_TIMEOUT_SECONDS
        )
        recycle_required = False
        if not done:
            logger.error(
                "Browser pool shutdown exceeded its bound; process cleanup remains pending"
            )
            recycle_required = True
        elif get_browser_pool().quarantined:
            logger.error("Browser pool shutdown retained uncertain process ownership")
            recycle_required = True
        else:
            try:
                close_task.result()
            except Exception as exc:
                logger.warning(
                    "Browser pool shutdown failed; exception_type=%s",
                    type(exc).__name__,
                )
                recycle_required = True
        if recycle_required:
            from .browser_recovery import schedule_container_recycle

            schedule_container_recycle()
        await close_client()
        if not recycle_required:
            await stop_container_recycle()


app = FastAPI(title="GroktoCrawl Scraper", version="0.1.0", lifespan=lifespan)

# ── Instrumentation ──────────────────────────────────────────
add_request_id_middleware(
    app,
    record_metric=lambda labels, val: METRICS.histogram(
        "http_request_duration_seconds",
        "HTTP request latency by path and method",
        ["method", "path"],
    ).observe(labels, val),
)
METRICS.counter("scrape_calls_total", "Total scrape requests", ["status"])
METRICS.counter("meta_calls_total", "Total meta requests", ["status"])


class ScrapeRequest(BaseModel):
    url: str
    contents: ContentsOptions | None = None  # Optional content extraction options
    force_browser: bool = False
    lightweight_only: bool = False
    ignore_robots_txt: bool = False
    robots_user_agent: str | None = None
    scrape_options: dict | None = None
    include_output_markdown: bool = False
    preserve_html: bool = False


class PublicSeedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    public_seed_url: str


class DownloadData(BaseModel):
    """Binary content metadata for non-HTML responses."""

    filename: str
    content_type: str
    size: int
    data_url: str | None = None


class ScrapeResponse(BaseModel):
    success: bool
    data: dict | None = None
    error: str | None = None
    # Present only for degraded best-effort results (content quality below
    # QA_MIN_QUALITY_THRESHOLD). Lets callers distinguish thin-but-nonempty
    # lightweight output from genuinely acceptable content and fall through
    # to the browser tier.
    warning: str | None = None


class MetaResponse(BaseModel):
    success: bool = True
    title: str | None = None
    description: str | None = None
    og_description: str | None = None
    url: str | None = None
    error: str | None = None


class ErrorResponse(BaseModel):
    """Standard error response body for the scraper service."""

    success: bool = False
    error: str = "An unexpected error occurred"
    error_code: str = "INTERNAL_ERROR"
    details: list | dict | None = None


@app.middleware("http")
async def require_service_credential(request: Request, call_next):
    authorized = service_authorized("scraper", request.headers.get(SERVICE_AUTH_HEADER))
    if not authorized:
        if request.method == "GET" and request.url.path == "/health":
            return JSONResponse({"status": "ok"})
        return JSONResponse(
            status_code=401,
            content=ErrorResponse(
                error="Invalid or missing service credential",
                error_code="INVALID_SERVICE_CREDENTIAL",
            ).model_dump(),
        )
    return await call_next(request)


@app.exception_handler(GroktoCrawlError)
async def groktocrawl_error_handler(request: Request, exc: GroktoCrawlError):
    return JSONResponse(
        status_code=exc.status_code,
        content=ErrorResponse(
            error=exc.detail,
            error_code=exc.error_code,
            details=exc.details,
        ).model_dump(),
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    status_code = exc.status_code
    error_code_map = {
        400: "INVALID_REQUEST",
        401: "AUTH_ERROR",
        403: "AUTH_ERROR",
        404: "NOT_FOUND",
        422: "INVALID_REQUEST",
        429: "RATE_LIMITED",
        502: "UPSTREAM_ERROR",
    }
    error_code = error_code_map.get(status_code, "INTERNAL_ERROR")
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(error=detail, error_code=error_code).model_dump(),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    details_list = []
    for err in exc.errors():
        loc = err.get("loc", [])
        field = ".".join(str(p) for p in loc)
        details_list.append({"field": field, "message": err.get("msg", "")})
    return JSONResponse(
        status_code=422,
        content=ErrorResponse(
            error="Validation failed",
            error_code="INVALID_REQUEST",
            details=details_list,
        ).model_dump(),
    )


@app.get("/health")
async def health():
    await _refresh_browser_probe_if_capacity_available()
    from .fetch_tiers import browser_readiness

    capacity = process_capacity()
    browser = browser_readiness(capacity)
    browser_status = (
        "unavailable"
        if _browser_available is False
        else "unknown"
        if browser["status"] == "unknown" or _browser_available is None
        else "available"
    )
    checks = {
        "playwright": {
            "status": browser_status,
            "available": bool(_browser_available),
            "admission": browser["admission"],
            "reason": browser["reason"],
            "active": browser["active"],
            "queued": browser["queued"],
            "limit": browser["limit"],
        },
        "process_capacity": capacity,
    }
    # The service remains live for lightweight routes when browser capacity is
    # degraded. Report that tier explicitly instead of masking it as ready.
    overall = (
        "degraded"
        if browser["status"] != "ok" or _browser_available is not True
        else "ok"
    )
    return {"status": overall, "checks": checks}


@app.get("/ready/browser")
async def browser_ready():
    """Report whether new embedded browser work can be safely admitted."""
    await _refresh_browser_probe_if_capacity_available()
    from .fetch_tiers import browser_readiness

    browser = browser_readiness()
    ready = browser["status"] == "ok" and _browser_available is True
    return JSONResponse(
        {"status": "ready" if ready else "not_ready", "browser": browser},
        status_code=200 if ready else 503,
    )


@app.get("/metrics")
async def metrics():
    """Prometheus-compatible OpenMetrics endpoint."""
    return PlainTextResponse(
        METRICS.generate_openmetrics(),
        media_type="application/openmetrics-text; version=1.0.0",
    )


@app.post("/scrape", response_model=ScrapeResponse)
async def scrape(request: ScrapeRequest | PublicSeedRequest):
    """Scrape a URL and return its content as clean markdown."""
    public_seed = isinstance(request, PublicSeedRequest)
    if isinstance(request, PublicSeedRequest):
        request = ScrapeRequest(url=request.public_seed_url, lightweight_only=True)
    try:
        # When --format images is requested, force browser (Tier 3) so
        # raw_html is available for image extraction (Tier 1/2 don't capture it).
        scrape_opts = request.scrape_options or {}
        formats = scrape_opts.get("formats", [])
        needs_images = "images" in formats

        from .fetch_tiers import preservation

        captured: dict[str, str] = {}
        token = preservation.set(captured if request.preserve_html else None)
        scrape_started = time.monotonic()
        try:
            if public_seed:
                result = await scrape_public_seed(request.url)
            else:
                result = await smart_scrape(
                    request.url,
                    force_browser=(request.force_browser or needs_images)
                    and not request.lightweight_only,
                    lightweight_only=request.lightweight_only,
                    ignore_robots_txt=request.ignore_robots_txt,
                    robots_user_agent=request.robots_user_agent,
                    scrape_options=request.scrape_options,
                )
        except Exception:
            # A raise from smart_scrape bypasses the tier telemetry below; record
            # an error outcome (tier unknown) before re-raising so every scrape
            # attempt is reflected in the tier counters.
            observe_elapsed(
                "groktocrawl_scrape_tier_duration_seconds",
                "Scrape latency by source tier and outcome",
                {"tier": "unknown", "outcome": "error"},
                scrape_started,
            )
            inc_counter(
                "groktocrawl_scrape_tier_total",
                "Total scrapes by source tier and outcome",
                {"tier": "unknown", "outcome": "error"},
            )
            raise
        finally:
            preservation.reset(token)
        # Bounded tier/outcome telemetry (tier is an enum-like source string).
        tier = result.get("source", "unknown")
        if result.get("error"):
            outcome = "error"
        elif result.get("warning") or result.get("_degraded_from"):
            outcome = "degraded"
        else:
            outcome = "success"
        observe_elapsed(
            "groktocrawl_scrape_tier_duration_seconds",
            "Scrape latency by source tier and outcome",
            {"tier": tier, "outcome": outcome},
            scrape_started,
        )
        inc_counter(
            "groktocrawl_scrape_tier_total",
            "Total scrapes by source tier and outcome",
            {"tier": tier, "outcome": outcome},
        )
        if result.get("error"):
            METRICS.counter(
                "scrape_calls_total", "Total scrape requests", ["status"]
            ).inc({"status": "error"})
            if result.get("error_type") == "browser_error":
                raise BrowserError(detail=result["error"])
            if result.get("error_code") == "CAPTCHA_UNRESOLVED":
                raise CaptchaError(
                    detail=result["error"],
                    details={
                        **(result.get("barrier") or {}),
                        "recovery": result.get("recovery"),
                    },
                )
            if result.get("error_code") == "BARRIER_DETECTED":
                raise BarrierDetectedError(
                    detail=result["error"],
                    details={
                        "barrier": result.get("barrier"),
                        "recovery": result.get("recovery"),
                        **(
                            {"http_status": result["http_status"]}
                            if "http_status" in result
                            else {}
                        ),
                    },
                )
            if result.get("error_code") == "SOURCE_DESTINATION_VALIDATION_UNAVAILABLE":
                raise DestinationValidationUnavailableError(
                    detail="Source destination validation is temporarily unavailable"
                )
            if result.get("error_code") == "PRIVATE_URL_BLOCKED":
                raise PrivateURLBlockedError(
                    detail=result["error"],
                    details={"error_code": "PRIVATE_URL_BLOCKED"},
                )
            if result.get("error_code") == "SOURCE_RESPONSE_TOO_LARGE":
                raise SourceResponseLimitError(detail=result["error"])
            error_details = None
            if result.get("error_code") == "HTTP_STATUS_ERROR":
                error_details = {"http_status": result.get("http_status")}
            raise UpstreamError(
                detail=result["error"],
                details=error_details
                or (
                    {
                        "barrier": result.get("barrier"),
                        "recovery": result.get("recovery"),
                        **(
                            {"http_status": result["http_status"]}
                            if "http_status" in result
                            else {}
                        ),
                    }
                    if result.get("barrier") or result.get("recovery")
                    else None
                ),
            )
        markdown = result.get("markdown", "")
        output_markdown = markdown
        raw_html = result.get("raw_html_start", "")

        records = None
        image_html = result.get("_image_html") or raw_html
        extras = request.contents.extras if request.contents else None
        if image_html and (needs_images or (extras and (extras.imageLinks or 0) > 0)):
            from .responsive_images import discover_images

            records = discover_images(
                image_html,
                result.get("_image_url") or result.get("url") or request.url,
                result.get("_observed_images"),
            )

        # ── Content extraction options (ADR pending) ─────────────
        extras_data: dict | None = None
        if request.contents:
            # Section filtering and verbosity
            if request.contents.text:
                from .extract import filter_sections

                text_opts: dict = (
                    request.contents.text
                    if isinstance(request.contents.text, dict)
                    else {}
                )
                verbosity = text_opts.get("verbosity", "standard")
                include_sections = text_opts.get("include")
                exclude_sections = text_opts.get("exclude")

                if raw_html and verbosity != "standard":
                    markdown = filter_sections(
                        raw_html,
                        include=include_sections,
                        exclude=exclude_sections,
                        verbosity=verbosity,
                    )
                elif verbosity == "compact" and markdown:
                    # Fallback: compact verbosity from markdown (no HTML needed)
                    markdown = markdown[:300]
                elif verbosity == "full" and raw_html:
                    # Full verbosity: bypass readability, render entire page
                    from markdownify import markdownify as md

                    soup = None  # type: ignore[assignment]
                    try:
                        from bs4 import BeautifulSoup

                        soup = BeautifulSoup(raw_html, "html.parser")
                    except Exception:
                        pass
                    if soup:
                        markdown = md(str(soup), heading_style="ATX", strip=[])
                    else:
                        # Fallback: strip HTML tags with regex
                        import re

                        markdown = re.sub(r"<[^>]+>", "", raw_html).strip()
                elif include_sections or exclude_sections:
                    if raw_html:
                        markdown = filter_sections(
                            raw_html,
                            include=include_sections,
                            exclude=exclude_sections,
                            verbosity=verbosity,
                        )

            # Extras extraction
            if request.contents.extras:
                from .extract import extract_extras

                if image_html:
                    extras_data = extract_extras(
                        image_html, request.contents.extras, records=records
                    )

        data = {
            "markdown": markdown,
            "source": result.get("source", "unknown"),
            "url": request.url,
            "quality": result.get("quality"),
            "politeness": result.get("politeness"),
            "metadata": result.get("metadata"),
        }
        if extras_data:
            data["extras"] = extras_data
        if (
            captured
            and outcome == "success"
            and captured["markdown"] == output_markdown
        ):
            data["preserved_html"] = captured["html"]
            data["preserved_url"] = captured["final_url"]
        if request.include_output_markdown:
            data["output_markdown"] = output_markdown
        if result.get("download"):
            data["download"] = result["download"]

        # ── Image extraction (when requested via scrape_options.formats) ──
        if needs_images and image_html:
            from .extract import extract_images

            remove_base64 = scrape_opts.get(
                "removeBase64Images", scrape_opts.get("remove_base64_images", False)
            )
            images = extract_images(
                image_html,
                base_url=request.url,
                remove_base64_images=remove_base64,
                records=records,
            )
            data["images"] = images
        METRICS.counter("scrape_calls_total", "Total scrape requests", ["status"]).inc(
            {"status": "success"}
        )
        return ScrapeResponse(
            success=True,
            data=data,
            warning=result.get("warning"),
        )
    except GroktoCrawlError:
        raise
    except Exception as e:
        logger.exception("Scrape failed for %s", request.url)
        raise UpstreamError(detail=str(e)) from e


@app.post("/scrape/meta", response_model=MetaResponse)
async def scrape_meta(request: ScrapeRequest):
    """Extract meta tags from a URL using raw HTML (cheap, one GET).

    Returns <title>, <meta name="description">, and
    <meta property="og:description"> without full page rendering.
    """
    blocked = await _private_destination_error(request.url)
    if blocked:
        if blocked.get("error_code") == "SOURCE_DESTINATION_VALIDATION_UNAVAILABLE":
            raise DestinationValidationUnavailableError(
                detail="Source destination validation is temporarily unavailable"
            )
        raise PrivateURLBlockedError(
            detail=blocked["error"],
            details={"error_code": blocked["error_code"]},
        )
    try:
        result = await fetch_meta_tags(request.url)
        return MetaResponse(
            success=True,
            title=result.get("title"),
            description=result.get("description"),
            og_description=result.get("og_description"),
            url=request.url,
        )
    except DestinationDeniedError as exc:
        raise PrivateURLBlockedError(
            details={"error_code": "PRIVATE_URL_BLOCKED"},
        ) from exc
    except SourceResponseTooLargeError as exc:
        raise SourceResponseLimitError(detail=exc.detail) from exc
    except (DestinationError, SourceTransportConfigurationError) as exc:
        raise DestinationValidationUnavailableError(
            detail="Source destination validation is temporarily unavailable"
        ) from exc
    except Exception as e:
        logger.exception("Meta fetch failed for %s", request.url)
        raise UpstreamError(detail=str(e)) from e
