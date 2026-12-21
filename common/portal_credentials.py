"""Provision the bundled portal's private delegation key on the agent volume."""

import contextlib
import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile

OWNER = Path("/run/portal-credentials/owner")


def provision_owner(path: Path) -> None:
    """Publish a complete key once, including concurrent replica startup."""
    if not path.exists():
        with NamedTemporaryFile(dir=path.parent) as candidate:
            candidate.write(secrets.token_hex(32).encode("ascii"))
            candidate.flush()
            os.fsync(candidate.fileno())
            with contextlib.suppress(FileExistsError):
                os.link(candidate.name, path)
    if path.is_symlink() or path.stat().st_mode & 0o077 or path.stat().st_size != 64:
        raise RuntimeError("Restore the private portal delegation key before startup")


if __name__ == "__main__":
    if os.environ.get("PORTAL_RESEARCH_OWNER_TOKEN_FILE") == str(OWNER):
        provision_owner(OWNER)
