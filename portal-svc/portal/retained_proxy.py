"""The browser facade for owner-scoped retained portal research."""

import asyncio
import json
import re
import ssl
from collections.abc import AsyncIterator
from functools import cache

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

from common.portal_owner import REPLAY_MAX_WAIT_MS
from common.research_config import bundled_research, research_enabled

from . import retained_owner

FEATURE = "portal_retained_research"
PRIVATE_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}
_ID = r"[a-zA-Z0-9-]{1,200}"
_PATHS = {
    "GET": re.compile(
        rf"(?:capabilities|workspace(?:/{_ID})?|runs/{_ID}(?:/events|/ask-stream)?"
        rf"|research/{_ID}/evidence/{_ID}|exports/{_ID}(?:/download)?)"
    ),
    "POST": re.compile(rf"(?:runs|runs/{_ID}/cancel|exports(?:/{_ID}/retry)?)"),
    "DELETE": re.compile(rf"research/{_ID}"),
}
_MAX_BODY = 65536


def _reject(status: int, detail: str) -> HTTPException:
    return HTTPException(status, detail=detail, headers=PRIVATE_HEADERS)


async def owner_headers(request: Request) -> dict[str, str]:
    if not bundled_research() and not research_enabled(FEATURE):
        raise _reject(404, "Retained research is disabled")
    return await retained_owner.require_retained_owner(request)


async def _submission(request: Request, path: str) -> dict:
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > _MAX_BODY:
            raise _reject(413, "Research submission is too large")
    try:
        body = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise _reject(422, "Invalid research submission") from exc
    if not isinstance(body, dict):
        raise _reject(422, "Invalid research submission")
    if path == "runs":
        scope = body.get("source_scope")
        if (
            not body.keys() <= {"objective", "profile", "source_scope"}
            or body.get("profile") not in ("ask", "deep")
            or not isinstance(body.get("objective"), str)
            or (
                scope is not None
                and (
                    not isinstance(scope, dict)
                    or not scope.keys() <= {"mode", "seed_urls", "allowed_hosts"}
                    or scope.get("mode") not in ("open", "seeds_only", "allowlist")
                    or any(
                        not isinstance(values, list)
                        or any(not isinstance(value, str) for value in values)
                        for values in (
                            scope.get("seed_urls", []),
                            scope.get("allowed_hosts", []),
                        )
                    )
                )
            )
        ):
            raise _reject(422, "Unsupported research inputs")
    elif path.endswith("/retry"):
        if body:
            raise _reject(422, "Unsupported archive retry inputs")
    else:
        if (
            body.keys() != {"run_id", "scope", "packaging"}
            or body["scope"] != "whole_run"
            or body["packaging"] != "zip"
            or not isinstance(body["run_id"], str)
            or not re.fullmatch(_ID, body["run_id"])
        ):
            raise _reject(422, "Unsupported research archive inputs")
        # Portal admission captures Markdown. The ZIP still includes its
        # generated offline index and source navigation pages.
        body["formats"] = ["markdown"]
    return body


def build_retained_router(agent_base: str) -> APIRouter:
    router = APIRouter(prefix="/research/api")
    upstream_base = f"{agent_base}/experimental/research/v1"

    @router.api_route("/session", methods=["GET", "POST", "DELETE"])
    async def session(request: Request) -> Response:
        if not bundled_research() and not research_enabled(FEATURE):
            raise _reject(404, "Retained research is disabled")
        return await retained_owner.research_session(request)

    @router.api_route("/{path:path}", methods=["GET", "POST", "DELETE"])
    async def proxy(path: str, request: Request) -> Response:
        if not _PATHS[request.method].fullmatch(path):
            raise _reject(404, "Unknown research operation")
        headers = await owner_headers(request)
        body = None
        if request.method == "POST" and (
            path in {"runs", "exports"} or path.endswith("/retry")
        ):
            keys = request.headers.getlist("Idempotency-Key")
            if len(keys) != 1 or not re.fullmatch(_ID, keys[0]):
                raise _reject(422, "A submission key is required")
            headers["Idempotency-Key"] = keys[0]
            body = await _submission(request, path)
        params = {}
        if path == "workspace":
            params = {
                key: value
                for key, value in request.query_params.items()
                if key in {"offset", "run_offset", "limit"}
            }
        if path.endswith("/events"):
            waits = request.query_params.getlist("wait_ms")
            if waits:
                if (
                    len(waits) != 1
                    or not re.fullmatch(r"[0-9]{1,4}", waits[0])
                    or int(waits[0]) > REPLAY_MAX_WAIT_MS
                ):
                    raise _reject(422, "Invalid research replay wait")
                params["wait_ms"] = waits[0]
            cursors = request.headers.getlist("Last-Event-ID")
            run_id = path.split("/")[1]
            if cursors and (
                len(cursors) != 1
                or not re.fullmatch(
                    rf"{re.escape(run_id)}:[1-9][0-9]{{0,19}}", cursors[0]
                )
            ):
                raise _reject(422, "Invalid research replay cursor")
            if cursors:
                headers["Last-Event-ID"] = cursors[0]
        return await _forward(
            request.method, f"{upstream_base}/{path}", path, headers, params, body
        )

    return router


@cache
def _portal_trust() -> ssl.SSLContext:
    # Reuse only verified trust roots. Request headers, cookies and connection
    # state stay with each independent client.
    return httpx.create_ssl_context(trust_env=False)


async def _forward(
    method: str,
    url: str,
    path: str,
    headers: dict[str, str],
    params: dict[str, str],
    body: dict | None,
) -> Response:
    client = httpx.AsyncClient(timeout=30.0, trust_env=False, verify=_portal_trust())
    try:
        upstream = await client.send(
            client.build_request(
                method, url, headers=headers, params=params, json=body
            ),
            stream=True,
        )
    except asyncio.CancelledError:
        await client.aclose()
        raise
    except httpx.HTTPError as exc:
        await client.aclose()
        raise _reject(503, "Research service unavailable") from exc

    async def close() -> None:
        await upstream.aclose()
        await client.aclose()

    expected = (
        "application/zip"
        if path.endswith("/download")
        else "text/event-stream"
        if path.endswith(("/events", "/ask-stream"))
        else "application/json"
    )
    if upstream.is_success and expected != "application/json":
        if upstream.headers.get("content-type", "").partition(";")[0] != expected:
            await close()
            raise _reject(502, "Unexpected research response")
        response_headers = dict(PRIVATE_HEADERS)
        if path.endswith("/ask-stream"):
            response_headers["X-Accel-Buffering"] = "no"
        if expected == "application/zip":
            export_id = path.split("/")[1]
            completeness = upstream.headers.get("X-GroktoCrawl-Archive-Completeness")
            if completeness in {"complete", "partial"}:
                response_headers["X-GroktoCrawl-Archive-Completeness"] = completeness
            response_headers["Content-Disposition"] = (
                f'attachment; filename="research-{export_id}.zip"'
            )

        async def stream() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await close()

        return StreamingResponse(
            stream(),
            upstream.status_code,
            media_type=expected,
            headers=response_headers,
            background=BackgroundTask(close),
        )
    try:
        if upstream.is_redirect:
            raise _reject(502, "Unexpected research response")
        payload = await upstream.aread()
        return Response(
            payload,
            upstream.status_code,
            media_type="application/json",
            headers=PRIVATE_HEADERS,
        )
    except httpx.HTTPError as exc:
        raise _reject(503, "Research service unavailable") from exc
    finally:
        await close()
