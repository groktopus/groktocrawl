"""Wire contract for trusted portal research identity."""

import os
import re
from pathlib import Path

FEATURE = "portal_retained_research_owners"
ASK_STREAM_FEATURE = "portal_retained_research_ask_stream"
SCOPE_PREFIX = "portal-owner:v1:"
BROWSER_SCOPE_PREFIX = "portal-browser-owner:v1:"
SUBJECT_HEADER = "X-GroktoCrawl-Portal-Subject"
BROWSER_SUBJECT_HEADER = "X-GroktoCrawl-Portal-Browser-Subject"
PROXY_TOKEN_HEADER = "X-GroktoCrawl-Portal-Proxy-Token"
OWNER_TOKEN_HEADER = "X-GroktoCrawl-Portal-Token"
OWNER_TOKEN_FILE = "PORTAL_RESEARCH_OWNER_TOKEN_FILE"
VERIFIED_OWNER_STATE = "retained_research_owner"
PRIVATE_CACHE = {"Cache-Control": "private, no-store"}
REPLAY_MAX_WAIT_MS = 1000

SUBJECT = re.compile(r"[A-Za-z0-9._~:-]{1,200}")
BROWSER_SUBJECT = re.compile(r"[0-9a-f]{64}")


def read_secret(variable: str, *, minimum_length: int = 1) -> str | None:
    path = os.getenv(variable)
    if not path:
        return None
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    if len(value) < minimum_length or any(
        not 33 <= ord(char) <= 126 or char == "," for char in value
    ):
        return None
    return value
