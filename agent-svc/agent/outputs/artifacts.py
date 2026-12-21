"""Private ZIP storage. Only a scoped publication record authorizes a read."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal
from uuid import UUID

MAX_ZIP_BYTES = 34 * 1024 * 1024


@dataclass(frozen=True)
class ArtifactReference:
    id: UUID
    digest: str
    size: int
    media_type: Literal["application/zip"] = "application/zip"
    version: Literal[1] = 1

    def __post_init__(self) -> None:
        if (
            self.version != 1
            or self.media_type != "application/zip"
            or not isinstance(self.id, UUID)
            or not 0 < self.size <= MAX_ZIP_BYTES
            or len(self.digest) != 64
            or any(c not in "0123456789abcdef" for c in self.digest)
        ):
            raise ValueError("invalid artifact reference")


class PrivateDownload:
    """A dedicated, operator-owned directory. Call blocking operations off-loop."""

    accepts = frozenset({"application/zip"})

    def __init__(self, name: str, directory: Path, quota_bytes: int) -> None:
        if (
            not directory.is_absolute()
            or directory == Path("/")
            or ".." in directory.parts
        ):
            raise ValueError(
                "private downloads require an absolute dedicated directory"
            )
        self.name = name
        self.directory = directory
        self.quota_bytes = quota_bytes
        self.revision = hashlib.sha256(
            f"download/1:{name}:{directory}".encode()
        ).hexdigest()

    def _root(self) -> Path:
        root = self.directory
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise PermissionError(
                "artifact directory must be private and owned by the service"
            )
        return root

    def verify_directory(self) -> None:
        """Verify that the dedicated directory is private and accepts writes."""
        with tempfile.TemporaryFile(dir=self._root()):
            pass

    def store(self, identity: UUID, data: bytes) -> ArtifactReference:
        """Publish complete bytes via a non-overwriting hard link under quota."""
        import fcntl

        reference = ArtifactReference(
            identity, hashlib.sha256(data).hexdigest(), len(data)
        )
        root = self._root()
        path = root / f"gc-{identity.hex}.zip"
        with (root / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if path.exists():
                with self.open_verified(reference):
                    return reference
            if (
                sum(p.stat().st_size for p in root.iterdir()) + len(data)
                > self.quota_bytes
            ):
                raise OSError("artifact quota exhausted")
            with tempfile.NamedTemporaryFile(dir=root, prefix=".writing-") as tmp:
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.link(tmp.name, path)
            fd = os.open(root, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return reference

    def open_verified(self, reference: ArtifactReference) -> BinaryIO:
        path = self._root() / f"gc-{reference.id.hex}.zip"
        stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb")
        try:
            if (
                os.fstat(stream.fileno()).st_size != reference.size
                or hashlib.file_digest(stream, "sha256").hexdigest() != reference.digest
            ):
                raise OSError("artifact integrity check failed")
            stream.seek(0)
            return stream
        except BaseException:
            stream.close()
            raise

    def remove(self, identity: UUID) -> None:
        (self._root() / f"gc-{identity.hex}.zip").unlink(missing_ok=True)

    def stored_ids(self) -> list[UUID]:
        import re
        import time

        ids = []
        for path in self._root().iterdir():
            match = re.fullmatch(r"gc-([0-9a-f]{32})[.]zip", path.name)
            if match:
                ids.append(UUID(match[1]))
            elif (
                path.name.startswith(".writing-")
                and path.stat().st_mtime < time.time() - 3600
            ):
                path.unlink(missing_ok=True)
        return ids
