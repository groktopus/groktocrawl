"""Authorize the portal's delegated owner only on retained research routes."""

import hashlib
import hmac
import re
from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from common.portal_owner import (
    BROWSER_SCOPE_PREFIX,
    BROWSER_SUBJECT,
    BROWSER_SUBJECT_HEADER,
    FEATURE,
    OWNER_TOKEN_FILE,
    OWNER_TOKEN_HEADER,
    PRIVATE_CACHE,
    PROXY_TOKEN_HEADER,
    SCOPE_PREFIX,
    SUBJECT,
    SUBJECT_HEADER,
    VERIFIED_OWNER_STATE,
    read_secret,
)
from common.research_config import bundled_research, research_enabled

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
    scope = getattr(getattr(request, "state", None), VERIFIED_OWNER_STATE, None)
    return scope if isinstance(scope, str) else None


def _delegated_scope(request: Request) -> str | None:
    subjects = request.headers.getlist(SUBJECT_HEADER)
    browser_subjects = request.headers.getlist(BROWSER_SUBJECT_HEADER)
    tokens = request.headers.getlist(OWNER_TOKEN_HEADER)
    authorizations = request.headers.getlist("Authorization")
    if (
        len(tokens) != 1
        or not tokens[0].isascii()
        or PROXY_TOKEN_HEADER in request.headers
        or len(authorizations) > 1
        or "X-API-Key" in request.headers
    ):
        return None

    bundled = bundled_research()
    # The bridge selects an owner within the general API's authentication policy.
    if not bundled and not auth.AUTH_ENABLED:
        return None
    if auth.AUTH_ENABLED and auth.request_credential(request) is None:
        return None
    token = read_secret(OWNER_TOKEN_FILE, minimum_length=32)
    if (
        token is None
        or token == auth.API_KEY
        or not hmac.compare_digest(tokens[0], token)
    ):
        return None
    if not browser_subjects and len(subjects) == 1 and SUBJECT.fullmatch(subjects[0]):
        return SCOPE_PREFIX + hashlib.sha256(subjects[0].encode("ascii")).hexdigest()
    if (
        bundled
        and not subjects
        and len(browser_subjects) == 1
        and BROWSER_SUBJECT.fullmatch(browser_subjects[0])
    ):
        return BROWSER_SCOPE_PREFIX + browser_subjects[0]
    return None


async def retained_owner_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if not any(
        header in request.headers
        for header in (
            SUBJECT_HEADER,
            BROWSER_SUBJECT_HEADER,
            OWNER_TOKEN_HEADER,
            PROXY_TOKEN_HEADER,
        )
    ):
        return await call_next(request)

    path = request.url.path
    allowed = _RETAINED_PATHS.get(request.method)
    if (
        not research_enabled(FEATURE)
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
    setattr(request.state, VERIFIED_OWNER_STATE, scope)
    response = await call_next(request)
    response.headers.update(PRIVATE_CACHE)
    return response
