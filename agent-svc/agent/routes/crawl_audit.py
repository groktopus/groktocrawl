"""Read committed evidence in a worker thread and stream a complete report."""

import hashlib
import json
import tempfile
import weakref
from threading import BoundedSemaphore
from typing import Any, Literal

from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from ..crawl_audit import Evidence, analyze, historical, render_chunks

_SLOTS = BoundedSemaphore(4)


class _ReportStream(StreamingResponse):
    """Release the private spool on normal delivery and client disconnect."""

    def __init__(self, file: Any, digest: str, media_type: str):
        size = file.tell()
        file.seek(0)
        super().__init__(
            iter(lambda: file.read(65536), b""),
            media_type=media_type,
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Length": str(size),
                "X-Audit-Sha256": digest,
            },
        )

        # Backstop when cancellation occurs before ASGI starts the response.
        self._cleanup = weakref.finalize(self, _release, file, _SLOTS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._cleanup()


def _release(file: Any, slots: BoundedSemaphore) -> None:
    try:
        file.close()
    finally:
        slots.release()


def _snapshot(redis: Any, job_id: str) -> tuple[dict, Evidence, bool]:
    parent = f"job:{job_id}:meta"
    key = f"job:{job_id}:audit"
    raw = redis.get(parent)
    if not raw:
        raise HTTPException(404, "Crawl unavailable")
    meta = json.loads(raw)
    if meta.get("kind") != "crawl" or meta.get("id") != job_id:
        raise HTTPException(404, "Crawl unavailable")
    if meta.get("status") != "completed":
        raise HTTPException(409, "Crawl must be completed")
    # Completed observations are immutable. Never fetch ordinary page bodies
    # when a projection exists. Each list item is at most 256K characters.
    count = redis.llen(key)
    if count:
        parts = []
        for start in range(0, count, 4):
            parts.extend(redis.lrange(key, start, start + 3))
        if len(parts) != count:
            raise HTTPException(404, "Crawl expired")
        evidence = Evidence.model_validate_json("".join(parts))
    else:
        data = redis.get(f"job:{job_id}:data")
        if not data:
            raise HTTPException(404, "Crawl unavailable")
        evidence = historical(json.loads(data))
        if (meta.get("payload") or {}).get("audit"):
            evidence.omissions.append("observations_unavailable")
    return meta, evidence, not count


def get_crawl_audit(
    request: Request, job_id: str, format: Literal["markdown", "json"] = "markdown"
) -> Response:
    """Refuse excess concurrent work before reading data. Never sample a crawl."""
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(503, "Audit capacity busy", headers={"Retry-After": "1"})
    response = None
    try:
        redis = request.app.state.job_store.redis
        meta, evidence, legacy = _snapshot(redis, job_id)
        report = analyze(meta, evidence, legacy=legacy)
        del evidence
        digest = hashlib.sha256()
        file = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")  # noqa: SIM115 - response owns the file until disconnect
        try:
            for chunk in render_chunks(report, format):
                file.write(chunk)
                digest.update(chunk)
            if not redis.exists(f"job:{job_id}:meta"):
                raise HTTPException(404, "Crawl expired")
            response = _ReportStream(
                file,
                digest.hexdigest(),
                "application/json" if format == "json" else "text/markdown",
            )
            return response
        except BaseException:
            file.close()
            raise
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise HTTPException(409, "Unsupported or malformed crawl evidence") from exc
    except OSError as exc:
        raise HTTPException(507, "Report storage unavailable") from exc
    finally:
        if response is None:
            _SLOTS.release()
