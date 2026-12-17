"""Bounded, read-only crawl report retrieval."""

import json
from threading import BoundedSemaphore
from typing import Literal

from fastapi import HTTPException, Request, Response

from ..crawl_audit import (
    MAX_PROJECTION,
    AuditLimitError,
    Evidence,
    analyze,
    historical,
    render,
)

_SLOTS = BoundedSemaphore(4)
_META_LIMIT = 256 * 1024
_DATA_LIMIT = 8 * 1024 * 1024

# Read one consistent snapshot without decoding or transferring unbounded data.
# Return original bytes so Lua cjson cannot turn empty arrays into objects.
_READ = """
if redis.call('STRLEN',KEYS[1]) > tonumber(ARGV[2]) then return {413} end
local raw = redis.call('GET',KEYS[1])
if not raw then return {404} end
local ok,meta = pcall(cjson.decode,raw)
if not ok or type(meta) ~= 'table' or meta.kind ~= 'crawl' or meta.id ~= ARGV[1] then return {404} end
if meta.status ~= 'completed' then return {409} end
local source = 2
if redis.call('EXISTS',KEYS[2]) == 0 then source = 3 end
if redis.call('STRLEN',KEYS[source]) > tonumber(ARGV[source+1]) then return {413} end
local body = redis.call('GET',KEYS[source])
if not body then return {404} end
return {200,raw,body,source}
"""


def get_crawl_audit(
    request: Request, job_id: str, format: Literal["markdown", "json"] = "markdown"
) -> Response:
    """Render retained evidence without running another crawl or extending its lifetime."""
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(503, "Audit capacity busy", headers={"Retry-After": "1"})
    try:
        result = request.app.state.job_store.redis.eval(
            _READ,
            3,
            f"job:{job_id}:meta",
            f"job:{job_id}:audit",
            f"job:{job_id}:data",
            job_id,
            _META_LIMIT,
            MAX_PROJECTION,
            _DATA_LIMIT,
        )
        if result[0] != 200:
            raise HTTPException(
                result[0],
                {
                    404: "Crawl unavailable",
                    409: "Crawl must be completed",
                    413: "Crawl exceeds audit read limits",
                }[result[0]],
            )
        _, raw, body, source = result
        meta = json.loads(raw)
        legacy = source == 3
        evidence = (
            historical(json.loads(body))
            if legacy
            else Evidence.model_validate_json(body)
        )
        if legacy and (meta.get("payload") or {}).get("audit"):
            evidence.omissions.append("observations_unavailable")
        content = render(analyze(meta, evidence, legacy=legacy), format)
        return Response(
            content,
            media_type="application/json" if format == "json" else "text/markdown",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except AuditLimitError as exc:
        raise HTTPException(413, str(exc)) from exc
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise HTTPException(409, "Unsupported or malformed crawl evidence") from exc
    finally:
        _SLOTS.release()
