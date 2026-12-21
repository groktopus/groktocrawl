"""Durable bounded live research and explicitly selected development fixtures."""

import asyncio
import base64
import hashlib
import importlib.util
import json
import os
import socket
from collections.abc import Callable, Coroutine
from contextlib import asynccontextmanager, nullcontext, suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from time import perf_counter
from typing import Any, Literal, cast
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.routing import APIRoute
from psycopg import DatabaseError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_serializer
from redis.exceptions import RedisError

from common.portal_owner import (
    ASK_STREAM_FEATURE,
    BROWSER_SCOPE_PREFIX,
    PRIVATE_CACHE,
    REPLAY_MAX_WAIT_MS,
)
from common.portal_owner import FEATURE as PORTAL_OWNER_FEATURE
from common.portal_owner import SCOPE_PREFIX as PORTAL_SCOPE_PREFIX
from common.research_config import (
    bundled_research,
    legacy_admission_restrictions,
    legacy_portal_admission_stopped,
    research_admission_stopped,
    research_enabled,
    research_exports_stopped,
)
from common.url import (
    WebhookDestinationDNSRetryableError,
    WebhookDestinationValidationError,
    validate_outbound_webhook_url,
)

from .. import auth
from ..exceptions import (
    CitationValidationError,
    ProviderOutputError,
    RetryableRateLimitError,
)
from ..experimental.artifact_authority import (
    ArtifactAuthority,
    RetainedArtifactSet,
)
from ..experimental.client_protocol import ProtocolEvent, ProtocolState, replay_after
from ..experimental.consolidated_example import example_journey
from ..experimental.consolidated_journey import JourneyResult
from ..experimental.durable_research import (
    DurableConflictError,
    DurableResearchError,
    DurableResearchLedger,
    DurableRun,
    LeaseLostError,
    OutcomeUnknownError,
)
from ..experimental.knowledge_checks import HistoricalValidityError
from ..experimental.live_policy import (
    CURRENT_LIVE_POLICY,
    QUICK_ASK_POLICY,
    SCOPED_LIVE_POLICY,
    execution_timeout_seconds,
)
from ..experimental.live_runner import run_live
from ..experimental.model_failure import ModelOutputLimitError
from ..experimental.portal_ask_runner import (
    ask_transport_settings,
    endpoint_identity,
    execute_ask,
    verify_portal_endpoints,
)
from ..experimental.portal_ask_storage import AskAuthority
from ..experimental.portal_ask_stream import AskStream, encode_ask_event
from ..experimental.portal_presentation import (
    ASK_ARTIFACT_SCHEMA,
    PortalPresentationDraft,
)
from ..experimental.portal_presentation import FEATURE as PORTAL_PRESENTATION_FEATURE
from ..experimental.portal_publication import (
    AskPublication,
    ask_publication,
    decode_ask_handoff,
    deep_presentation,
    encode_ask_handoff,
)
from ..experimental.portal_timing import portal_stage, record_portal_timing
from ..experimental.publication_gate import UnverifiedResearchError
from ..experimental.query_construction import CapturedSource
from ..experimental.quick_ask import QuickAskBudgetError, QuickAskRecorder
from ..experimental.source_scope import (
    SourceScope,
    SourceScopeUnavailableError,
)
from ..experimental.source_store import StorageConflictError
from ..experimental.storage_admission import StorageBusyError
from ..llm import _token_budget_params
from ..outputs.service import capture_synthesis, routing_snapshot
from ..portal_owner import portal_scope
from ..session_scope import request_scope


async def _require_bundled_owner(request: Request) -> None:
    if not bundled_research() or portal_scope(request) is not None:
        return
    if (
        not auth.AUTH_ENABLED
        or auth.request_credential(request) is None
        or ("Authorization" in request.headers and "X-API-Key" in request.headers)
        or len(request.headers.getlist("Authorization")) > 1
        or len(request.headers.getlist("X-API-Key")) > 1
    ):
        raise HTTPException(403, "Retained research requires an authenticated owner")


class _ResearchRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except (RedisError, DatabaseError, StorageBusyError) as exc:
                if not bundled_research():
                    raise
                raise HTTPException(
                    503, "Research storage is temporarily unavailable"
                ) from exc

        return handle


router = APIRouter(
    route_class=_ResearchRoute, dependencies=[Depends(_require_bundled_owner)]
)

_ROUTE_PREFIX = "/experimental/research/v1"
_MAX_DURABLE_TERMINAL_PAYLOAD_BYTES = 1_048_576
_PORTAL_LEDGER_NAMESPACE = "groktocrawl:portal-research:v1"
PortalProfile = Literal["ask", "deep"]
_PORTAL_PROFILE_MODES: dict[PortalProfile, list[str]] = {
    "ask": ["open"],
    "deep": ["open", "seeds_only", "allowlist"],
}


class CreateResearchRunRequest(BaseModel):
    """Bounded objective-driven research admission request."""

    model_config = ConfigDict(extra="forbid")

    protocol_version: Literal["research/1"] = "research/1"
    objective: str = Field(min_length=1, max_length=10_000)
    profile: PortalProfile | None = None
    source_scope: SourceScope | None = None
    preserve_html: bool = Field(default=False, strict=True)
    as_of: datetime | None = None
    webhook: str | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        if not self.preserve_html:
            data.pop("preserve_html", None)
        # Omitted and explicit deep preserve the native fingerprint bytes.
        if self.profile != "ask":
            data.pop("profile", None)
        return data


class AttachResearchSessionRequest(BaseModel):
    """Optimistic attachment of a completed research root to a session."""

    run_id: str = Field(min_length=1, max_length=200)
    expected_revision: int = Field(strict=True, ge=0)


@dataclass
class _RunRecord:
    run_id: str
    research_id: str
    scope_id: str
    objective: str
    request_digest: str
    events: list[ProtocolEvent] = field(default_factory=list)
    state: Literal[
        "accepted", "running", "cancel_requested", "completed", "failed", "cancelled"
    ] = "accepted"
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    journey: Any = None
    task: asyncio.Task[None] | None = None
    deleted: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    durable_ledger: DurableResearchLedger | None = None
    durable_owner_id: str | None = None
    durable_generation: int | None = None
    durable_manifest: bytes | None = None
    durable_artifacts: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    durable_knowledge: bytes | None = None
    durable_evidence: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    artifact_authority: ArtifactAuthority | None = None
    authority_set_digest: str | None = None
    notification: dict[str, Any] | None = None
    webhook_requested: bool = False
    preserve_html: bool = False
    execution_mode: str = "fixture"
    output_routing: dict[str, Any] | None = None
    captures: dict[str, str] = field(default_factory=dict)
    portal_source_titles: dict[str, str] = field(default_factory=dict)
    ask_stream: AskStream | None = None
    ask_unsaved_draft: PortalPresentationDraft | None = None
    profile: str | None = None
    admitted_at: datetime | None = None
    app: Any = None


_RUNS: dict[str, _RunRecord] = {}
_IDEMPOTENCY: dict[tuple[str, str], tuple[str, str]] = {}
_SESSION_ATTACHMENTS: dict[tuple[str, str], tuple[int, str]] = {}
_DURABLE_LEDGERS: dict[str, DurableResearchLedger] = {}
_ARTIFACT_AUTHORITIES: dict[str, ArtifactAuthority] = {}


def _scope_id(request: Request) -> str:
    """Resolve delegated ownership before the existing caller-key namespace."""
    owner = portal_scope(request)
    if owner:
        return owner
    credential = request.headers.get("Authorization") or request.headers.get(
        "X-API-Key"
    )
    if not credential:
        return "anonymous"
    return "key:" + hashlib.sha256(credential.encode()).hexdigest()[:32]


def _require_feature(feature: str = "experimental_research") -> None:
    if not research_enabled(feature):
        raise HTTPException(status_code=404, detail="Experimental research disabled")


def _require_runs() -> None:
    _require_feature()
    if not research_enabled("experimental_research_runs"):
        raise HTTPException(
            status_code=404, detail="Experimental research runs disabled"
        )


def _durable_enabled() -> bool:
    return research_enabled("experimental_research_durable")


def _artifact_authority_enabled() -> bool:
    return _durable_enabled() and research_enabled(
        "experimental_research_postgres_artifacts"
    )


def _scope_uuid(scope_id: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"groktocrawl-x:research-scope:{scope_id}")


def _artifact_authority(request: Request) -> ArtifactAuthority:
    dsn = getattr(request.app.state, "research_postgres_dsn", None) or os.environ.get(
        "DURABLE_RESEARCH_POSTGRES_DSN"
    )
    if not dsn:
        raise HTTPException(
            status_code=503,
            detail="PostgreSQL experimental artifact authority unavailable",
        )
    authority = _ARTIFACT_AUTHORITIES.get(dsn)
    if authority is None:
        authority = ArtifactAuthority(dsn)
        _ARTIFACT_AUTHORITIES[dsn] = authority
    return authority


def _durable_ledger(request: Request, *, portal: bool = False) -> DurableResearchLedger:
    url = getattr(request.app.state, "valkey_url", None) or os.environ.get(
        "DURABLE_RESEARCH_REDIS_URL"
    )
    if not url:
        raise HTTPException(
            status_code=503, detail="Durable experimental research storage unavailable"
        )
    key = f"portal:{url}" if portal else url
    ledger = _DURABLE_LEDGERS.get(key)
    if ledger is None:
        ledger = (
            DurableResearchLedger(url, namespace=_PORTAL_LEDGER_NAMESPACE)
            if portal
            else DurableResearchLedger(url)
        )
        _DURABLE_LEDGERS[key] = ledger
    return ledger


def _visible_ledgers(request: Request) -> tuple[DurableResearchLedger, ...]:
    legacy = _durable_ledger(request)
    if portal_scope(request) is not None:
        return _durable_ledger(request, portal=True), legacy
    return (legacy,)


def _portal_execution_ready(app: Any) -> bool:
    return bool(
        research_enabled("experimental_research")
        and research_enabled("experimental_research_runs")
        and research_enabled(PORTAL_OWNER_FEATURE)
        and research_enabled(PORTAL_PRESENTATION_FEATURE)
        and getattr(app.state, "research_core_ready", None) is not False
        and getattr(app.state, "portal_presentation_ready", False)
        and _durable_enabled()
        and _artifact_authority_enabled()
        and not research_enabled("experimental_research_fixture_runs")
    )


async def _bundled_admission_problem(app: Any) -> tuple[str, str] | None:
    if not bundled_research():
        return None
    if not getattr(app.state, "research_core_ready", False):
        return "storage_unavailable", getattr(
            app.state, "research_core_detail", "Verify PostgreSQL research schema 16."
        )
    try:
        endpoints = [
            urlsplit(getattr(app.state, name, ""))
            for name in ("llm_base_url", "searxng_url", "scraper_url")
        ]
        configured = all(
            endpoint.scheme in {"http", "https"}
            and endpoint.hostname
            and endpoint.username is None
            and endpoint.password is None
            and not endpoint.fragment
            for endpoint in endpoints
        )
    except ValueError:
        configured = False
    if not configured or not (getattr(app.state, "llm_model", "") or "").strip():
        return (
            "providers_unconfigured",
            "Configure the research search, capture and model services.",
        )
    if endpoints[0].hostname == "llm-svc":
        # The default fixture hostname only resolves when the development service
        # is running. Check service discovery without generating a model response.
        try:
            async with asyncio.timeout(1):
                await asyncio.get_running_loop().getaddrinfo("llm-svc", 8011)
        except (socket.gaierror, TimeoutError):
            return (
                "providers_unconfigured",
                "Configure LLM_BASE_URL and LLM_MODEL for your model provider.",
            )
    return None


def _portal_profile_problem(
    app: Any, profile: PortalProfile, problem: tuple[str, str] | None = None
) -> tuple[str, str] | None:
    if legacy_portal_admission_stopped():
        return (
            "admission_stopped",
            "Remove the FEATURE_PORTAL_RETAINED_RESEARCH restriction to allow new portal runs.",
        )
    if research_admission_stopped():
        return (
            "admission_stopped",
            "Check the research admission settings to allow new runs.",
        )
    if research_admission_stopped(profile) or not research_enabled(
        f"portal_retained_research_{profile}"
    ):
        return (
            "profile_stopped",
            "Check the profile admission settings to allow new runs.",
        )
    if problem is not None:
        return problem
    if not _portal_execution_ready(app):
        return "presentation_unavailable", getattr(
            app.state,
            "portal_presentation_detail",
            "Verify portal presentation storage and settings.",
        )
    if not getattr(app.state, "llm_model", None):
        return "providers_unconfigured", "Configure the research model."
    return None


def _build_event(
    record: _RunRecord,
    event: Literal["accepted", "progress", "done", "error", "cancelled"],
    state: ProtocolState,
    **kwargs: Any,
) -> ProtocolEvent:
    return ProtocolEvent(
        protocol_version="research/1",
        run_id=record.run_id,
        sequence=len(record.events) + 1,
        event=event,
        state=state,
        **kwargs,
    )


