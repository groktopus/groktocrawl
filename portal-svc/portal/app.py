"""GroktoCrawl web portal — single-search-bar UI for human users."""

import json
import logging
import os
import re
from pathlib import Path

import httpx
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from fastapi.templating import Jinja2Templates

from common.circuit_breaker import CircuitBreaker, CircuitOpenError
from common.features import is_enabled
from common.logging import setup_logging
from common.metrics import METRICS
from common.middleware import add_request_id_middleware
from common.portal_owner import FEATURE, PRIVATE_CACHE

from .retained_owner import require_retained_owner
from .retained_proxy import FEATURE as RETAINED_FEATURE
from .retained_proxy import (
    PRIVATE_HEADERS,
    build_retained_router,
    owner_headers,
)

setup_logging()
logger = logging.getLogger(__name__)

AGENT_BASE_URL = os.getenv("AGENT_BASE_URL", "http://agent-svc:8080")
# Strip any trailing slash so the join with "/v2/answer" is always clean.
BASE = AGENT_BASE_URL.rstrip("/")
ANSWER_URL = f"{BASE}/v2/answer"

# ── Circuit breaker for agent-svc proxy ─────────────────────────
# Protects against cascading failures when agent-svc is unhealthy.
_agent_circuit_breaker = CircuitBreaker(
    failure_threshold=int(os.getenv("CIRCUIT_BREAKER_FAILURE_THRESHOLD", "5")),
    cooldown_seconds=float(os.getenv("CIRCUIT_BREAKER_COOLDOWN_SECONDS", "30.0")),
)

templates = Jinja2Templates(
    directory=os.path.join(os.path.dirname(__file__), "templates")
)

app = FastAPI(
    title="GroktoCrawl Portal",
    version="0.1.0",
    description="Web portal for GroktoCrawl — self-hosted AI research.",
)

# ── Instrumentation ──────────────────────────────────────────
add_request_id_middleware(app)
app.include_router(build_retained_router(BASE))
_queries_counter = METRICS.counter("portal_queries_total", "Total portal queries")


@app.get("/health")
async def health():
    return {"status": "ok", "service": "portal-svc"}


@app.get("/metrics")
async def metrics():
    """Prometheus-compatible OpenMetrics endpoint."""
    return PlainTextResponse(
        METRICS.generate_openmetrics(),
        media_type="application/openmetrics-text; version=1.0.0",
    )


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    if is_enabled(RETAINED_FEATURE):
        owner_headers(request)
        return templates.TemplateResponse(
            request=request,
            name="retained_home.html",
            headers=PRIVATE_HEADERS,
            context={
                "legacy_fallback": is_enabled(
                    "portal_retained_research_legacy_fallback"
                )
            },
        )
    return templates.TemplateResponse(request=request, name="index.html")


def _research_options(request: Request) -> dict[str, dict[str, str]]:
    # The server credential is for these two research actions only. Browser
    # headers cannot replace it, and the retained workspace keeps caller scope.
    expected_origin = os.getenv("PORTAL_PUBLIC_ORIGIN", "").rstrip("/") or str(
        request.base_url
    ).rstrip("/")
    key_file = os.getenv("PORTAL_AGENT_API_KEY_FILE")
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    if ((key_file or origin is not None) and origin != expected_origin) or (
        fetch_site is not None and fetch_site != "same-origin"
    ):
        raise HTTPException(status_code=403, detail="Foreign research origin")

    if not key_file:
        return {}
    try:
        key = Path(key_file).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        key = ""
    if not key or any(not 33 <= ord(char) <= 126 for char in key):
        raise HTTPException(
            status_code=503, detail="Portal research credential unavailable"
        )
    return {"headers": {"Authorization": f"Bearer {key}"}}


def _proxy_error(content: str) -> bytes:
    event = {"type": "error", "content": content}
    return f"event: error\ndata: {json.dumps(event)}\n\n".encode()


def _proxy_research(request: Request, url: str, payload: dict) -> StreamingResponse:
    options = _research_options(request)
    _queries_counter.inc()

    async def proxy_stream():
        try:
            await _agent_circuit_breaker.check()
        except CircuitOpenError as exc:
            logger.warning("Circuit breaker open for portal research")
            yield f"event: error\ndata: {json.dumps(exc.detail)}\n\n".encode()
            return

        try:
            async with (
                httpx.AsyncClient(timeout=None, trust_env=False) as client,
                client.stream("POST", url, json=payload, **options) as response,
            ):
                if response.status_code >= 500:
                    await _agent_circuit_breaker.record_failure()
                if response.status_code in (401, 403):
                    yield _proxy_error(
                        "The research backend rejected the portal credential."
                    )
                elif response.status_code >= 400:
                    body = await response.aread()
                    yield f"event: error\ndata: {body.decode(errors='replace')}\n\n".encode()
                else:
                    await _agent_circuit_breaker.record_success()
                    async for chunk in response.aiter_bytes():
                        yield chunk
        except httpx.TransportError:
            await _agent_circuit_breaker.record_failure()
            logger.warning("Agent unavailable during portal research")
            yield _proxy_error("Service unavailable")

    return StreamingResponse(proxy_stream(), media_type="text/event-stream")


