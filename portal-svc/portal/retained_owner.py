"""Authenticate proxy owners and manage private browser research sessions."""

import hashlib
import hmac
import os
import re
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import OutOfMemoryError, RedisError

from common.portal_owner import (
    BROWSER_SUBJECT_HEADER,
    FEATURE,
    OWNER_TOKEN_FILE,
    OWNER_TOKEN_HEADER,
    PRIVATE_CACHE,
    PROXY_TOKEN_HEADER,
    SUBJECT,
    SUBJECT_HEADER,
    read_secret,
)
from common.research_config import bundled_research, research_enabled

_COOKIE = "groktocrawl-research"
_SECURE_COOKIE = "__Host-" + _COOKIE
_BROWSER_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_TTL_SECONDS = 90 * 24 * 60 * 60
_SESSION_PREFIX = "portal:research:session:v1:"
_PROXY_TOKEN_FILE = "PORTAL_RESEARCH_PROXY_TOKEN_FILE"
_AGENT_KEY_FILE = "PORTAL_AGENT_API_KEY_FILE"


def _error(status: int, detail: str) -> HTTPException:
    return HTTPException(status, detail, headers=PRIVATE_CACHE)


def _proxy_configured() -> bool:
    return bool(os.getenv(_PROXY_TOKEN_FILE))


def _cookie_values(request: Request) -> list[tuple[str, str]]:
    values = []
    for field in request.headers.getlist("Cookie"):
        for pair in field.split(";"):
            name, separator, value = pair.strip().partition("=")
            if name in {_COOKIE, _SECURE_COOKIE}:
                values.append((name, value if separator else ""))
    return values


def requires_retained_workspace_owner(request: Request) -> bool:
    """Select owner verification on compatibility routes without a scope fallback."""

    if (
        _proxy_configured()
        or _cookie_values(request)
        or any(
            name in request.headers
            for name in (
                SUBJECT_HEADER,
                PROXY_TOKEN_HEADER,
                BROWSER_SUBJECT_HEADER,
                OWNER_TOKEN_HEADER,
            )
        )
    ):
        return True
    if bundled_research():
        return not any(
            name in request.headers
            for name in ("Authorization", "X-API-Key", "X-GroktoCrawl-API-Key")
        )
    return research_enabled(FEATURE)


def _origin(request: Request, *, proxy: bool) -> str:
    origin = os.getenv("PORTAL_PUBLIC_ORIGIN", "").rstrip("/")
    if not origin and not proxy and len(request.headers.getlist("Host")) == 1:
        origin = f"{request.url.scheme}://{request.url.netloc}"
    try:
        parsed = urlsplit(origin)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and parsed.netloc.isascii()
            and parsed.username is None
            and origin == f"{parsed.scheme}://{parsed.netloc}"
        ):
            # Check that a supplied port parses even when no port is necessary.
            _ = parsed.port
            return origin
    except ValueError:
        pass
    raise _error(503, "Portal research origin unavailable")


def _check_origin(request: Request, origin: str) -> None:
    if request.method not in {"GET", "HEAD"} and (
        request.headers.getlist("Origin") != [origin]
        or request.headers.getlist("Sec-Fetch-Site") not in ([], ["same-origin"])
    ):
        raise _error(403, "Foreign workspace origin")


def _bridge_headers(request: Request) -> tuple[dict[str, str], bool]:
    if not research_enabled(FEATURE):
        raise _error(404, "Portal retained research disabled")
    if (
        OWNER_TOKEN_HEADER in request.headers
        or BROWSER_SUBJECT_HEADER in request.headers
    ):
        raise _error(403, "Untrusted portal identity headers")
    owner_token = read_secret(OWNER_TOKEN_FILE, minimum_length=32)
    if owner_token is None:
        raise _error(503, "Portal research identity unavailable")
    headers = {OWNER_TOKEN_HEADER: owner_token}
    if os.getenv(_AGENT_KEY_FILE):
        api_key = read_secret(_AGENT_KEY_FILE)
        if not api_key or api_key == owner_token:
            raise _error(503, "Portal research identity unavailable")
        headers["Authorization"] = f"Bearer {api_key}"
    else:
        api_key = None
    if _proxy_configured():
        proxy_token = read_secret(_PROXY_TOKEN_FILE, minimum_length=32)
        if not proxy_token or proxy_token in {owner_token, api_key}:
            raise _error(503, "Portal research identity unavailable")
        subjects = request.headers.getlist(SUBJECT_HEADER)
        proofs = request.headers.getlist(PROXY_TOKEN_HEADER)
        if (
            len(subjects) != 1
            or not SUBJECT.fullmatch(subjects[0])
            or len(proofs) != 1
            or not proofs[0].isascii()
            or not hmac.compare_digest(proofs[0], proxy_token)
        ):
            raise _error(403, "Signed-in portal identity required")
        if request.method not in {"GET", "HEAD"}:
            _check_origin(request, _origin(request, proxy=True))
        headers[SUBJECT_HEADER] = subjects[0]
        return headers, True
    if SUBJECT_HEADER in request.headers or PROXY_TOKEN_HEADER in request.headers:
        raise _error(403, "Untrusted portal identity headers")
    if not bundled_research():
        raise _error(503, "Portal research identity unavailable")
    return headers, False


