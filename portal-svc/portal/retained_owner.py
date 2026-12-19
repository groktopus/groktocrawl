"""Establish a portal principal using headers from the authenticating proxy."""

import hmac
import os

from fastapi import HTTPException, Request

from common.features import is_enabled
from common.portal_owner import (
    FEATURE,
    OWNER_TOKEN_FILE,
    OWNER_TOKEN_HEADER,
    PRIVATE_CACHE,
    PROXY_TOKEN_HEADER,
    SUBJECT,
    SUBJECT_HEADER,
    read_secret,
)


def require_retained_owner(request: Request) -> dict[str, str]:
    """Build server-only headers for a retained research request."""

    if not is_enabled(FEATURE):
        raise HTTPException(
            404, "Portal retained research disabled", headers=PRIVATE_CACHE
        )
    proxy_token = read_secret("PORTAL_RESEARCH_PROXY_TOKEN_FILE", minimum_length=32)
    owner_token = read_secret(OWNER_TOKEN_FILE, minimum_length=32)
    api_key = read_secret("PORTAL_AGENT_API_KEY_FILE")
    if (
        not proxy_token
        or not owner_token
        or not api_key
        or len({proxy_token, owner_token, api_key}) != 3
    ):
        raise HTTPException(
            503, "Portal research identity unavailable", headers=PRIVATE_CACHE
        )

    subjects = request.headers.getlist(SUBJECT_HEADER)
    proofs = request.headers.getlist(PROXY_TOKEN_HEADER)
    if (
        len(subjects) != 1
        or not SUBJECT.fullmatch(subjects[0])
        or len(proofs) != 1
        or not proofs[0].isascii()
        or not hmac.compare_digest(proofs[0], proxy_token)
        or OWNER_TOKEN_HEADER in request.headers
    ):
        raise HTTPException(
            403, "Signed-in portal identity required", headers=PRIVATE_CACHE
        )

    if request.method not in {"GET", "HEAD"}:
        expected_origin = os.getenv("PORTAL_PUBLIC_ORIGIN", "").rstrip("/")
        if not expected_origin:
            raise HTTPException(
                503, "Portal research origin unavailable", headers=PRIVATE_CACHE
            )
        if request.headers.getlist("Origin") != [expected_origin] or (
            request.headers.getlist("Sec-Fetch-Site") not in ([], ["same-origin"])
        ):
            raise HTTPException(403, "Foreign workspace origin", headers=PRIVATE_CACHE)

    return {
        "Authorization": f"Bearer {api_key}",
        SUBJECT_HEADER: subjects[0],
        OWNER_TOKEN_HEADER: owner_token,
    }
