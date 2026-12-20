"""Authorize the portal's delegated owner only on retained research routes."""

import hashlib
import hmac
import re
from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from common.features import is_enabled
from common.portal_owner import (
    FEATURE,
    OWNER_TOKEN_FILE,
    OWNER_TOKEN_HEADER,
    PRIVATE_CACHE,
    PROXY_TOKEN_HEADER,
    SCOPE_PREFIX,
    SUBJECT,
    SUBJECT_HEADER,
    read_secret,
)

from . import auth

_PREFIX = "/experimental/research/v1/"
_ID = r"[A-Za-z0-9-]+"
_RETAINED_PATHS = {
    "GET": re.compile(
        rf"(?:capabilities|workspace(?:/{_ID})?|runs/{_ID}(?:/events|/ask-stream)?"
        rf"|artifact-sets/{_ID}|artifacts/{_ID}|research/{_ID}/evidence/{_ID}"
        rf"|exports/{_ID}(?:/download)?)"
    ),
    "POST": re.compile(
        rf"(?:runs|runs/{_ID}/cancel|workspace/{_ID}/actions|exports|exports/{_ID}/retry)"
    ),
    "DELETE": re.compile(rf"research/{_ID}"),
}


def portal_scope(request: Request) -> str | None:
    return getattr(getattr(request, "state", None), "retained_research_owner", None)


def _delegated_scope(request: Request) -> str | None:
    subjects = request.headers.getlist(SUBJECT_HEADER)
    tokens = request.headers.getlist(OWNER_TOKEN_HEADER)
    if (
        len(subjects) != 1
        or not SUBJECT.fullmatch(subjects[0])
        or len(tokens) != 1
        or not tokens[0].isascii()
        or PROXY_TOKEN_HEADER in request.headers
        or len(request.headers.getlist("Authorization")) != 1
        or "X-API-Key" in request.headers
        or not auth.AUTH_ENABLED
        or auth.request_credential(request) is None
    ):
        return None

    token = read_secret(OWNER_TOKEN_FILE, minimum_length=32)
    if (
        token is None
        or token == auth.API_KEY
        or not hmac.compare_digest(tokens[0], token)
    ):
        return None
    return SCOPE_PREFIX + hashlib.sha256(subjects[0].encode("ascii")).hexdigest()


async def retained_owner_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if not any(
        header in request.headers
        for header in (SUBJECT_HEADER, OWNER_TOKEN_HEADER, PROXY_TOKEN_HEADER)
    ):
        return await call_next(request)

    path = request.url.path
    allowed = _RETAINED_PATHS.get(request.method)
    if (
        not is_enabled(FEATURE)
        or not path.startswith(_PREFIX)
        or allowed is None
        or not allowed.fullmatch(path.removeprefix(_PREFIX))
    ):
        return JSONResponse(
            {"detail": "Portal owner scope unavailable"}, 404, headers=PRIVATE_CACHE
        )
    scope = _delegated_scope(request)
    if scope is None:
        return JSONResponse(
            {"detail": "Portal owner authentication required"},
            403,
            headers=PRIVATE_CACHE,
        )
    request.state.retained_research_owner = scope
    response = await call_next(request)
    response.headers.update(PRIVATE_CACHE)
    return response