def _event(
    record: _RunRecord,
    event: Literal["accepted", "progress", "done", "error", "cancelled"],
    state: ProtocolState,
    **kwargs: Any,
) -> ProtocolEvent:
    event_record = _build_event(record, event, state, **kwargs)
    record.events.append(event_record)
    return event_record


def _decode_b64(value: Any, label: str) -> bytes:
    if not isinstance(value, str):
        raise DurableResearchError(f"durable {label} payload is invalid")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise DurableResearchError(f"durable {label} payload is invalid") from exc


def _durable_artifact_payload(record: _RunRecord) -> dict[str, Any]:
    if record.journey is None:
        raise DurableResearchError("completed run has no fixture material")
    manifest = record.journey.manifest_bytes
    artifacts: dict[str, dict[str, str]] = {}
    for report in record.journey.reports:
        artifacts[report.artifact.artifact_id] = {
            "body_b64": base64.b64encode(report.body).decode("ascii"),
            "content_digest": report.artifact.content_digest,
        }
    payload = {
        "manifest": {
            "body_b64": base64.b64encode(manifest).decode("ascii"),
            "content_digest": hashlib.sha256(manifest).hexdigest(),
        },
        "artifacts": artifacts,
        "knowledge_digest": hashlib.sha256(record.journey.knowledge_bytes).hexdigest(),
        "knowledge_b64": base64.b64encode(record.journey.knowledge_bytes).decode(
            "ascii"
        ),
        "evidence": {
            source.reference.snapshot_id: {
                "body_b64": base64.b64encode(source.body).decode("ascii"),
                "media_type": source.media_type,
                "content_digest": hashlib.sha256(source.body).hexdigest(),
            }
            for source in record.journey.sources
        },
    }
    encoded_size = len(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    if encoded_size > _MAX_DURABLE_TERMINAL_PAYLOAD_BYTES:
        raise DurableResearchError("durable fixture payload exceeds its size bound")
    return payload


def _decode_durable_artifacts(
    terminal: dict[str, Any],
) -> tuple[bytes | None, dict[str, tuple[bytes, str]]]:
    material = terminal.get("artifacts")
    manifest_payload = terminal.get("manifest")
    if material is None and manifest_payload is None:
        return None, {}
    if not isinstance(manifest_payload, dict) or not isinstance(material, dict):
        raise DurableResearchError("durable artifact payload is invalid")
    manifest = _decode_b64(manifest_payload.get("body_b64"), "manifest")
    if hashlib.sha256(manifest).hexdigest() != manifest_payload.get("content_digest"):
        raise DurableResearchError("durable manifest digest mismatch")
    artifacts: dict[str, tuple[bytes, str]] = {}
    for artifact_id, item in material.items():
        if not isinstance(artifact_id, str) or not isinstance(item, dict):
            raise DurableResearchError("durable artifact payload is invalid")
        body = _decode_b64(item.get("body_b64"), "artifact")
        digest = item.get("content_digest")
        if not isinstance(digest, str) or hashlib.sha256(body).hexdigest() != digest:
            raise DurableResearchError("durable artifact digest mismatch")
        artifacts[artifact_id] = (body, digest)
    return manifest, artifacts


def _restore_events(durable: DurableRun) -> list[ProtocolEvent]:
    terminal = durable.terminal_payload or {}
    raw_events = terminal.get("events") or durable.payload.get("events") or []
    if not isinstance(raw_events, list):
        raise DurableResearchError("durable event history is invalid")
    try:
        return [ProtocolEvent.model_validate(item) for item in raw_events]
    except (TypeError, ValueError) as exc:
        raise DurableResearchError("durable event history is invalid") from exc


def _durable_terminal_payload(
    record: _RunRecord,
    terminal_event: ProtocolEvent,
    retained: RetainedArtifactSet | None = None,
) -> dict[str, Any]:
    projected_result = dict(record.result or {})
    if retained is not None:
        projected_result.pop("summary", None)
    projected_events = []
    for event in (*record.events, terminal_event):
        value = event.model_dump(mode="json")
        if retained is not None and event.event == "done":
            value["result"] = projected_result
        projected_events.append(value)
    payload = {
        "research_id": record.research_id,
        "result": projected_result,
        "events": projected_events,
    }
    if retained is None:
        terminal = {**payload, **_durable_artifact_payload(record)}
    else:
        terminal = {
            **payload,
            "artifact_authority": {
                "schema_version": "postgres-artifact-authority/1",
                "scope_id": str(retained.scope_id),
                "research_id": str(retained.research_id),
                "run_id": str(retained.run_id),
                "artifact_set_id": str(retained.artifact_set_id),
                "manifest_digest": retained.manifest_digest,
                "set_digest": retained.set_digest,
                "artifacts": {
                    item.layer: {
                        "artifact_id": item.artifact_id,
                        "content_digest": item.content_digest,
                    }
                    for item in retained.artifacts
                },
            },
        }
    if (
        len(json.dumps(terminal, separators=(",", ":")).encode("utf-8"))
        > _MAX_DURABLE_TERMINAL_PAYLOAD_BYTES
    ):
        raise DurableResearchError("durable terminal projection exceeds its size bound")
    return terminal


async def _hydrate_authority_record(record: _RunRecord) -> None:
    """Restore the public summary from PostgreSQL without copying it into Valkey."""
    if (
        record.state != "completed"
        or record.result is None
        or "summary" in record.result
        or record.result.get("profile") == "ask"
        or record.artifact_authority is None
        or record.authority_set_digest is None
    ):
        return
    try:
        retained = await record.artifact_authority.read(
            _scope_uuid(record.scope_id), UUID(record.research_id)
        )
    except StorageConflictError as exc:
        raise HTTPException(
            status_code=getattr(exc, "status_code", 503),
            detail="Artifact authority unavailable",
        ) from exc
    if retained.set_digest != record.authority_set_digest:
        raise HTTPException(status_code=503, detail="Artifact integrity unavailable")
    summary = next(item for item in retained.artifacts if item.layer == "summary")
    record.result["summary"] = summary.body.decode("utf-8")
    if record.events and record.events[-1].event == "done":
        record.events[-1] = record.events[-1].model_copy(
            update={"result": record.result}
        )


def _record_projection(record: _RunRecord) -> dict[str, Any]:
    terminal = (
        record.events[-1] if record.events and record.events[-1].terminal else None
    )
    return {
        "protocol_version": "research/1",
        "run_id": record.run_id,
        "research_id": record.research_id,
        "state": record.state,
        "execution_outcome": (
            "completed"
            if record.state == "completed"
            else record.state
            if record.state in {"failed", "cancelled"}
            else None
        ),
        "result": record.result
        if record.state == "completed" and record.result is not None
        else None,
        "error": record.error if terminal and terminal.event == "error" else None,
        **(
            {
                "webhook": {
                    "state": (record.notification or {}).get("state", "pending"),
                    "attempts": (record.notification or {}).get("attempts", 0),
                }
            }
            if record.webhook_requested
            else {}
        ),
        "status_url": f"{_ROUTE_PREFIX}/runs/{record.run_id}",
        "events_url": f"{_ROUTE_PREFIX}/runs/{record.run_id}/events",
    }


def _check_retained_ledger(record: _RunRecord) -> DurableRun | None:
    current = None
    if record.durable_ledger is not None:
        current = record.durable_ledger.get(record.run_id)
        if current is None:
            if (
                record.artifact_authority is not None
                and record.state == "completed"
                and record.authority_set_digest is not None
            ):
                record.durable_ledger = (
                    None  # completed PostgreSQL roots outlive the execution ledger
                )
                return None
            raise HTTPException(status_code=410, detail="Research run expired")
        if current.state == "deleted":
            record.deleted = True
        elif current.state in {"completed", "failed", "cancelled"} and record.state in {
            "accepted",
            "running",
            "cancel_requested",
        }:
            restored = _restore_durable_record(current)
            for name in (
                "state",
                "result",
                "error",
                "events",
                "durable_manifest",
                "durable_artifacts",
                "durable_knowledge",
                "durable_evidence",
                "authority_set_digest",
            ):
                setattr(record, name, getattr(restored, name))
        record.notification = current.notification
    if record.deleted:
        raise HTTPException(status_code=410, detail="Research run deleted")
    return current


def _find_run(run_id: str, request: Request) -> _RunRecord:
    record = _RUNS.get(run_id)
    if record is None and _durable_enabled():
        for ledger in _visible_ledgers(request):
            durable = ledger.get(run_id)
            if durable is None:
                continue
            try:
                record = _restore_durable_record(durable)
            except DurableResearchError as exc:
                raise HTTPException(
                    status_code=503, detail="Durable research projection unavailable"
                ) from exc
            record.durable_ledger = ledger
            if _artifact_authority_enabled():
                record.artifact_authority = _artifact_authority(request)
            if record.scope_id != _scope_id(request):
                raise HTTPException(status_code=404, detail="Research run not found")
            _RUNS[run_id] = record
            if (
                durable.state in {"admitted", "running"}
                and record.artifact_authority is None
                and portal_scope(request) is None
            ):
                record.task = asyncio.create_task(_execute_run(record))
            break
    if record is None or record.scope_id != _scope_id(request):
        raise HTTPException(status_code=404, detail="Research run not found")
    record.app = request.app
    _check_retained_ledger(record)
    return record


def _decode_retained_evidence(terminal: dict[str, Any]) -> dict[str, tuple[bytes, str]]:
    material = terminal.get("evidence", {})
    if not isinstance(material, dict) or len(material) > 1000:
        raise DurableResearchError("invalid durable evidence")
    selected = {}
    total = 0
    for snapshot, item in material.items():
        if not isinstance(snapshot, str) or not isinstance(item, dict):
            raise DurableResearchError("invalid durable evidence")
        body = _decode_b64(item.get("body_b64"), "evidence")
        total += len(body)
        if (
            total > _MAX_DURABLE_TERMINAL_PAYLOAD_BYTES
            or hashlib.sha256(body).hexdigest() != item.get("content_digest")
            or item.get("media_type") not in {"text/plain", "text/markdown"}
        ):
            raise DurableResearchError("invalid durable evidence")
        selected[snapshot] = (body, item["media_type"])
    return selected


def _restore_durable_record(durable: DurableRun) -> _RunRecord:
    payload = durable.payload
    terminal = durable.terminal_payload or {}
    state = durable.state
    deleted = state == "deleted"
    if state not in {
        "accepted",
        "running",
        "cancel_requested",
        "completed",
        "failed",
        "cancelled",
        "deleted",
    }:
        state = "accepted"
    if deleted:
        # Deletion is a durable tombstone, not a public protocol state.
        state = "cancelled"
    typed_state = cast(
        Literal[
            "accepted",
            "running",
            "cancel_requested",
            "completed",
            "failed",
            "cancelled",
        ],
        state,
    )
    manifest, artifacts = _decode_durable_artifacts(terminal)
    if "knowledge_b64" in terminal:
        knowledge = _decode_b64(terminal["knowledge_b64"], "knowledge")
        if len(knowledge) > _MAX_DURABLE_TERMINAL_PAYLOAD_BYTES or hashlib.sha256(
            knowledge
        ).hexdigest() != terminal.get("knowledge_digest"):
            raise DurableResearchError("durable knowledge digest mismatch")
    authority_pointer = terminal.get("artifact_authority")
    authority_set_digest = (
        authority_pointer.get("set_digest")
        if isinstance(authority_pointer, dict)
        and isinstance(authority_pointer.get("set_digest"), str)
        else None
    )
    return _RunRecord(
        run_id=durable.run_id,
        research_id=str(payload.get("research_id", durable.run_id)),
        scope_id=durable.scope_id,
        objective=str(payload.get("objective", "Recovered experimental research run")),
        request_digest=durable.request_digest,
        state=typed_state,
        result=terminal.get("result") if typed_state == "completed" else None,
        events=_restore_events(durable),
        durable_knowledge=_decode_b64(terminal["knowledge_b64"], "knowledge")
        if "knowledge_b64" in terminal
        else None,
        durable_evidence=_decode_retained_evidence(terminal),
        durable_manifest=manifest,
        durable_artifacts=artifacts,
        authority_set_digest=authority_set_digest,
        durable_ledger=None,
        deleted=deleted,
        preserve_html=payload.get("preserve_html") is True,
        execution_mode=payload.get("execution_mode", "fixture"),
        profile=payload["profile"]
        if payload.get("profile") in {"ask", "deep"}
        else None,
        admitted_at=datetime.fromtimestamp(durable.created_at_ms / 1000, UTC),
        error=terminal.get("error"),
        notification=durable.notification,
        webhook_requested=isinstance(payload.get("webhook"), str),
        output_routing=payload.get("output_routing"),
    )


def _artifact_result(record: _RunRecord) -> dict[str, Any]:
    journey = record.journey
    manifest = journey.candidate.admitted.manifest
    summary = next(
        report for report in journey.reports if report.artifact.layer == "summary"
    )
    return {
        "research_id": record.research_id,
        "ir_revision_id": manifest.revision_id,
        "artifact_set_id": manifest.artifact_set_id,
        "summary": summary.body.decode("utf-8"),
        "coverage": manifest.coverage,
        "manifest_url": f"{_ROUTE_PREFIX}/artifact-sets/{manifest.artifact_set_id}",
        "artifacts": {
            report.artifact.layer: f"{_ROUTE_PREFIX}/artifacts/{report.artifact.artifact_id}"
            for report in journey.reports
        },
    }


def _retained_artifact_result(retained: RetainedArtifactSet) -> dict[str, Any]:
    manifest = json.loads(retained.manifest)
    if manifest.get("schema_version") == ASK_ARTIFACT_SCHEMA:
        return {
            "research_id": str(retained.research_id),
            "artifact_set_id": str(retained.artifact_set_id),
            "profile": "ask",
            "verification": "insufficient_evidence"
            if manifest["coverage"] == "insufficient"
            else "citation_validated",
            "coverage": manifest["coverage"],
            "manifest_url": f"{_ROUTE_PREFIX}/artifact-sets/{retained.artifact_set_id}",
            "artifacts": {},
        }
    summary = next(item for item in retained.artifacts if item.layer == "summary")
    return {
        "research_id": str(retained.research_id),
        "ir_revision_id": manifest["revision_id"],
        "artifact_set_id": str(retained.artifact_set_id),
        "summary": summary.body.decode("utf-8"),
        "coverage": manifest["coverage"],
        "manifest_url": f"{_ROUTE_PREFIX}/artifact-sets/{retained.artifact_set_id}",
        "artifacts": {
            item.layer: f"{_ROUTE_PREFIX}/artifacts/{item.artifact_id}"
            for item in retained.artifacts
        },
    }


async def _reconcile_authority(record: _RunRecord) -> None:
    async with _execution_lock(record):
        await _reconcile_authority_locked(record)


async def _reconcile_authority_locked(record: _RunRecord) -> None:
    """Project an already committed PostgreSQL result into Valkey after loss."""
    if (
        record.state not in {"accepted", "running"}
        or record.artifact_authority is None
        or record.durable_ledger is None
    ):
        return
    retained = await record.artifact_authority.find_run(
        _scope_uuid(record.scope_id), UUID(record.run_id)
    )
    if retained is None:
        if record.task is None and not record.scope_id.startswith(
            (PORTAL_SCOPE_PREFIX, BROWSER_SCOPE_PREFIX)
        ):
            record.task = asyncio.create_task(_execute_run(record))
        return
    try:
        claimed = record.durable_ledger.claim(
            record.run_id,
            owner_id=f"reconciler:{uuid4()}",
            attempt_id=f"reconcile:{uuid4()}",
        )
    except DurableConflictError:
        # A live owner still holds the lease. Leave the committed PostgreSQL
        # result in place and let a later status/SSE request reconcile it once
        # that lease has expired.
        return
    if claimed.owner_id is None:
        raise DurableResearchError("reconciliation owner unavailable")
    record.durable_owner_id = claimed.owner_id
    record.durable_generation = claimed.owner_generation
    _project_retained_owned(record, retained)


def _project_retained_owned(record: _RunRecord, retained: RetainedArtifactSet) -> None:
    if (
        record.durable_ledger is None
        or record.durable_owner_id is None
        or record.durable_generation is None
    ):
        raise LeaseLostError("retained projection requires owned execution")
    record.result = _retained_artifact_result(retained)
    record.authority_set_digest = retained.set_digest
    terminal_event = _build_event(record, "done", "completed", result=record.result)
    terminal_payload = _durable_terminal_payload(record, terminal_event, retained)
    checkpoint_digest = hashlib.sha256(
        json.dumps(terminal_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()
    result_digest = hashlib.sha256(
        json.dumps(record.result, sort_keys=True).encode("utf-8")
    ).hexdigest()
    record.durable_ledger.checkpoint(
        record.run_id,
        record.durable_owner_id,
        record.durable_generation,
        "terminal_projection",
        checkpoint_digest,
    )
    record.durable_ledger.commit_result(
        record.run_id,
        record.durable_owner_id,
        record.durable_generation,
        result_digest,
        terminal_payload=terminal_payload,
    )
    record.state = "completed"
    record.events.append(terminal_event)


@asynccontextmanager
async def _execution_lock(record: _RunRecord):
    if record.execution_mode == "live" and record.artifact_authority is not None:
        async with record.artifact_authority.execution_lock(
            _scope_uuid(record.scope_id), UUID(record.research_id)
        ):
            yield
    else:
        yield


async def _renew_owner(record: _RunRecord, worker: asyncio.Task[Any]) -> None:
    ledger = record.durable_ledger
    if (
        ledger is None
        or record.durable_owner_id is None
        or record.durable_generation is None
    ):
        raise LeaseLostError("renewal requires owned execution")
    owner, generation = record.durable_owner_id, record.durable_generation
    try:
        while True:
            await asyncio.sleep(ledger.lease_ms / 3000)
            await asyncio.to_thread(
                ledger.heartbeat,
                record.run_id,
                owner,
                generation,
            )
    except asyncio.CancelledError:
        raise
    except Exception:
        # The old worker must stop dispatching when renewal is uncertain.
        worker.cancel()


async def _execute_run(record: _RunRecord) -> None:
    if (
        record.execution_mode == "live"
        and bundled_research()
        and not getattr(record.app.state, "research_core_ready", False)
    ):
        return
    if record.profile is not None and not _portal_execution_ready(record.app):
        return
    if (
        record.preserve_html
        and getattr(getattr(record.app, "state", None), "offline_ready", None) is False
    ):
        return
    output_service = getattr(getattr(record.app, "state", None), "output_service", None)
    if output_service is not None and record.execution_mode == "live":
        with output_service.bind(output_service.restore(record.output_routing)):
            await _execute_bound_run(record)
            if record.state == "completed" and record.journey is not None:
                await _export_published_reports(record, record.journey)
        return
    await _execute_bound_run(record)


class _RetryAskSaveError(Exception):
    """Publication is unavailable or its commit outcome must be reconciled."""


async def _complete_ask_save(
    record: _RunRecord, claimed: DurableRun, handoff: str
) -> None:
    ledger = record.durable_ledger
    assert ledger is not None and claimed.owner_id is not None
    app_state = record.app.state
    slots = getattr(app_state, "ask_save_slots", None)
    if slots is None:
        slots = app_state.ask_save_slots = asyncio.Semaphore(2)
    async with slots:
        try:
            async with asyncio.timeout(15), record.lock, _execution_lock(record):
                if record.deleted or record.state in {"cancelled", "cancel_requested"}:
                    return
                await asyncio.to_thread(
                    ledger.heartbeat,
                    record.run_id,
                    claimed.owner_id,
                    claimed.owner_generation,
                )
                if datetime.now(UTC).timestamp() * 1000 >= claimed.retry_deadline_ms:
                    raise DurableResearchError("Ask publication window expired")
                receipts = await asyncio.to_thread(
                    ledger.ask_acquisition_receipts, claimed
                )
                result = decode_ask_handoff(handoff, receipts)
                with portal_stage(record.run_id, "publication"):
                    await _publish_run(
                        record, result, presentation=result.draft, from_ask_handoff=True
                    )
        except (ValueError, DurableResearchError):
            raise
        except Exception as exc:
            # The next owner checks for a committed root before retrying storage.
            raise _RetryAskSaveError from exc


async def _execute_bound_run(record: _RunRecord) -> None:
    renewal = None
    recorder: QuickAskRecorder | None = None
    claimed: DurableRun | None = None
    presentation: PortalPresentationDraft | None = None
    handoff = None
    try:
        async with record.lock, _execution_lock(record):
            if record.deleted:
                record.state = "cancelled"
                return
            if record.state not in {"accepted", "running"}:
                return
            if record.durable_ledger is not None:
                try:
                    claimed = await asyncio.to_thread(
                        record.durable_ledger.claim,
                        record.run_id,
                        owner_id=f"worker:{uuid4()}",
                        attempt_id=f"attempt:{uuid4()}",
                    )
                except DurableConflictError:
                    return
                record.durable_owner_id = claimed.owner_id
                record.durable_generation = claimed.owner_generation
                if (
                    record.execution_mode == "live"
                    and record.artifact_authority is not None
                ):
                    retained = await record.artifact_authority.find_run(
                        _scope_uuid(record.scope_id), UUID(record.run_id)
                    )
                    if retained is not None:
                        _project_retained_owned(record, retained)
                        return
                worker = asyncio.current_task()
                assert worker is not None
                renewal = asyncio.create_task(_renew_owner(record, worker))
            record.state = "running"
            _event(record, "progress", "running", stage="acquisition")
        if claimed is not None and claimed.ask_handoff is not None:
            # Preserve the validated Copy payload if finalization fails on a
            # replacement worker before it can reconstruct the evidence.
            handoff = claimed.ask_handoff
            presentation = PortalPresentationDraft.model_validate(
                json.loads(handoff)["presentation"]
            )
            await _complete_ask_save(record, claimed, handoff)
            return
        if record.execution_mode == "live":
            if claimed is None:
                raise LeaseLostError("live research requires a durable admission")
            if record.profile is not None:
                verify_portal_endpoints(claimed, record.app)
            remaining = (
                claimed.created_at_ms / 1000
                + execution_timeout_seconds(claimed.payload.get("policy_version"))
                - datetime.now(UTC).timestamp()
            )
            async with asyncio.timeout(max(0, remaining)):
                if record.profile == "ask":
                    if record.durable_ledger is None or claimed.owner_id is None:
                        raise LeaseLostError("Ask requires a durable owner")
                    recorder = QuickAskRecorder(
                        record.durable_ledger,
                        record.run_id,
                        claimed.owner_id,
                        claimed.owner_generation,
                    )

                    async def progress(stage: str, _count: int) -> None:
                        _event(record, "progress", "running", stage=stage)
                        if record.ask_stream is not None:
                            record.ask_stream.emit("progress", stage=stage)

                    def sources_ready(rows: list[dict[str, Any]]) -> None:
                        if record.ask_stream is not None:
                            record.ask_stream.emit(
                                "sources",
                                sources=[
                                    {
                                        "url": row["url"],
                                        "title": (row.get("title") or "")[:1000],
                                    }
                                    for row in rows
                                ],
                            )

                    with portal_stage(record.run_id, "provider"):
                        if research_enabled(ASK_STREAM_FEATURE):
                            if record.ask_stream is None:
                                record.ask_stream = AskStream(record.run_id)
                            accepted = await execute_ask(
                                claimed,
                                record.app,
                                recorder,
                                progress,
                                sources_ready=sources_ready,
                            )
                        else:
                            accepted = await execute_ask(
                                claimed, record.app, recorder, progress
                            )
                    background_save = research_enabled(
                        ASK_STREAM_FEATURE
                    ) and research_enabled("portal_ask_background_save")
                    result: Any = ask_publication(
                        claimed, accepted, include_evidence=not background_save
                    )
                    presentation = result.draft
                    if background_save:
                        handoff = encode_ask_handoff(result)
                else:
                    result = await run_live(record, record.app)
                    if record.profile == "deep":
                        presentation = deep_presentation(
                            claimed, result, record.portal_source_titles
                        )
        else:
            journey = example_journey(
                scope_id=record.scope_id,
                research_id=record.research_id,
                objective=record.objective,
                artifact_set_id=str(
                    uuid5(NAMESPACE_URL, f"groktocrawl-x:artifact-set:{record.run_id}")
                ),
            )
            result = await journey.run()
        async with record.lock, _execution_lock(record):
            if record.deleted or record.state in {"cancelled", "cancel_requested"}:
                record.state = "cancelled"
                _event(record, "cancelled", "cancelled")
                return
            if record.durable_ledger is not None:
                if record.durable_owner_id is None or record.durable_generation is None:
                    raise LeaseLostError("publication requires owned execution")
                await asyncio.to_thread(
                    record.durable_ledger.heartbeat,
                    record.run_id,
                    record.durable_owner_id,
                    record.durable_generation,
                )
            if handoff is not None:
                assert claimed is not None and record.durable_ledger is not None
                with portal_stage(record.run_id, "durable_handoff"):
                    await asyncio.to_thread(
                        record.durable_ledger.save_ask_handoff, claimed, handoff
                    )
                if record.ask_stream is not None:
                    record.ask_stream.notify()
            elif presentation is not None:
                with portal_stage(record.run_id, "publication"):
                    await _publish_run(record, result, presentation=presentation)
            else:
                await _publish_run(record, result)
        if handoff is not None:
            assert claimed is not None
            await _complete_ask_save(record, claimed, handoff)
    except asyncio.CancelledError:
        # Shutdown/lease loss leaves running work reclaimable. A client cancel
        # has its own durable fence; neither invents successful provider receipts.
        if record.durable_ledger is None and record.state not in {
            "completed",
            "failed",
        }:
            record.state = "cancelled"
            _event(record, "cancelled", "cancelled")
        raise
    except (LeaseLostError, _RetryAskSaveError):
        return
    except Exception as exc:
        if record.artifact_authority is not None:
            try:
                retained = await record.artifact_authority.find_run(
                    _scope_uuid(record.scope_id), UUID(record.run_id)
                )
                if retained is not None:
                    # PG committed but the projection was interrupted. A later
                    # owner/read reconciles the exact root without paid calls.
                    return
            except Exception:
                # Publication may have committed. Do not invent a failed root
                # while the authority cannot settle that outcome.
                return
        async with record.lock:
            if record.state in {"completed", "cancelled"} or record.deleted:
                return
            pending_dispatch = False
            if record.execution_mode == "live" and record.durable_ledger is not None:
                try:
                    pending_dispatch = await asyncio.to_thread(
                        record.durable_ledger.has_pending_dispatch,
                        record.run_id,
                        exclude_ask_captures=record.profile == "ask",
                    )
                except Exception:
                    return
            record.error = {
                "code": "outcome_unknown"
                if isinstance(exc, OutcomeUnknownError) or pending_dispatch
                else "historical_validity_unestablished"
                if isinstance(exc, HistoricalValidityError)
                else "research_run_failed"
                if record.execution_mode == "live"
                else "fixture_run_failed",
                "retryable": False,
            }
            if (
                record.error["code"] == "outcome_unknown"
                and recorder
                and recorder.failed_operation
            ):
                record.error["operation"] = recorder.failed_operation
            if handoff is not None or (
                claimed is not None and claimed.ask_handoff is not None
            ):
                record.error = {"code": "ask_save_failed", "retryable": False}
            if record.profile == "ask" and not pending_dispatch:
                if isinstance(
                    exc,
                    (
                        QuickAskBudgetError,
                        CitationValidationError,
                        RetryableRateLimitError,
                        ProviderOutputError,
                    ),
                ):
                    record.error = {
                        "code": exc.error_code.lower(),
                        "message": exc.detail,
                        "retryable": False,
                    }
            if isinstance(exc, ModelOutputLimitError) and not pending_dispatch:
                record.error = {
                    "code": exc.code,
                    "message": "Model response reached its output limit. No report was published.",
                    "diagnostics": exc.diagnostics,
                    "retryable": False,
                }
            if isinstance(exc, UnverifiedResearchError) and not pending_dispatch:
                record.error = {
                    "code": "evidence_not_verified",
                    "reason": exc.reason,
                    "message": exc.message,
                    "retryable": False,
                }
            if isinstance(exc, SourceScopeUnavailableError) and not pending_dispatch:
                record.error = {
                    "code": "source_scope_unavailable",
                    "message": (
                        "No permitted research source could be acquired. "
                        "No out-of-scope source was substituted."
                    ),
                    "coverage": "insufficient",
                    "retryable": False,
                }
            failure = _build_event(record, "error", "failed", error=record.error)
            if (
                record.durable_ledger is not None
                and record.durable_owner_id is not None
                and record.durable_generation is not None
            ):
                try:
                    await asyncio.to_thread(
                        record.durable_ledger.fail,
                        record.run_id,
                        record.durable_owner_id,
                        record.durable_generation,
                        {
                            "research_id": record.research_id,
                            "error": record.error,
                            "events": [
                                event.model_dump(mode="json")
                                for event in (*record.events, failure)
                            ],
                        },
                    )
                except DurableResearchError:
                    return
            record.state = "failed"
            if handoff is not None and record.error["code"] == "ask_save_failed":
                record.ask_unsaved_draft = presentation
            record.events.append(failure)
    finally:
        if renewal is not None:
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)
        if record.task is asyncio.current_task():
            record.task = None


async def recover_research_runs(app: Any, shutdown: asyncio.Event) -> None:
    """Reconcile/reclaim admitted work without requiring a client to poll it."""
    request = Request({"type": "http", "app": app})
    legacy = _durable_ledger(request)
    while not shutdown.is_set():
        try:
            portal_ready = _portal_execution_ready(app)
            ledgers = (
                (legacy, _durable_ledger(request, portal=True))
                if research_enabled(PORTAL_OWNER_FEATURE)
                else (legacy,)
            )
            for ledger in ledgers:
                pending = await asyncio.to_thread(ledger.reclaimable)
                eligible = (
                    run
                    for run in pending
                    if (
                        run.payload.get("execution_mode") != "live"
                        or getattr(app.state, "research_core_ready", None) is not False
                    )
                    and (run.payload.get("profile") is None or portal_ready)
                    and not (
                        run.payload.get("preserve_html")
                        and getattr(app.state, "offline_ready", None) is False
                    )
                )
                from itertools import islice

                for durable in islice(eligible, 100):
                    record = _RUNS.get(durable.run_id)
                    if record is None:
                        record = _restore_durable_record(durable)
                        _RUNS[durable.run_id] = record
                    record.durable_ledger = ledger
                    record.app = app
                    if _artifact_authority_enabled():
                        record.artifact_authority = _artifact_authority(request)
                    if record.task is None or record.task.done():
                        record.task = asyncio.create_task(_execute_run(record))
        except asyncio.CancelledError:
            raise
        except Exception:
            # A transient storage outage is not permission to dispatch without
            # ownership. The next scan may recover once authority returns.
            pass
        with suppress(TimeoutError):
            await asyncio.wait_for(shutdown.wait(), timeout=0.5)


async def stop_research_runs(app: Any) -> None:
    """Stop this process's workers; leave durable intents for safe recovery."""
    tasks = [
        record.task
        for record in _RUNS.values()
        if record.app is app and record.task is not None and not record.task.done()
    ]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    warm = getattr(app.state, "portal_ask_storage", None)
    if warm is not None:
        await warm.close()
        app.state.portal_ask_storage = None


async def _publish_run(
    record: _RunRecord,
    result: Any,
    *,
    presentation: PortalPresentationDraft | None = None,
    from_ask_handoff: bool = False,
) -> None:
    if presentation is not None and (
        record.artifact_authority is None
        or record.durable_ledger is None
        or record.durable_owner_id is None
        or record.durable_generation is None
    ):
        raise StorageConflictError("portal presentation requires durable publication")
    is_ask = isinstance(result, AskPublication)
    if not is_ask:
        record.journey = result
        record.result = _artifact_result(record)
    terminal_event: ProtocolEvent | None = None
    if (
        record.durable_ledger is not None
        and record.durable_owner_id is not None
        and record.durable_generation is not None
    ):
        retained = None
        if is_ask:
            if record.artifact_authority is None or presentation != result.draft:
                raise StorageConflictError(
                    "Ask publication requires its owned presentation"
                )
            with (
                nullcontext()
                if from_ask_handoff
                else portal_stage(record.run_id, "durable_handoff")
            ):
                retained = await record.artifact_authority.commit(
                    _scope_uuid(record.scope_id),
                    UUID(record.research_id),
                    UUID(record.run_id),
                    result.manifest.artifact_set_id,
                    result.manifest.model_dump_json().encode("utf-8"),
                    {},
                    evidence=result.evidence,
                    knowledge=result.knowledge,
                    presentation=presentation,
                )
            record.result = _retained_artifact_result(retained)
            record.authority_set_digest = retained.set_digest
        elif record.artifact_authority is not None:
            manifest = result.candidate.admitted.manifest
            retained = await record.artifact_authority.commit(
                _scope_uuid(record.scope_id),
                UUID(record.research_id),
                UUID(record.run_id),
                UUID(manifest.artifact_set_id),
                result.manifest_bytes,
                {
                    report.artifact.layer: (
                        report.artifact.artifact_id,
                        report.body,
                    )
                    for report in result.reports
                },
                knowledge=result.knowledge_bytes,
                captures=record.captures or None,
                presentation=presentation,
                evidence={
                    source.reference.snapshot_id: (source.body, source.media_type)
                    for source in result.sources
                },
            )
            record.authority_set_digest = retained.set_digest
        terminal_event = _build_event(record, "done", "completed", result=record.result)
        terminal_payload = _durable_terminal_payload(record, terminal_event, retained)
        checkpoint_digest = hashlib.sha256(
            json.dumps(terminal_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()
        result_digest = hashlib.sha256(
            json.dumps(record.result, sort_keys=True).encode("utf-8")
        ).hexdigest()
        record.durable_ledger.checkpoint(
            record.run_id,
            record.durable_owner_id,
            record.durable_generation,
            "terminal_projection",
            checkpoint_digest,
        )
        record.durable_ledger.commit_result(
            record.run_id,
            record.durable_owner_id,
            record.durable_generation,
            result_digest,
            terminal_payload=terminal_payload,
        )
    record.state = "completed"
    if terminal_event is not None:
        record.events.append(terminal_event)
    else:
        _event(record, "done", "completed", result=record.result)


async def _export_published_reports(record: _RunRecord, result: JourneyResult) -> None:
    context = json.loads(result.knowledge_bytes)["context"]
    snapshots = {item["snapshot_id"]: item for item in context["snapshots"]}
    evidence = {
        item["evidence_id"]: item["snapshot_id"] for item in context["evidence"]
    }
    async with asyncio.TaskGroup() as tasks:
        for report in result.reports:
            cited_snapshots = dict.fromkeys(
                evidence[evidence_id]
                for statement in report.artifact.statements
                for evidence_id in statement.evidence_ids
            )
            tasks.create_task(
                capture_synthesis(
                    {
                        "result": report.body.decode("utf-8"),
                        "citations": [
                            {
                                "snapshot_id": snapshot_id,
                                "url": snapshots[snapshot_id]["canonical_url"],
                                "sha256": snapshots[snapshot_id]["content_digest"],
                            }
                            for snapshot_id in cited_snapshots
                        ],
                    },
                    publication_id=report.artifact.artifact_id,
                    run_id=record.run_id,
                )
            )


def capability_document() -> dict[str, Any]:
    """Return the honest capability boundary for the current W6 slice."""
    runs_available = research_enabled("experimental_research_runs")
    durable = runs_available and _durable_enabled()
    admission_stopped = research_admission_stopped()
    fixture_creation = (
        runs_available
        and not admission_stopped
        and research_enabled("experimental_research_fixture_runs")
    )
    live_configured = (
        durable
        and _artifact_authority_enabled()
        and not research_enabled("experimental_research_fixture_runs")
    )
    live_creation = live_configured and not admission_stopped
    return {
        "protocol_version": "research/1",
        "route_prefix": _ROUTE_PREFIX,
        "live_research_available": live_creation,
        "implementation_stage": "postgres_artifact_authority_live_adapter"
        if live_configured
        else "postgres_artifact_authority_fixture_adapter"
        if durable and _artifact_authority_enabled()
        else "durable_fixture_run_adapter"
        if durable
        else "fixture_run_adapter"
        if runs_available
        else "contract_and_golden_traces",
        "recovery_mode": "postgres_artifacts_valkey_fenced"
        if durable and _artifact_authority_enabled()
        else "valkey_fenced"
        if durable
        else "process_local"
        if runs_available
        else "not_advertised",
        "replay": {
            "mode": "contract_only",
            "window_events": 0,
        },
        "operations": {
            "workspace": {
                "available": runs_available,
                "scope": "independent_roots",
                "source": "existing_artifact_authority",
                "postgres_schema_required": 16
                if _artifact_authority_enabled()
                else None,
            },
            "capabilities": {"available": True},
            "runs": {
                "available": runs_available,
                "reason": None if runs_available else "public_adapters_pending",
                "create_available": fixture_creation or live_creation,
                "creation_reason": None
                if fixture_creation or live_creation
                else "admission_stopped"
                if admission_stopped
                else "durable_artifact_authority_required",
                "execution_mode": "live" if live_configured else "fixture_only",
                "policy": {
                    "searches": 3,
                    "sources": 8,
                    "source_bytes": 256_000,
                    "timeout_seconds": execution_timeout_seconds(CURRENT_LIVE_POLICY)
                    if live_creation
                    else 180,
                    "model_calls": 64,
                    "automatic_ambiguous_call_retry": False,
                    "webhook": live_creation,
                    "as_of": live_creation,
                    "as_of_semantics": "evidence_evaluation_target_not_historical_capture",
                    "source_scope": {
                        "available": live_creation,
                        "modes": ["open", "seeds_only", "allowlist"],
                        "seed_urls": 8,
                        "allowed_hosts": 20,
                        "enforcement": "seed_and_allowed_host_acquisition",
                        "redirect_effective_url_enforced": False,
                    },
                },
            },
            "artifacts": {
                "available": runs_available,
                "reason": None if runs_available else "public_adapters_pending",
            },
            "evidence": {
                "available": runs_available,
                "reason": None if runs_available else "public_adapters_pending",
            },
            "sessions": {
                "available": runs_available,
                "reason": None if runs_available else "public_adapters_pending",
                "mode": "live_research_evidence" if runs_available else None,
            },
        },
    }


@router.get(f"{_ROUTE_PREFIX}/capabilities")
async def get_experimental_research_capabilities(request: Request) -> dict[str, Any]:
    """Advertise owned operations backed by verified dependencies."""
    if not research_enabled("experimental_research"):
        raise HTTPException(status_code=404, detail="Experimental research disabled")
    document = capability_document()
    operations = document["operations"]
    runs = operations["runs"]
    problem = await _bundled_admission_problem(request.app)
    if bundled_research() and problem is None:
        try:
            async with asyncio.timeout(2):
                available = await asyncio.to_thread(_durable_ledger(request).redis.ping)
            if not available:
                raise RedisError("Research ledger ping failed")
        except (RedisError, TimeoutError, HTTPException):
            problem = "storage_unavailable", "Restore the research Valkey service."
    restrictions = legacy_admission_restrictions()
    if restrictions:
        runs["admission_restrictions"] = list(restrictions)
    if research_admission_stopped():
        runs["detail"] = "Check the research admission settings to allow new runs."
    elif problem is not None:
        runs["create_available"] = document["live_research_available"] = False
        runs["creation_reason"], runs["detail"] = problem
        policy = runs["policy"]
        policy["webhook"] = policy["as_of"] = policy["source_scope"]["available"] = (
            False
        )
    if portal_scope(request) is not None:
        profiles: dict[str, Any] = {}
        for profile, modes in _PORTAL_PROFILE_MODES.items():
            issue = _portal_profile_problem(request.app, profile, problem)
            capability: dict[str, Any] = {
                "available": issue is None,
                "source_scope_modes": modes,
            }
            if issue is not None:
                capability["reason"], capability["detail"] = issue
            if profile == "ask":
                capability["direct_stream"] = issue is None and research_enabled(
                    ASK_STREAM_FEATURE
                )
            profiles[profile] = capability
        runs["profiles"] = profiles
    from ..exceptions import OfflineSchemaUnavailableError
    from .offline_exports import context, whole_run_available

    try:
        db, _, _ = context(request)
        await db.ensure_offline()
    except OfflineSchemaUnavailableError as exc:
        operations["offline_exports"] = {
            "available": False,
            "error_code": exc.error_code,
            "reason": "storage_unavailable",
            "detail": getattr(request.app.state, "offline_detail", exc.detail),
        }
        return document
    except HTTPException as exc:
        if bundled_research():
            operations["offline_exports"] = {
                "available": False,
                "reason": "exports_stopped"
                if research_exports_stopped()
                else "storage_unavailable",
                "detail": getattr(request.app.state, "offline_detail", exc.detail)
                if not research_exports_stopped()
                else exc.detail,
            }
        return document
    except Exception:
        if bundled_research():
            operations["offline_exports"] = {
                "available": False,
                "reason": "storage_unavailable",
                "detail": "Verify the private archive database and destination.",
            }
        return document
    whole_run = whole_run_available(request)
    operations["offline_exports"] = {
        "available": True,
        "formats": ["html", "markdown"],
        "packaging": ["zip"],
        "scopes": ["evidence", "whole_run"] if whole_run else ["evidence"],
        "preserve_html": document["live_research_available"],
        "max_sources": 64,
        "retrieval": ["authenticated_download"],
    }
    if bundled_research() and not whole_run:
        operations["offline_exports"].update(
            reason="whole_run_stopped",
            detail="Check whole-run archive settings and portal presentation storage.",
        )
    return document


@router.post(f"{_ROUTE_PREFIX}/runs", status_code=202)
async def create_experimental_research_run(
    payload: CreateResearchRunRequest, request: Request
) -> dict[str, Any]:
    return await admit_research_run(payload, request)


async def admit_research_run(
    payload: CreateResearchRunRequest,
    request: Request,
    *,
    selected_sources: tuple[CapturedSource, ...] = (),
) -> dict[str, Any]:
    """Admit live durable work or an explicitly selected development fixture."""
    admission_started = perf_counter()
    _require_runs()
    await _require_bundled_owner(request)
    if research_admission_stopped():
        raise HTTPException(503, "Research admission is paused by operator settings")
    if (problem := await _bundled_admission_problem(request.app)) is not None:
        raise HTTPException(503, problem[1])
    owned_portal = portal_scope(request) is not None
    if owned_portal and not _durable_enabled():
        raise HTTPException(503, "Portal research requires durable execution")
    if payload.profile is not None:
        if not owned_portal:
            raise HTTPException(403, "Portal profile requires an authenticated owner")
        if (
            not payload.objective.strip()
            or selected_sources
            or payload.webhook is not None
            or payload.as_of is not None
            or payload.preserve_html
            or (
                payload.profile == "ask"
                and payload.source_scope is not None
                and payload.source_scope.constrained
            )
        ):
            raise HTTPException(422, "Unsupported retained research inputs")
    if payload.preserve_html:
        from .offline_exports import context

        context(request)
    if (
        len(selected_sources) > 8
        or sum(len(source.text.encode()) for source in selected_sources) > 256_000
    ):
        raise HTTPException(
            status_code=422, detail="Selected evidence exceeds research context budget"
        )
    fixture = research_enabled("experimental_research_fixture_runs")
    if fixture and payload.source_scope is not None:
        raise HTTPException(
            status_code=422,
            detail="Fixture runs cannot enforce a source scope",
        )
    if fixture and payload.webhook is not None:
        raise HTTPException(
            status_code=422, detail="Fixture runs do not dispatch webhooks"
        )
    if payload.webhook is not None:
        try:
            await asyncio.to_thread(validate_outbound_webhook_url, payload.webhook)
        except WebhookDestinationDNSRetryableError as exc:
            raise HTTPException(
                status_code=503, detail="Webhook destination temporarily unavailable"
            ) from exc
        except WebhookDestinationValidationError as exc:
            raise HTTPException(
                status_code=422, detail="Webhook destination is not allowed"
            ) from exc
    if payload.as_of is not None and (
        payload.as_of.utcoffset() is None or payload.as_of > datetime.now(UTC)
    ):
        raise HTTPException(
            status_code=422,
            detail="as_of must be a timezone-aware nonfuture evidence evaluation target",
        )
    if fixture and payload.as_of is not None:
        raise HTTPException(
            status_code=422, detail="Fixture runs cannot evaluate as_of"
        )
    if not fixture and not (_durable_enabled() and _artifact_authority_enabled()):
        raise HTTPException(
            status_code=503,
            detail="Live research requires durable execution and PostgreSQL artifact authority",
        )
    profile_problem = (
        _portal_profile_problem(request.app, payload.profile)
        if owned_portal and payload.profile is not None
        else None
    )
    profile_disabled = owned_portal and (
        payload.profile is None or profile_problem is not None
    )
    model = getattr(request.app.state, "llm_model", None)
    if not fixture and not model:
        raise HTTPException(
            status_code=503, detail="Configured research model unavailable"
        )
    key = request.headers.get("Idempotency-Key", "").strip()
    if not key or len(key) > 200:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    scope = _scope_id(request)
    durable = (
        _durable_ledger(request, portal=owned_portal) if _durable_enabled() else None
    )
    authority = _artifact_authority(request) if _artifact_authority_enabled() else None
    if (
        payload.profile == "ask"
        and not profile_disabled
        and research_enabled(ASK_STREAM_FEATURE)
        and research_enabled("portal_ask_background_save")
        and type(authority) is ArtifactAuthority
    ):
        warm = getattr(request.app.state, "portal_ask_storage", None)
        if warm is None or warm._conninfo != authority._conninfo:
            if warm is not None:
                await warm.close()
            warm = request.app.state.portal_ask_storage = AskAuthority(authority)
        authority = warm
    if authority is not None:
        try:
            await authority.ensure_evidence_schema()
        except StorageConflictError as exc:
            raise HTTPException(
                status_code=503,
                detail="Artifact evidence schema 16 required before admission",
            ) from exc
        except Exception as exc:
            if not bundled_research():
                raise
            raise HTTPException(503, "Research artifact storage unavailable") from exc
    excluded = {"source_scope"} if payload.source_scope is None else set()
    if payload.preserve_html:
        if fixture or not authority:
            raise HTTPException(503, "Private capture unavailable")
        try:
            await authority.ensure_offline()
        except Exception as exc:
            raise HTTPException(503, "Offline storage unavailable") from exc
    else:
        excluded.add("preserve_html")
    admitted_input = payload.model_dump_json(exclude=excluded).encode()
    if selected_sources:
        admitted_input += json.dumps(
            [asdict(source) for source in selected_sources], sort_keys=True
        ).encode()
    output_routing = routing_snapshot() if not fixture and not owned_portal else None
    digest = hashlib.sha256(admitted_input).hexdigest()
    existing = _IDEMPOTENCY.get((scope, key)) if durable is None else None
    if durable is not None:
        selected_run_id = str(uuid4())
        accepted_event = ProtocolEvent(
            protocol_version="research/1",
            run_id=selected_run_id,
            sequence=1,
            event="accepted",
            state="accepted",
        )
        admitted_payload: dict[str, Any] = {
            "objective": payload.objective,
            "research_id": str(uuid4()),
            "execution_mode": "fixture" if fixture else "live",
            "policy_version": QUICK_ASK_POLICY
            if payload.profile == "ask"
            else "durable-live/4"
            if fixture
            else SCOPED_LIVE_POLICY
            if payload.source_scope is not None
            else CURRENT_LIVE_POLICY,
            "model": model,
            "token_params": _token_budget_params(),
            "selected_sources": [asdict(source) for source in selected_sources],
            "session_scope": portal_scope(request) or request_scope(request),
            "evaluation_time": datetime.now(UTC).isoformat(),
            "as_of": payload.as_of.astimezone(UTC).isoformat().replace("+00:00", "Z")
            if payload.as_of
            else None,
            "webhook": payload.webhook,
            "events": [accepted_event.model_dump(mode="json")],
        }
        if payload.profile is not None:
            admitted_payload["profile"] = payload.profile
            admitted_payload["portal_endpoints"] = endpoint_identity(request.app)
            if payload.profile == "ask":
                admitted_payload["ask_transport"] = ask_transport_settings()
        if payload.preserve_html:
            admitted_payload["preserve_html"] = True
        if output_routing is not None:
            admitted_payload["output_routing"] = output_routing
        if payload.source_scope is not None:
            # The durable claim script round-trips the payload through Lua
            # cjson, which encodes an empty array as {}. Persist only populated
            # collections so scope validation survives that round trip.
            admitted_payload["source_scope"] = {
                key: value
                for key, value in payload.source_scope.model_dump(mode="json").items()
                if value != []
            }
        try:
            portal_legacy = _durable_ledger(request) if owned_portal else None
            legacy_admission = (
                portal_legacy.read_admission(scope, key, digest)
                if portal_legacy
                else None
            )
            if legacy_admission is not None and portal_legacy is not None:
                durable = portal_legacy
                admitted = legacy_admission
            elif profile_disabled:
                existing_admission = durable.read_admission(scope, key, digest)
                if existing_admission is None:
                    if payload.profile is None:
                        raise HTTPException(422, "Portal research profile is required")
                    assert profile_problem is not None
                    raise HTTPException(503, profile_problem[1])
                admitted = existing_admission
            else:
                admitted = durable.admit(
                    scope,
                    key,
                    digest,
                    run_id=selected_run_id,
                    payload=admitted_payload,
                )
        except DurableConflictError as exc:
            raise HTTPException(
                status_code=409, detail="Idempotency key conflict"
            ) from exc
        except RedisError as exc:
            raise HTTPException(503, "Durable research ledger unavailable") from exc
        research_id = str(admitted.payload.get("research_id", str(uuid4())))
        record = _RUNS.get(admitted.run_id)
        if record is None:
            record = _restore_durable_record(admitted)
            record.research_id = research_id
            record.durable_ledger = durable
            _RUNS[admitted.run_id] = record
        record.artifact_authority = authority
        record.app = request.app
        if authority is not None:
            await authority.ensure_scope(_scope_uuid(scope))
        if record.task is None:
            record.task = asyncio.create_task(_execute_run(record))
        if payload.profile is not None:
            record_portal_timing(
                record.run_id, "admission", (perf_counter() - admission_started) * 1000
            )
        return {
            "protocol_version": "research/1",
            "run_id": record.run_id,
            "research_id": record.research_id,
            "state": record.state,
            "status_url": f"{_ROUTE_PREFIX}/runs/{record.run_id}",
            "events_url": f"{_ROUTE_PREFIX}/runs/{record.run_id}/events",
        }
    if existing is not None:
        run_id, prior_digest = existing
        if prior_digest != digest:
            raise HTTPException(status_code=409, detail="Idempotency key conflict")
        record = _RUNS[run_id]
        return {
            "protocol_version": "research/1",
            "run_id": record.run_id,
            "research_id": record.research_id,
            "state": record.state,
            "status_url": f"{_ROUTE_PREFIX}/runs/{record.run_id}",
            "events_url": f"{_ROUTE_PREFIX}/runs/{record.run_id}/events",
        }
    run_id = str(uuid4())
    record = _RunRecord(
        run_id=run_id,
        research_id=str(uuid4()),
        scope_id=scope,
        objective=payload.objective,
        request_digest=digest,
    )
    _event(record, "accepted", "accepted")
    _RUNS[run_id] = record
    _IDEMPOTENCY[(scope, key)] = (run_id, digest)
    record.task = asyncio.create_task(_execute_run(record))
    return {
        "protocol_version": "research/1",
        "run_id": record.run_id,
        "research_id": record.research_id,
        "state": record.state,
        "status_url": f"{_ROUTE_PREFIX}/runs/{record.run_id}",
        "events_url": f"{_ROUTE_PREFIX}/runs/{record.run_id}/events",
    }


@router.get(f"{_ROUTE_PREFIX}/runs/{{run_id}}")
async def get_experimental_research_run(
    run_id: str, request: Request
) -> dict[str, Any]:
    """Return the authoritative process-local run projection."""
    _require_runs()
    record = _find_run(run_id, request)
    await _reconcile_authority(record)
    await _hydrate_authority_record(record)
    return _record_projection(record)


@router.get(f"{_ROUTE_PREFIX}/runs/{{run_id}}/events")
async def stream_experimental_research_events(
    run_id: str, request: Request, wait_ms: int = Query(0, ge=0, le=REPLAY_MAX_WAIT_MS)
) -> StreamingResponse:
    """Replay retained events, optionally waiting for an owned local execution."""
    _require_runs()
    record = _find_run(run_id, request)
    cursor = request.headers.get("Last-Event-ID")

    def replay() -> tuple[ProtocolEvent, ...]:
        try:
            return replay_after(
                record.events, cursor, allow_open=record.profile is not None
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    task = record.task
    if (
        not wait_ms
        or portal_scope(request) is None
        or record.profile is None
        or record.execution_mode != "live"
        or record.state not in {"accepted", "running"}
        or task is None
        or task.done()
    ):
        task = None
        await _reconcile_authority(record)
        await _hydrate_authority_record(record)

    events = replay()
    # The first replay can show progress immediately. A later bounded Ask
    # replay can deliver newly arrived progress together with the terminal event.
    if task is not None and (
        not events
        or (record.profile == "ask" and cursor is not None and not events[-1].terminal)
    ):
        # A reader timeout or disconnect must not cancel the execution.
        await asyncio.wait((task,), timeout=wait_ms / 1000)
        _check_retained_ledger(record)
        if task.done() and record.state in {"accepted", "running"}:
            await _reconcile_authority(record)
        await _hydrate_authority_record(record)
        events = replay()

    async def body():
        for event in events:
            yield f"id: {event.event_id}\nevent: {event.event}\ndata: {event.model_dump_json()}\n\n"

    return StreamingResponse(body(), media_type="text/event-stream")


@router.get(f"{_ROUTE_PREFIX}/runs/{{run_id}}/ask-stream")
async def stream_portal_ask(run_id: str, request: Request) -> StreamingResponse:
    """Deliver the existing Ask execution without initiating or cancelling work."""
    _require_runs()
    if not research_enabled(ASK_STREAM_FEATURE) or portal_scope(request) is None:
        raise HTTPException(404, "Direct Ask stream unavailable", headers=PRIVATE_CACHE)
    record = await _select_workspace_record(run_id, request)
    if record.profile != "ask" or (
        record.execution_mode != "live" and record.state != "completed"
    ):
        raise HTTPException(404, "Direct Ask stream unavailable", headers=PRIVATE_CACHE)
    if record.ask_stream is None:
        record.ask_stream = AskStream(run_id)
    stream = record.ask_stream

    async def body():
        cursor = 0
        showed_answer = False
        remote_wait_until = None
        while True:
            # Local worker events are ephemeral; the owner ledger still fences
            # delivery if another process cancels, deletes or expires the run.
            try:
                durable = _check_retained_ledger(record)
            except HTTPException:
                return

            events = stream.events[cursor:]
            cursor += len(events)
            for event in events:
                yield event
            if events:
                continue

            if not showed_answer and durable is not None and durable.ask_handoff:
                showed_answer = True
                yield encode_ask_event(
                    run_id,
                    "answer",
                    state="saving",
                    research_id=record.research_id,
                    presentation=json.loads(durable.ask_handoff)["presentation"],
                )

            if record.state == "completed":
                if record.artifact_authority is None:
                    return
                try:
                    presentation = (
                        await record.artifact_authority.read_portal_presentation(
                            _scope_uuid(record.scope_id), UUID(record.research_id)
                        )
                    )
                except StorageConflictError:
                    return
                if presentation is not None and str(presentation.run_id) == run_id:
                    yield encode_ask_event(
                        run_id,
                        "saved" if showed_answer else "answer",
                        state="saved",
                        research_id=record.research_id,
                        presentation=presentation.model_dump(mode="json"),
                    )
                return
            if record.state in {"failed", "cancelled"}:
                if record.state == "failed" and record.ask_unsaved_draft is not None:
                    yield encode_ask_event(
                        run_id,
                        "answer",
                        state="unsaved",
                        research_id=record.research_id,
                        presentation=record.ask_unsaved_draft.model_dump(mode="json"),
                    )
                yield encode_ask_event(
                    run_id, "terminal", state=record.state, error=record.error
                )
                return

            worker = record.task
            if worker is None or worker.done():
                if showed_answer:
                    if remote_wait_until is None:
                        remote_wait_until = perf_counter() + 15
                    if perf_counter() < remote_wait_until:
                        await asyncio.sleep(0.25)
                        continue
                # A remote or interrupted worker may have a durable projection
                # later. Let the existing workspace/replay contract recover it.
                return
            if not await stream.wait(worker):
                yield ": keepalive\n\n"

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={**PRIVATE_CACHE, "X-Accel-Buffering": "no"},
    )


@router.post(f"{_ROUTE_PREFIX}/runs/{{run_id}}/cancel", status_code=202)
async def cancel_experimental_research_run(
    run_id: str, request: Request
) -> dict[str, Any]:
    """Request cancellation and return the current authoritative projection."""
    _require_runs()
    record = _find_run(run_id, request)
    async with record.lock, _execution_lock(record):
        if record.state in {"completed", "failed", "cancelled"}:
            return _record_projection(record)
        if record.execution_mode == "live" and record.artifact_authority is not None:
            retained = await record.artifact_authority.find_run(
                _scope_uuid(record.scope_id), UUID(record.run_id)
            )
            if retained is not None:
                # Publication acquired the same lock first. It is committed,
                # so cancellation cannot retrospectively claim it was stopped.
                await _reconcile_authority_locked(record)
                return {
                    **_record_projection(record),
                    "state": "completed",
                    "execution_outcome": "completed",
                    "result": _retained_artifact_result(retained),
                }
        if record.durable_ledger is not None:
            terminal_event = _build_event(record, "cancelled", "cancelled")
            terminal_payload = {
                "research_id": record.research_id,
                "events": [
                    event.model_dump(mode="json")
                    for event in (*record.events, terminal_event)
                ],
            }
            durable = record.durable_ledger.cancel(
                record.run_id, terminal_payload=terminal_payload
            )
            if durable.state in {"completed", "failed", "deleted"}:
                recovered = _restore_durable_record(durable)
                record.state = recovered.state
                record.result = recovered.result
                record.events = recovered.events
                record.durable_manifest = recovered.durable_manifest
                record.durable_artifacts = recovered.durable_artifacts
                return _record_projection(record)
            record.state = "cancelled"
            record.events.append(terminal_event)
            if record.task is not None and not record.task.done():
                record.task.cancel()
            return _record_projection(record)
        if record.state == "accepted":
            record.state = "cancelled"
            _event(record, "cancelled", "cancelled")
            if record.task is not None and not record.task.done():
                record.task.cancel()
            return _record_projection(record)
        record.state = "cancel_requested"
        _event(record, "progress", "cancel_requested", stage="cancellation")
        if record.task is not None and not record.task.done():
            record.task.cancel()
    return _record_projection(record)


def _durable_read_records(request: Request) -> list[_RunRecord]:
    """Hydrate retained durable records for opaque artifact URLs."""
    if not _durable_enabled():
        return []
    scope = _scope_id(request)
    records: list[_RunRecord] = []
    for ledger in _visible_ledgers(request):
        for durable in ledger.retained():
            if durable.scope_id != scope:
                continue
            try:
                record = _restore_durable_record(durable)
            except DurableResearchError as exc:
                raise HTTPException(
                    status_code=503, detail="Durable research projection unavailable"
                ) from exc
            record.durable_ledger = ledger
            if _artifact_authority_enabled():
                record.artifact_authority = _artifact_authority(request)
            _RUNS.setdefault(record.run_id, record)
            records.append(_RUNS[record.run_id])
    return records


@router.get(f"{_ROUTE_PREFIX}/artifact-sets/{{artifact_set_id}}")
async def get_experimental_artifact_set(
    artifact_set_id: str, request: Request
) -> dict[str, Any]:
    """Return the exact audited manifest for a completed fixture run."""
    _require_runs()
    scope = _scope_id(request)
    records = list(_RUNS.values())
    records.extend(_durable_read_records(request))
    for record in records:
        if record.scope_id != scope or (
            record.journey is None
            and record.durable_manifest is None
            and record.authority_set_digest is None
        ):
            continue
        expected_set = (record.result or {}).get("artifact_set_id") or str(
            uuid5(NAMESPACE_URL, f"groktocrawl-x:artifact-set:{record.run_id}")
        )
        if expected_set != artifact_set_id:
            continue
        _check_retained_ledger(record)
        if record.deleted:
            raise HTTPException(status_code=410, detail="Artifact set deleted")
        if (
            record.artifact_authority is not None
            and record.authority_set_digest is not None
        ):
            try:
                retained = await record.artifact_authority.read(
                    _scope_uuid(record.scope_id), UUID(record.research_id)
                )
            except StorageConflictError as exc:
                raise HTTPException(
                    status_code=getattr(exc, "status_code", 503),
                    detail="Artifact authority unavailable",
                ) from exc
            if retained.set_digest != record.authority_set_digest:
                raise HTTPException(
                    status_code=503, detail="Artifact integrity unavailable"
                )
            if str(retained.artifact_set_id) != artifact_set_id:
                continue
            manifest_bytes = retained.manifest
        elif record.journey is not None:
            manifest_bytes = record.journey.manifest_bytes
        else:
            if (
                record.result is None
                or record.result.get("artifact_set_id") != artifact_set_id
            ):
                continue
            durable_manifest = record.durable_manifest
            if durable_manifest is None:
                continue
            manifest_bytes = durable_manifest
        manifest_payload = json.loads(manifest_bytes)
        if manifest_payload.get("artifact_set_id") != artifact_set_id:
            continue
        return manifest_payload
    if _artifact_authority_enabled():
        authority = _artifact_authority(request)
        try:
            retained = await authority.lookup(
                _scope_uuid(scope), artifact_set=UUID(artifact_set_id)
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=getattr(exc, "status_code", 404),
                detail="Retained artifact set unavailable",
            ) from exc
        _catalog_record(retained, scope, authority)
        return json.loads(retained.manifest)
    raise HTTPException(status_code=404, detail="Artifact set not found")


@router.get(f"{_ROUTE_PREFIX}/artifacts/{{artifact_id}}")
async def get_experimental_artifact(artifact_id: str, request: Request) -> Response:
    """Return exact retained fixture bytes after scope and digest checks."""
    _require_runs()
    scope = _scope_id(request)
    records = list(_RUNS.values())
    records.extend(_durable_read_records(request))
    for record in records:
        if record.scope_id != scope:
            continue
        expected_set = (record.result or {}).get("artifact_set_id") or str(
            uuid5(NAMESPACE_URL, f"groktocrawl-x:artifact-set:{record.run_id}")
        )
        known_ids = {
            url.rsplit("/", 1)[-1]
            for url in (record.result or {}).get("artifacts", {}).values()
        }
        if record.journey is not None:
            known_ids.update(
                report.artifact.artifact_id for report in record.journey.reports
            )
        known_ids.update(record.durable_artifacts)
        known_ids.update(
            f"{expected_set}-{layer}" for layer in ("summary", "analysis", "dossier")
        )
        if artifact_id not in known_ids:
            continue
        _check_retained_ledger(record)
        if record.deleted:
            raise HTTPException(status_code=410, detail="Artifact deleted")
        if (
            record.artifact_authority is not None
            and record.authority_set_digest is not None
        ):
            try:
                retained = await record.artifact_authority.read(
                    _scope_uuid(record.scope_id), UUID(record.research_id)
                )
            except StorageConflictError as exc:
                raise HTTPException(
                    status_code=getattr(exc, "status_code", 503),
                    detail="Artifact authority unavailable",
                ) from exc
            if retained.set_digest != record.authority_set_digest:
                raise HTTPException(
                    status_code=503, detail="Artifact integrity unavailable"
                )
            reports = {
                item.artifact_id: (item.body, item.content_digest)
                for item in retained.artifacts
            }
        elif record.journey is not None:
            reports = {
                report.artifact.artifact_id: (
                    report.body,
                    report.artifact.content_digest,
                )
                for report in record.journey.reports
            }
        else:
            reports = record.durable_artifacts
        artifact = reports.get(artifact_id)
        if artifact is not None:
            body, content_digest = artifact
            if hashlib.sha256(body).hexdigest() != content_digest:
                raise HTTPException(
                    status_code=503, detail="Artifact integrity unavailable"
                )
            return Response(body, media_type="text/markdown")
    if _artifact_authority_enabled():
        authority = _artifact_authority(request)
        try:
            retained = await authority.lookup(
                _scope_uuid(scope), artifact_id=artifact_id
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=getattr(exc, "status_code", 404),
                detail="Retained artifact unavailable",
            ) from exc
        _catalog_record(retained, scope, authority)
        item = next(
            (item for item in retained.artifacts if item.artifact_id == artifact_id),
            None,
        )
        if item is not None:
            return Response(item.body, media_type="text/markdown")
    raise HTTPException(status_code=404, detail="Artifact not found")


@router.get(f"{_ROUTE_PREFIX}/research/{{research_id}}/evidence/{{snapshot_id}}")
async def get_experimental_evidence(
    research_id: str, snapshot_id: str, request: Request
) -> dict[str, Any]:
    """Return exact scoped evidence with its recorded acquisition provenance."""
    _require_runs()
    await _require_bundled_owner(request)
    scope = _scope_id(request)
    for record in _RUNS.values():
        if record.scope_id != scope or record.research_id != research_id:
            continue
        _check_retained_ledger(record)
        if record.artifact_authority is not None:
            await _workspace_lifetime(record)
        if record.deleted:
            raise HTTPException(status_code=410, detail="Research evidence deleted")
        if record.journey is None:
            continue
        for source in record.journey.sources:
            if source.reference.snapshot_id == snapshot_id:
                return {
                    "research_id": research_id,
                    "snapshot_id": snapshot_id,
                    "media_type": source.media_type,
                    "body": source.body.decode("utf-8"),
                    "content_digest": hashlib.sha256(source.body).hexdigest(),
                    **_evidence_provenance(
                        record.journey.knowledge_bytes, snapshot_id, source.body
                    ),
                }
    for record in _durable_read_records(request):
        if record.research_id != research_id or record.scope_id != scope:
            continue
        _check_retained_ledger(record)
        if record.artifact_authority is not None:
            await _workspace_lifetime(record)
        if record.deleted:
            raise HTTPException(status_code=410, detail="Research evidence deleted")
        if record.artifact_authority is None:
            material = record.durable_evidence.get(snapshot_id)
            if material is None:
                continue
            body, media_type = material
            return {
                "research_id": research_id,
                "snapshot_id": snapshot_id,
                "media_type": media_type,
                "body": body.decode("utf-8"),
                "content_digest": hashlib.sha256(body).hexdigest(),
                **_evidence_provenance(record.durable_knowledge, snapshot_id, body),
            }
        try:
            body, media_type = await record.artifact_authority.read_evidence(
                _scope_uuid(scope), UUID(research_id), snapshot_id
            )
        except StorageConflictError as exc:
            raise HTTPException(status_code=404, detail="Evidence unavailable") from exc
        return {
            "research_id": research_id,
            "snapshot_id": snapshot_id,
            "media_type": media_type,
            "body": body.decode("utf-8"),
            "content_digest": hashlib.sha256(body).hexdigest(),
            **_evidence_provenance(
                await record.artifact_authority.read_knowledge(
                    _scope_uuid(scope), UUID(research_id)
                ),
                snapshot_id,
                body,
            ),
        }
    if _artifact_authority_enabled():
        authority = _artifact_authority(request)
        try:
            research = UUID(research_id)
            body, media_type = await authority.read_evidence(
                _scope_uuid(scope), research, snapshot_id
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=getattr(exc, "status_code", 404),
                detail="Retained evidence unavailable",
            ) from exc
        return {
            "research_id": research_id,
            "snapshot_id": snapshot_id,
            "media_type": media_type,
            "body": body.decode("utf-8"),
            "content_digest": hashlib.sha256(body).hexdigest(),
            **_evidence_provenance(
                await authority.read_knowledge(_scope_uuid(scope), research),
                snapshot_id,
                body,
            ),
        }
    raise HTTPException(status_code=404, detail="Evidence not found")


def _evidence_provenance(
    knowledge: bytes | None, snapshot_id: str, body: bytes
) -> dict[str, Any]:
    unknown = {"url": None, "retrieved_at": None, "origin_id": None, "lineage_id": None}
    if knowledge is None:
        return unknown
    snapshots = json.loads(knowledge).get("context", {}).get("snapshots", [])
    snapshot = next(
        (item for item in snapshots if item.get("snapshot_id") == snapshot_id), None
    )
    if (
        snapshot is None
        or snapshot.get("content_digest") != hashlib.sha256(body).hexdigest()
    ):
        raise HTTPException(
            status_code=503, detail="Evidence provenance integrity unavailable"
        )
    return {
        "url": snapshot.get("canonical_url"),
        **{
            key: snapshot.get(key)
            for key in ("retrieved_at", "origin_id", "lineage_id")
        },
    }


@router.delete(f"{_ROUTE_PREFIX}/research/{{research_id}}", status_code=202)
async def delete_experimental_research(
    research_id: str, request: Request
) -> dict[str, Any]:
    """Tombstone the process-local research root before physical cleanup."""
    _require_runs()
    scope = _scope_id(request)
    authority_deleted = False
    if _artifact_authority_enabled():
        authority = _artifact_authority(request)
        try:
            identity = UUID(research_id)
            known = any(
                record.scope_id == scope and record.research_id == research_id
                for record in _RUNS.values()
            )
            if not known and _durable_enabled():
                known = any(
                    run.scope_id == scope
                    and run.payload.get("research_id") == research_id
                    for ledger in _visible_ledgers(request)
                    for run in ledger.retained()
                )
            if not known:
                await authority.retention(
                    _scope_uuid(scope), identity
                )  # PostgreSQL-only roots, including expiry
            await authority.delete(_scope_uuid(scope), identity)
        except ValueError as exc:
            raise HTTPException(
                status_code=404, detail="Research root not found"
            ) from exc
        authority_deleted = True
    if _durable_enabled():
        for ledger in _visible_ledgers(request):
            for durable in ledger.retained():
                if (
                    durable.scope_id != scope
                    or durable.payload.get("research_id") != research_id
                ):
                    continue
                ledger.delete(
                    durable.run_id,
                    terminal_payload={"research_id": research_id, "deleted": True},
                )
                record = _RUNS.get(durable.run_id)
                if record is not None:
                    record.deleted = True
                return {"research_id": research_id, "state": "deleted"}
    for record in _RUNS.values():
        if record.scope_id == scope and record.research_id == research_id:
            record.deleted = True
            return {"research_id": research_id, "state": "deleted"}
    if authority_deleted:
        return {"research_id": research_id, "state": "deleted"}
    raise HTTPException(status_code=404, detail="Research root not found")


@router.post(f"{_ROUTE_PREFIX}/sessions/{{session_id}}/attachments", status_code=200)
async def attach_experimental_research_session(
    session_id: str, payload: AttachResearchSessionRequest, request: Request
) -> dict[str, Any]:
    """Attach a completed root with an expected-revision concurrency guard."""
    _require_runs()
    if len(session_id) > 200:
        raise HTTPException(status_code=400, detail="Session ID is too long")
    from ..followup import EvidenceChoice
    from ..research_sources import resolve_selected_sources
    from ..session_scope import authorize_session, request_scope
    from ..session_store import SessionStore
    from ._helpers import _get_redis_url
    from .documents import _document_lock

    store = SessionStore(redis_url=_get_redis_url(request))
    session = await authorize_session(store, session_id, request)
    if session.get("owner_scope") is None:
        raise HTTPException(422, "Create an owned session before attaching research")
    selected = await inspect_research_workspace(payload.run_id, request)
    if selected["state"] != "completed":
        raise HTTPException(409, "Research run is not completed")
    snapshots = list(
        dict.fromkeys(item["snapshot_id"] for item in selected["evidence"])
    )
    choices = [
        EvidenceChoice(
            kind="root",
            container_id=selected["research_id"],
            ref_id=snapshot,
            subject="Attached research source",
        )
        for snapshot in snapshots
    ]
    materials = await resolve_selected_sources(choices, request)
    refs = {}
    for choice, material in zip(choices, materials, strict=True):
        identity = f"{choice.container_id}:{choice.ref_id}"
        ref_id = "research_" + hashlib.sha256(identity.encode()).hexdigest()[:24]
        refs[ref_id] = {
            "source": "research",
            "research_source": choice.model_dump(),
            "snapshot_id": choice.ref_id,
            "content_digest": material["content_digest"],
            "url": material["url"],
            "title": choice.subject,
            "scraped_at": material["retrieved_at"],
        }
    if not refs:
        raise HTTPException(422, "Research has no retained source evidence")
    async with _document_lock(store, session_id, request):
        # Check the root again after obtaining the session lock. Reads and queries
        # also resolve the pointers, so deletion never leaves usable cached text.
        await resolve_selected_sources(choices, request)
        revision = await store.aattach_research(
            session_id,
            payload.run_id,
            payload.expected_revision,
            refs,
            request_scope(request),
        )
    if revision < 0:
        status = {-1: 409, -2: 404, -3: 409, -4: 422}[revision]
        raise HTTPException(
            status,
            "Session attachment conflict, unavailable session, or reference limit",
        )
    return {
        "session_id": session_id,
        "revision": revision,
        "run_id": payload.run_id,
        "research_id": selected["research_id"],
        "ref_ids": list(refs),
        "mode": "live_research_evidence",
    }


def _catalog_record(
    retained: RetainedArtifactSet, scope: str, authority: ArtifactAuthority
) -> _RunRecord:
    record = _RunRecord(
        run_id=str(retained.run_id),
        research_id=str(retained.research_id),
        scope_id=scope,
        objective="Retained completed research",
        request_digest="",
        profile="ask" if not retained.artifacts else None,
        state="completed",
        result=_retained_artifact_result(retained),
        artifact_authority=authority,
        authority_set_digest=retained.set_digest,
    )
    _RUNS[record.run_id] = record
    return record


async def _select_workspace_record(run_id: str, request: Request) -> _RunRecord:
    original_error = None
    try:
        return _find_run(run_id, request)
    except HTTPException as exc:
        if (
            not _artifact_authority_enabled()
            or exc.status_code not in {404, 410}
            or (exc.status_code == 410 and exc.detail != "Research run expired")
        ):
            raise
        original_error = exc
    authority = _artifact_authority(request)
    try:
        retained = await authority.lookup(
            _scope_uuid(_scope_id(request)), run=UUID(run_id)
        )
    except ValueError as exc:
        if (
            original_error is not None
            and original_error.status_code == 410
            and getattr(exc, "status_code", 404) == 404
        ):
            raise original_error from exc
        raise HTTPException(
            status_code=getattr(exc, "status_code", 404),
            detail="Retained root unavailable",
        ) from exc
    return _catalog_record(retained, _scope_id(request), authority)


async def _workspace_lifetime(record: _RunRecord) -> dict[str, Any]:
    if record.artifact_authority is not None and record.state == "completed":
        lifetime = await record.artifact_authority.retention(
            _scope_uuid(record.scope_id), UUID(record.research_id)
        )
        if lifetime["deleted"] or not lifetime["live"]:
            raise HTTPException(
                status_code=410, detail="Research root expired or deleted"
            )
        return {"authority": "postgres_artifact_authority", **lifetime}
    return {
        "authority": "valkey_retained"
        if record.durable_ledger is not None
        else "process_local",
        "expires_at": None,
        "reason": "Valkey retention enforced on read"
        if record.durable_ledger is not None
        else "fixture process lifetime only",
    }


def _portal_history_enabled(request: Request) -> bool:
    if portal_scope(request) is None or not research_enabled(
        PORTAL_PRESENTATION_FEATURE
    ):
        return False
    if not _artifact_authority_enabled() or not getattr(
        request.app.state, "portal_presentation_ready", False
    ):
        raise HTTPException(503, "Portal presentation storage unavailable")
    return True


@router.get(f"{_ROUTE_PREFIX}/workspace")
async def list_research_workspace(
    request: Request, offset: int = 0, limit: int = 50, run_offset: int = 0
) -> dict[str, Any]:
    """Browse caller-scoped retained runs; server records remain authoritative."""
    _require_runs()
    if (
        not 0 <= offset <= 100_000
        or not 0 <= run_offset <= 100_000
        or not 1 <= limit <= 100
    ):
        raise HTTPException(status_code=422, detail="Invalid workspace page")
    scope = _scope_id(request)
    portal_history = _portal_history_enabled(request)
    records = {record.run_id: record for record in _durable_read_records(request)}
    records.update(
        {record.run_id: record for record in _RUNS.values() if record.scope_id == scope}
    )
    live = []
    for record in records.values():
        try:
            _check_retained_ledger(record)
        except HTTPException as exc:
            if exc.status_code == 410:
                continue
            raise
        if _artifact_authority_enabled() and record.state == "completed":
            continue  # retained roots are paged independently from temporary execution records
        live.append(record)
    selected = sorted(
        live,
        key=lambda record: (
            -(record.admitted_at.timestamp() if record.admitted_at else 0)
            if portal_history
            else 0,
            record.run_id,
        ),
    )
    items = [
        {
            "run_id": record.run_id,
            "research_id": record.research_id,
            "objective": record.objective,
            "state": record.state,
            "url": f"{_ROUTE_PREFIX}/workspace/{record.run_id}",
            **(
                {"profile": record.profile, "admitted_at": record.admitted_at}
                if portal_history
                else {}
            ),
        }
        for record in selected[
            (run_offset if _artifact_authority_enabled() else offset) : (
                run_offset if _artifact_authority_enabled() else offset
            )
            + limit
        ]
    ]
    authority_next = None
    if _artifact_authority_enabled():
        authority = _artifact_authority(request)
        list_roots = (
            authority.list_portal_retained
            if portal_history
            else authority.list_retained
        )
        catalog = await list_roots(_scope_uuid(scope), limit=limit + 1, offset=offset)
        for root in catalog[:limit]:
            identity = str(root["run_id"])
            items.append(
                {
                    "run_id": identity,
                    "research_id": str(root["research_id"]),
                    "objective": root.get("objective") or "Retained completed research",
                    "state": "completed",
                    "revision": root["set_digest"],
                    "expires_at": root["expires_at"].isoformat(),
                    "url": f"{_ROUTE_PREFIX}/workspace/{identity}",
                    **(
                        {
                            "profile": root["profile"],
                            "admitted_at": root["admitted_at"]
                            .astimezone(UTC)
                            .isoformat()
                            if root["admitted_at"] is not None
                            else None,
                            "completed_at": root["committed_at"]
                            .astimezone(UTC)
                            .isoformat(),
                            "expires_at": root["expires_at"]
                            .astimezone(UTC)
                            .isoformat(),
                        }
                        if portal_history
                        else {}
                    ),
                }
            )
        authority_next = offset + limit if len(catalog) > limit else None
    return {
        "items": items,
        "offset": offset,
        "next_offset": authority_next
        if _artifact_authority_enabled()
        else (offset + limit if offset + limit < len(selected) else None),
        "next_run_offset": run_offset + limit
        if _artifact_authority_enabled() and run_offset + limit < len(selected)
        else None,
        "page_bound": "up to limit retained roots plus limit execution records",
        "capabilities": capability_document(),
        "ordering": "recent first per authority; independent offsets, not a snapshot"
        if portal_history
        else "run_id per authority; independent offsets, not a snapshot",
    }


@router.get(f"{_ROUTE_PREFIX}/workspace/{{run_id}}")
async def inspect_research_workspace(
    run_id: str, request: Request, expected_revision: str | None = None
) -> dict[str, Any]:
    """Inspect an independent root and explicitly named continuation actions."""
    _require_runs()
    record = await _select_workspace_record(run_id, request)
    await _reconcile_authority(record)
    lifetime = await _workspace_lifetime(record)
    await _hydrate_authority_record(record)
    revision = record.authority_set_digest
    if revision is None and record.journey is not None:
        revision = hashlib.sha256(record.journey.manifest_bytes).hexdigest()
    if revision is None and record.durable_manifest is not None:
        revision = hashlib.sha256(record.durable_manifest).hexdigest()
    if expected_revision is not None and expected_revision != revision:
        raise HTTPException(status_code=409, detail="Research revision conflict")
    presentation = None
    if (
        _portal_history_enabled(request)
        and record.state == "completed"
        and record.artifact_authority is not None
    ):
        try:
            presentation = await record.artifact_authority.read_portal_presentation(
                _scope_uuid(record.scope_id), UUID(record.research_id)
            )
            if record.profile is not None and presentation is None:
                raise StorageConflictError("completed portal run has no presentation")
        except StorageConflictError as exc:
            raise HTTPException(
                getattr(exc, "status_code", 503), "Portal presentation unavailable"
            ) from exc
    result = record.result or {}
    actions: dict[str, Any] = {
        "inspect": {"method": "GET", "url": f"{_ROUTE_PREFIX}/workspace/{run_id}"},
        "delete": {
            "method": "DELETE",
            "url": f"{_ROUTE_PREFIX}/research/{record.research_id}",
        },
    }
    manifest = None
    evidence_links = []
    knowledge_bytes = (
        record.journey.knowledge_bytes
        if record.journey is not None
        else record.durable_knowledge
    )
    if (
        knowledge_bytes is None
        and record.artifact_authority is not None
        and record.state == "completed"
    ):
        try:
            knowledge_bytes = await record.artifact_authority.read_knowledge(
                _scope_uuid(record.scope_id), UUID(record.research_id)
            )
        except StorageConflictError:
            knowledge_bytes = None
    if knowledge_bytes is not None:
        knowledge = json.loads(knowledge_bytes)
        context = knowledge.get("context", knowledge)
        record.objective = context.get("objective", record.objective)
        snapshots = {
            snapshot["snapshot_id"]: snapshot
            for snapshot in context.get("snapshots", [])
        }
        for evidence in context.get("evidence", []):
            evidence_links.append(
                {
                    "evidence_id": evidence["evidence_id"],
                    "snapshot_id": evidence["snapshot_id"],
                    "start": evidence["start"],
                    "end": evidence["end"],
                    "quote_digest": evidence["quote_digest"],
                    "source": snapshots.get(evidence["snapshot_id"]),
                    "url": f"{_ROUTE_PREFIX}/research/{record.research_id}/evidence/{evidence['snapshot_id']}",
                }
            )
    if record.state == "completed" and result.get("artifact_set_id"):
        manifest = await get_experimental_artifact_set(
            result["artifact_set_id"], request
        )
        actions["manifest"] = {
            "method": "GET",
            "url": f"{_ROUTE_PREFIX}/artifact-sets/{result['artifact_set_id']}",
        }
        for layer, url in result.get("artifacts", {}).items():
            actions[f"render_{layer}"] = {"method": "GET", "url": url, "audited": True}
            actions[f"export_{layer}"] = {
                "method": "GET",
                "url": url,
                "media_type": "text/markdown",
            }
        if presentation is not None and presentation.profile == "ask":
            evidence_links = [
                {
                    "snapshot_id": source.snapshot_id,
                    "source": source.model_dump(mode="json"),
                    "url": f"{_ROUTE_PREFIX}/research/{record.research_id}/evidence/{source.snapshot_id}",
                }
                for source in presentation.sources
                if source.snapshot_id is not None
            ]
        if portal_scope(request) is None:
            actions["followup_preview"] = {
                "method": "POST",
                "url": "/v2/followup/preview",
                "requires_explicit_selection": True,
                "executes": False,
                "available": importlib.util.find_spec("agent.routes.followup")
                is not None,
            }
            actions["attach"] = {
                "method": "POST",
                "url_template": f"{_ROUTE_PREFIX}/sessions/{{session_id}}/attachments",
                "available": importlib.util.find_spec("agent.session_scope")
                is not None,
                "mode": "live_research_evidence",
                "body": {
                    "run_id": run_id,
                    "expected_revision": "required session revision",
                },
            }
    elif record.state in {"accepted", "running", "cancel_requested"}:
        actions["cancel"] = {
            "method": "POST",
            "url": f"{_ROUTE_PREFIX}/runs/{run_id}/cancel",
        }
    return {
        **_record_projection(record),
        "status_url": f"{_ROUTE_PREFIX}/workspace/{run_id}",
        "execution_history_available": record.durable_ledger is not None
        or record.journey is not None,
        "events_url": f"{_ROUTE_PREFIX}/runs/{run_id}/events"
        if record.durable_ledger is not None or record.journey is not None
        else None,
        "objective": record.objective,
        **(
            {
                "presentation": presentation.model_dump(mode="json")
                if presentation
                else None
            }
            if portal_scope(request)
            else {}
        ),
        "document_context": {
            "mode": "explicit_session_attachment",
            "available": portal_scope(request) is None
            and importlib.util.find_spec("agent.routes.documents") is not None,
            "research_attachment_mode": "live_research_evidence; resolved and authorized on each use",
            "list_url_template": "/v2/session/{session_id}/documents",
            "query_url_template": "/v2/session/{session_id}/step",
        },
        "revision": revision,
        "manifest": manifest,
        "evidence": evidence_links,
        "actions": actions,
        "capabilities": capability_document(),
        "lifetime": lifetime,
        "evidence_recovery": "postgres_artifact_authority"
        if record.artifact_authority is not None
        else "valkey_retained"
        if record.durable_evidence
        or (record.durable_ledger is not None and record.journey is not None)
        else "process_local"
        if record.journey is not None
        else "unavailable",
    }


class WorkspaceActionRequest(BaseModel):
    """An explicit operation on one selected immutable retained revision."""

    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "render",
        "export",
        "request_evidence",
        "attach",
        "cancel",
        "delete",
        "documents",
        "document_evidence",
        "followup_preview",
    ]
    expected_revision: str | None = Field(default=None, max_length=200)
    wording: str | None = Field(default=None, min_length=1, max_length=4000)
    selected: list[dict[str, str]] = Field(default_factory=list, max_length=8)
    ref_id: str | None = Field(default=None, min_length=1, max_length=200)
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=1)
    layer: Literal["summary", "analysis", "dossier"] = "summary"
    snapshot_id: str | None = Field(default=None, min_length=1, max_length=200)
    session_id: str | None = Field(default=None, min_length=1, max_length=200)
    expected_session_revision: int | None = Field(default=None, strict=True, ge=0)


@router.post(f"{_ROUTE_PREFIX}/workspace/{{run_id}}/actions")
async def resume_workspace_action(
    run_id: str, payload: WorkspaceActionRequest, request: Request
) -> Any:
    """Resume a named operation without replaying research or injecting history."""
    if portal_scope(request) and payload.action in {
        "attach",
        "documents",
        "document_evidence",
        "followup_preview",
    }:
        raise HTTPException(404, "Workspace action unavailable for portal owners")
    selected = await inspect_research_workspace(
        run_id, request, payload.expected_revision
    )
    if selected["revision"] is not None and payload.expected_revision is None:
        raise HTTPException(
            status_code=409, detail="Expected research revision is required"
        )
    if payload.action == "delete":
        return await delete_experimental_research(selected["research_id"], request)
    if payload.action == "cancel":
        if "cancel" not in selected["actions"]:
            raise HTTPException(status_code=409, detail="Research run is terminal")
        return await cancel_experimental_research_run(run_id, request)
    if payload.action == "followup_preview":
        if importlib.util.find_spec("agent.routes.followup") is None:
            raise HTTPException(
                status_code=503, detail="Follow-up preview capability unavailable"
            )
        from ..followup import FollowupRequest
        from .followup import preview_followup

        if payload.wording is None:
            raise HTTPException(status_code=422, detail="Explicit wording is required")
        try:
            body = FollowupRequest.model_validate(
                {"wording": payload.wording, "selected": payload.selected}
            )
        except ValidationError as exc:
            raise HTTPException(
                status_code=422, detail="Invalid explicit follow-up selection"
            ) from exc
        return await preview_followup(request, body)
    if payload.action in {"documents", "document_evidence", "attach"}:
        if importlib.util.find_spec("agent.session_scope") is None or (
            payload.action != "attach"
            and importlib.util.find_spec("agent.routes.documents") is None
        ):
            raise HTTPException(
                status_code=503, detail="Owned session capability unavailable"
            )
        if payload.session_id is None:
            raise HTTPException(status_code=422, detail="Explicit session is required")
        from ..session_scope import authorize_session
        from ..session_store import SessionStore
        from ._helpers import _get_redis_url

        await authorize_session(
            SessionStore(redis_url=_get_redis_url(request)), payload.session_id, request
        )
        if payload.action == "documents":
            from .documents import list_session_documents

            return await list_session_documents(payload.session_id, request)
        if payload.action == "document_evidence":
            from .documents import read_session_document

            if payload.ref_id is None:
                raise HTTPException(
                    status_code=422, detail="Explicit document reference is required"
                )
            return await read_session_document(
                payload.session_id, payload.ref_id, request, payload.start, payload.end
            )
    if payload.action == "attach":
        if payload.session_id is None or payload.expected_session_revision is None:
            raise HTTPException(
                status_code=422, detail="Session and expected revision are required"
            )
        return await attach_experimental_research_session(
            payload.session_id,
            AttachResearchSessionRequest(
                run_id=run_id, expected_revision=payload.expected_session_revision
            ),
            request,
        )
    if payload.action == "request_evidence":
        if payload.snapshot_id is None or not any(
            item["snapshot_id"] == payload.snapshot_id for item in selected["evidence"]
        ):
            raise HTTPException(status_code=404, detail="Selected citation not found")
        return await get_experimental_evidence(
            selected["research_id"], payload.snapshot_id, request
        )
    result = selected.get("result") or {}
    artifact_url = result.get("artifacts", {}).get(payload.layer)
    if artifact_url is None:
        raise HTTPException(status_code=409, detail="Rendered artifact unavailable")
    response = await get_experimental_artifact(artifact_url.rsplit("/", 1)[-1], request)
    artifact_body = bytes(response.body)
    return {
        "run_id": run_id,
        "research_id": selected["research_id"],
        "revision": selected["revision"],
        "layer": payload.layer,
        "media_type": "text/markdown",
        "markdown": artifact_body.decode("utf-8"),
        "content_digest": hashlib.sha256(artifact_body).hexdigest(),
        "bytes": len(artifact_body),
        "audited": True,
    }