def _browser_cookie(request: Request) -> tuple[str, bool]:
    origin = _origin(request, proxy=False)
    _check_origin(request, origin)
    secure = origin.startswith("https://")
    return _SECURE_COOKIE if secure else _COOKIE, secure


def _session_key(cookies: list[tuple[str, str]], name: str) -> str | None:
    if not cookies:
        return None
    if len(cookies) != 1 or cookies[0][0] != name:
        raise _error(401, "Private browser session expired or was revoked")
    token = cookies[0][1]
    if not _BROWSER_TOKEN.fullmatch(token):
        raise _error(401, "Private browser session expired or was revoked")
    return _SESSION_PREFIX + hashlib.sha256(token.encode("ascii")).hexdigest()


@asynccontextmanager
async def _session_store():
    try:
        async with Redis.from_url(
            os.getenv("PORTAL_RESEARCH_SESSION_VALKEY_URL", "redis://valkey:6379/0"),
            socket_connect_timeout=2,
            socket_timeout=2,
            retry=Retry(NoBackoff(), 0),
        ) as session_store:
            yield session_store
    except (RedisError, OSError, ValueError) as exc:
        raise _error(503, "Private browser session storage unavailable") from exc


async def _session_remaining(key: str) -> int:
    async with _session_store() as store:
        seconds = await store.ttl(key)
    if seconds == -1:
        raise _error(503, "Private browser session storage unavailable")
    if seconds == -2:
        raise _error(401, "Private browser session expired or was revoked")
    return max(seconds, 1)


async def require_retained_owner(request: Request) -> dict[str, str]:
    """Build outbound owner headers after checking ingress identity."""

    headers, proxy = _bridge_headers(request)
    if not proxy:
        name, _ = _browser_cookie(request)
        key = _session_key(_cookie_values(request), name)
        if key is None:
            raise _error(401, "Private browser session required")
        await _session_remaining(key)
        headers[BROWSER_SUBJECT_HEADER] = key.removeprefix(_SESSION_PREFIX)
    return headers


def _status(mode: str, seconds: int | None) -> JSONResponse:
    return JSONResponse(
        {"mode": mode, "expires_in_seconds": seconds}, headers=PRIVATE_CACHE
    )


def _delete_cookie(response: Response, name: str, secure: bool) -> None:
    response.delete_cookie(name, httponly=True, samesite="strict", secure=secure)


async def research_session(request: Request) -> Response:
    """Create, inspect or revoke the browser credential without forwarding it."""

    _, proxy = _bridge_headers(request)
    if proxy:
        if request.method == "DELETE":
            raise _error(409, "Sign out through the authenticating proxy")
        return _status("proxy", None)

    name, secure = _browser_cookie(request)
    cookies = _cookie_values(request)
    try:
        key = _session_key(cookies, name)
        if request.method == "DELETE":
            if key is not None:
                async with _session_store() as store:
                    await store.delete(key)
            response = Response(status_code=204, headers=PRIVATE_CACHE)
            _delete_cookie(response, name, secure)
            return response
        if key is not None:
            return _status("browser", await _session_remaining(key))
    except HTTPException as exc:
        if request.method == "GET" or exc.status_code != 401:
            raise
        # An expired credential must never silently establish a different owner.
        rejected = JSONResponse(
            {"detail": exc.detail}, status_code=401, headers=PRIVATE_CACHE
        )
        _delete_cookie(rejected, _COOKIE, secure)
        if secure:
            _delete_cookie(rejected, _SECURE_COOKIE, True)
        return rejected

    if request.method == "GET":
        raise _error(401, "Private browser session required")
    token = secrets.token_urlsafe(32)
    key = _SESSION_PREFIX + hashlib.sha256(token.encode("ascii")).hexdigest()
    async with _session_store() as store:
        try:
            created = await store.set(key, "1", ex=_TTL_SECONDS, nx=True)
        except OutOfMemoryError as exc:
            raise _error(503, "Private browser session storage is at capacity") from exc
    if not created:
        raise _error(503, "Private browser session could not be created")
    response = _status("browser", _TTL_SECONDS)
    response.set_cookie(
        name,
        token,
        max_age=_TTL_SECONDS,
        httponly=True,
        secure=secure,
        samesite="strict",
    )
    return response