@app.post("/ask")
async def ask(request: Request, query: str = Form(...), num_sources: int = Form(5)):
    """Stream grounded Q&A through the fixed agent endpoint."""
    return _proxy_research(
        request,
        ANSWER_URL,
        {"query": query, "num_sources": num_sources, "stream": True},
    )


@app.post("/ask/deep")
async def ask_deep(request: Request, query: str = Form(...)):
    """Stream deep research through the fixed agent endpoint."""
    return _proxy_research(
        request, f"{BASE}/v2/agent", {"prompt": query, "stream": True}
    )


@app.get("/workspace", response_class=HTMLResponse)
async def workspace_page(request: Request):
    """Thin retained-root browser; no browser persistence of private content."""
    if is_enabled(FEATURE):
        require_retained_owner(request)
        return templates.TemplateResponse(
            request=request, name="workspace.html", headers=PRIVATE_CACHE
        )
    return templates.TemplateResponse(request=request, name="workspace.html")


def _workspace_headers(request: Request) -> dict[str, str]:
    if is_enabled(FEATURE):
        return require_retained_owner(request)
    return {
        key: request.headers[key]
        for key in ("authorization", "x-api-key", "x-groktocrawl-api-key")
        if key in request.headers
    }


@app.get("/workspace/api/{path:path}")
async def workspace_proxy(path: str, request: Request):
    """Allow only named read operations; forward caller authorization, never URLs."""
    if not re.fullmatch(
        r"(?:capabilities|workspace(?:/[a-zA-Z0-9-]+)?|artifact-sets/[a-zA-Z0-9-]+|artifacts/[a-zA-Z0-9-]+|research/[a-zA-Z0-9-]+/evidence/[a-zA-Z0-9-]+)",
        path,
    ):
        return PlainTextResponse("Unknown workspace operation", status_code=404)
    headers = _workspace_headers(request)
    async with httpx.AsyncClient(
        timeout=30.0, trust_env=not is_enabled(FEATURE)
    ) as client:
        response = await client.get(
            f"{BASE}/experimental/research/v1/{path}",
            headers=headers,
            params=request.query_params,
        )
    return Response(
        response.content,
        status_code=response.status_code,
        media_type=response.headers.get("content-type", "application/json"),
        headers=PRIVATE_CACHE if is_enabled(FEATURE) else {"Cache-Control": "no-store"},
    )


@app.api_route("/workspace/action/{path:path}", methods=["POST", "DELETE"])
async def workspace_action(path: str, request: Request):
    """Proxy explicitly selected actions with no arbitrary destination or method."""
    allowed = {
        "POST": r"workspace/[a-zA-Z0-9-]+/actions",
        "DELETE": r"research/[a-zA-Z0-9-]+",
    }
    if not re.fullmatch(allowed[request.method], path):
        raise HTTPException(status_code=404, detail="Unknown workspace action")
    headers = _workspace_headers(request)
    if not is_enabled(FEATURE):
        origin = request.headers.get("origin")
        if origin is not None and origin != str(request.base_url).rstrip("/"):
            raise HTTPException(status_code=403, detail="Foreign workspace origin")
    if int(request.headers.get("content-length", "0")) > 8192:
        raise HTTPException(status_code=413, detail="Workspace action too large")
    body = await request.body()
    if len(body) > 8192:
        raise HTTPException(status_code=413, detail="Workspace action too large")
    if "content-type" in request.headers:
        headers["content-type"] = request.headers["content-type"]
    async with httpx.AsyncClient(
        timeout=30.0, trust_env=not is_enabled(FEATURE)
    ) as client:
        response = await client.request(
            request.method,
            f"{BASE}/experimental/research/v1/{path}",
            headers=headers,
            content=body,
        )
    return Response(
        response.content,
        status_code=response.status_code,
        media_type=response.headers.get("content-type", "application/json"),
        headers=PRIVATE_CACHE if is_enabled(FEATURE) else {"Cache-Control": "no-store"},
    )
