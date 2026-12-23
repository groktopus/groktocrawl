"""Read and verify separately scoped credentials for private HTTP services."""

from __future__ import annotations

import os
import re
import secrets
import stat
from pathlib import Path
from typing import Literal

Service = Literal["scraper", "semantic"]
SERVICE_AUTH_HEADER = "X-GroktoCrawl-Service-Token"
_TOKEN_PATTERN = re.compile(r"[a-f0-9]{64}")


def service_token_path(service: Service) -> Path:
    default = f"/run/service-auth/{service}/token"
    return Path(os.getenv(f"{service.upper()}_SERVICE_TOKEN_FILE", default))


def service_token(service: Service) -> str | None:
    try:
        path = service_token_path(service)
        if not path.is_absolute():
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            token = handle.read(66).decode("ascii").removesuffix("\n")
    except (OSError, ValueError, UnicodeError):
        return None
    return token if _TOKEN_PATTERN.fullmatch(token) else None


def service_auth_headers(service: Service) -> dict[str, str]:
    token = service_token(service)
    return {SERVICE_AUTH_HEADER: token} if token else {}


def service_authorized(service: Service, presented: str | None) -> bool:
    if presented is None or not _TOKEN_PATTERN.fullmatch(presented):
        return False
    expected = service_token(service)
    return expected is not None and secrets.compare_digest(presented, expected)
