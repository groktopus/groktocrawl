"""Initialize private, persistent service credential volumes on Compose startup."""

from __future__ import annotations

import os
import secrets
from contextlib import suppress
from tempfile import NamedTemporaryFile

from .service_auth import Service, service_token, service_token_path

_SERVICE_GID = 20000


def initialize_service_token(service: Service) -> None:
    path = service_token_path(service)
    if not path.is_absolute() or path.name != "token":
        raise ValueError("Invalid service credential path")
    path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    os.chown(path.parent, 0, _SERVICE_GID)
    path.parent.chmod(0o750)

    # Publish the complete credential atomically. Concurrent initializers
    # retain whichever valid value the first successful writer published.
    if not path.exists():
        with NamedTemporaryFile(mode="w", dir=path.parent) as temporary:
            temporary.write(f"{secrets.token_hex(32)}\n")
            temporary.flush()
            os.fchown(temporary.fileno(), 0, _SERVICE_GID)
            os.fchmod(temporary.fileno(), 0o440)
            os.fsync(temporary.fileno())
            with suppress(FileExistsError):
                os.link(temporary.name, path)
    if service_token(service) is None:
        raise RuntimeError(f"The {service} service credential is missing or invalid")


if __name__ == "__main__":
    initialize_service_token("scraper")
    initialize_service_token("semantic")
