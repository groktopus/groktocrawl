"""Authenticated creation, delivery retry and retrieval of retained evidence."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from common.research_config import research_enabled, research_exports_stopped
from common.url import (
    WebhookDestinationDNSRetryableError,
    WebhookDestinationValidationError,
    validate_outbound_webhook_url,
)

from .. import auth
from ..exceptions import OfflineSchemaUnavailableError
from ..experimental.export_jobs import (
    ExportConflictError,
    Exports,
    UnavailableError,
    export_completeness,
    is_whole_run,
    process_export,
    reference,
)
from ..job_execution import submit_job
from ..outputs.artifacts import PrivateDownload
from ..outputs.offline import WHOLE_RUN_FEATURE, WHOLE_RUN_WRITER
from ..portal_owner import portal_scope
from . import experimental_research as research

router = APIRouter()
PREFIX = "/experimental/research/v1/exports"


class Retry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    webhook: str | None = Field(default=None, max_length=2048)


class Export(Retry):
    run_id: UUID
    snapshots: list[str] | None = Field(default=None, min_length=1, max_length=64)
    formats: list[Literal["html", "markdown"]] = Field(
        default=["html", "markdown"], min_length=1, max_length=2
    )
    packaging: Literal["zip"] = "zip"
    scope: Literal["evidence", "whole_run"] = "evidence"


def whole_run_available(request: Request) -> bool:
    return research_enabled(WHOLE_RUN_FEATURE) and getattr(
        request.app.state, "portal_presentation_ready", False
    )


def context(request: Request) -> tuple[Exports, UUID, PrivateDownload]:
    research._require_runs()
    if portal_scope(request) is None and (
        not auth.AUTH_ENABLED
        or not auth.request_credential(request)
        or ("Authorization" in request.headers and "X-API-Key" in request.headers)
        or len(request.headers.getlist("Authorization")) > 1
        or len(request.headers.getlist("X-API-Key")) > 1
    ):
        raise HTTPException(403, "Private exports require authentication")
    if research_exports_stopped():
        raise HTTPException(503, "Private exports are paused by operator settings")
    target = getattr(
        getattr(request.app.state, "output_service", None), "artifact_destination", None
    )
    dsn = getattr(request.app.state, "research_postgres_dsn", None) or os.environ.get(
        "DURABLE_RESEARCH_POSTGRES_DSN"
    )
    if target and getattr(request.app.state, "offline_ready", None) is False:
        raise OfflineSchemaUnavailableError()
    if not research._artifact_authority_enabled() or not target or not dsn:
        raise HTTPException(404, "Offline exports unavailable")
    return Exports(dsn), research._scope_uuid(research._scope_id(request)), target


async def lookup(request: Request, export_id: UUID):
    db, scope, target = context(request)
    try:
        row = await db.status(scope, export_id, target.revision)
    except UnavailableError as exc:
        raise HTTPException(404, "Export unavailable") from exc
    except Exception as exc:
        raise HTTPException(503, "Export storage unavailable") from exc
    if is_whole_run(row.get("selection")) and not whole_run_available(request):
        raise HTTPException(404, "Export unavailable")
    return row, target


async def start(
    request: Request,
    run: UUID,
    selection: str,
    webhook: str | None,
    *,
    retry: bool = False,
):
    db, scope, target = context(request)
    whole_run = is_whole_run(selection)
    if whole_run:
        if not whole_run_available(request):
            raise HTTPException(404, "Whole-run archives unavailable")
        if webhook is not None:
            raise HTTPException(422, "Whole-run downloads do not support webhooks")
    if "X-GroktoCrawl-Output-Destinations" in request.headers:
        raise HTTPException(422, "Text destinations cannot receive ZIP exports")
    key = request.headers.get("Idempotency-Key", "").strip()
    if not 1 <= len(key) <= 200:
        raise HTTPException(400, "Idempotency-Key required")
    if webhook is not None:
        try:
            await asyncio.to_thread(validate_outbound_webhook_url, webhook)
        except WebhookDestinationDNSRetryableError as exc:
            raise HTTPException(503, "Webhook unavailable") from exc
        except WebhookDestinationValidationError as exc:
            raise HTTPException(422, "Invalid webhook") from exc
    try:
        identity, job, within_job_window = await db.admit(
            scope,
            run,
            selection,
            target.revision,
            key,
            webhook,
            **({"retry": True} if whole_run and retry else {}),
        )
    except ExportConflictError as exc:
        raise HTTPException(
            409, "Idempotency key already used for another export"
        ) from exc
    except UnavailableError as exc:
        raise HTTPException(404, "Retained source or run unavailable") from exc
    except Exception as exc:
        raise HTTPException(503, "Export storage unavailable") from exc
    payload = {
        "version": 2 if whole_run else 1,
        "media_type": "application/zip",
        "scope": str(scope),
        "export_id": str(identity),
        "revision": target.revision,
        "webhook": {"url": webhook} if webhook else None,
    }
    if portal_scope(request):
        payload["portal_owned"] = True
    store = request.app.state.job_store
    job_id = str(job)
    created = within_job_window and await asyncio.to_thread(
        store.create_job, "offline_export", payload, reserved_id=job_id
    )
    if created:
        submit_job(request, job_id, process_export(request.app, job_id, payload))
    return {
        "export_id": str(identity),
        "job_id": job_id,
        "status_url": f"{PREFIX}/{identity}",
    }


@router.post(f"{PREFIX}", status_code=202)
async def create_export(payload: Export, request: Request):
    snapshots = payload.snapshots or []
    if (
        (payload.scope == "whole_run" and bool(snapshots))
        or any(not 1 <= len(s) <= 200 for s in snapshots)
        or len(set(snapshots)) != len(snapshots)
        or len(set(payload.formats)) != len(payload.formats)
    ):
        raise HTTPException(422, "Invalid or duplicate selection")
    selection = json.dumps(
        {
            "snapshots": sorted(snapshots),
            "formats": sorted(payload.formats),
            "writer": WHOLE_RUN_WRITER if payload.scope == "whole_run" else "offline/1",
        },
        sort_keys=True,
    )
    return await start(request, payload.run_id, selection, payload.webhook)


@router.post(f"{PREFIX}/{{export_id}}/retry", status_code=202)
async def retry_export(export_id: UUID, payload: Retry, request: Request):
    row, _ = await lookup(request, export_id)
    return await start(
        request, row["run_id"], row["selection"], payload.webhook, retry=True
    )


@router.get(f"{PREFIX}/{{export_id}}")
async def export_status(export_id: UUID, request: Request, response: Response):
    row, _ = await lookup(request, export_id)
    whole_run = is_whole_run(row.get("selection"))
    if whole_run:
        response.headers["Cache-Control"] = "private, no-store"
    filename_prefix = "research" if whole_run else "evidence"
    return {
        **{
            k: row[k]
            for k in (
                "export_id",
                "generation",
                "delivery",
                "expires_at",
                "omissions",
                "failure",
                "size",
                "digest",
            )
        },
        **(
            {"scope": "whole_run", "completeness": export_completeness(row)}
            if whole_run
            else {}
        ),
        "filename": f"{filename_prefix}-{export_id}.zip",
        "media_type": "application/zip",
        "download_url": f"{PREFIX}/{export_id}/download"
        if row["delivery"] == "available"
        else None,
    }


@router.get(f"{PREFIX}/{{export_id}}/download")
async def download_export(export_id: UUID, request: Request):
    row, target = await lookup(request, export_id)
    if row["delivery"] != "available":
        raise HTTPException(409, "Export has not been published")
    try:
        stream = await asyncio.to_thread(target.open_verified, reference(row))
    except OSError as exc:
        raise HTTPException(503, "Stored archive unavailable") from exc
    try:
        current, _ = await lookup(request, export_id)
        if current["delivery"] != "available" or reference(current) != reference(row):
            raise HTTPException(409, "Export no longer available")
    except BaseException:
        stream.close()
        raise

    def chunks():
        with stream:
            while chunk := stream.read(65536):
                yield chunk

    whole_run = is_whole_run(row.get("selection"))
    filename_prefix = "research" if whole_run else "evidence"
    completeness = export_completeness(row)
    return StreamingResponse(
        chunks(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename_prefix}-{export_id}.zip"',
            **(
                {"X-GroktoCrawl-Archive-Completeness": completeness}
                if completeness
                else {}
            ),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Length": str(row["size"]),
            "X-Content-SHA256": row["digest"],
        },
        background=BackgroundTask(stream.close),
    )
