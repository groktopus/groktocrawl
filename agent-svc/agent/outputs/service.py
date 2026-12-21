"""Destination routing, background submission and producer capture."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import time
from collections.abc import Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urldefrag
from uuid import uuid4

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette._utils import get_route_path
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from ..metrics import METRICS
from .adapters import Document
from .config import Destination, DownloadSettings, load_configuration
from .queue import Entry, OutputQueue

logger = logging.getLogger(__name__)
_SUBMISSION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_WORKLOAD_PATHS = {
    "/v2/scrape",
    "/v2/batch/scrape",
    "/v2/crawl",
    "/v2/answer",
    "/v2/agent",
    "/experimental/research/v1/runs",
}


@dataclass(frozen=True)
class Routing:
    names: tuple[str, ...]
    schedule: str | None = None


_active: ContextVar[tuple[OutputService, Routing] | None] = ContextVar(
    "output_destinations", default=None
)
_automatic_source_capture: ContextVar[bool] = ContextVar(
    "automatic_output_source_capture", default=True
)


def _count(name: str, state: str) -> None:
    METRICS.counter(
        "output_delivery_total",
        "Output handoffs by destination and outcome",
        ["destination", "state"],
    ).inc({"destination": name, "state": state})


class OutputService:
    def __init__(
        self, redis_url: str, raw_config: str, *, bundled_archive: bool = False
    ) -> None:
        self.config, self.destinations = load_configuration(raw_config)
        download = self.config.artifact_destination
        if (
            bundled_archive
            and "artifact_destination" not in self.config.model_fields_set
        ):
            download = DownloadSettings(
                name="groktocrawl-private-archive",
                type="private_download",
                directory="/var/lib/groktocrawl/archives",
            )
        self.artifact_destination = download.adapter() if download else None
        self.redis: Redis = Redis.from_url(
            redis_url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2
        )
        self.queue = OutputQueue(
            self.redis, self.config.max_queue_bytes, self.config.max_age_seconds
        )
        self.defaults = Routing(tuple(self.config.default_destinations))

    @contextlib.contextmanager
    def bind(self, routing: Routing | None = None) -> Iterator[None]:
        token = _active.set((self, routing or self.defaults))
        try:
            yield
        finally:
            _active.reset(token)

    def restore(self, snapshot: dict[str, Any] | None) -> Routing:
        if snapshot is None:
            # Work admitted when export was disabled has no consent to inherit
            # a destination added before restart.
            return Routing(())
        return Routing(
            tuple(
                name
                for name, revision in snapshot["destinations"].items()
                if name in self.destinations
                and self.destinations[name].revision == revision
            ),
            snapshot.get("schedule"),
        )

    def targets(self, routing: Routing, kind: str) -> list[Destination]:
        selected = [
            self.destinations[name]
            for name in routing.names
            if name in self.destinations
        ]
        if kind == "source":
            return [item for item in selected if item.content.sources]
        if kind == "synthesis":
            return [item for item in selected if item.content.synthesis]
        raise ValueError("unsupported text output kind")

    async def enqueue(self, document: Document, targets: Sequence[Destination]) -> None:
        await asyncio.gather(*(self._admit(document, target) for target in targets))

    async def _admit(self, document: Document, target: Destination) -> None:
        try:
            async with asyncio.timeout(self.config.admission_timeout_seconds):
                state = await self.queue.admit(
                    target.name, Entry(document, target.revision, time.time())
                )
        except (TimeoutError, RedisError):
            _count(target.name, "admission_unknown")
            return
        _count(target.name, state)

    async def run(self, shutdown: asyncio.Event) -> None:
        async with httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=self.config.submission_timeout_seconds,
        ) as client:
            await asyncio.gather(
                *(
                    self._run_destination(client, target, shutdown)
                    for target in self.destinations.values()
                )
            )

    async def _run_destination(
        self, client: httpx.AsyncClient, target: Destination, shutdown: asyncio.Event
    ) -> None:
        while not shutdown.is_set():
            try:
                worked = await self.drain_one(client, target)
            except RedisError:
                _count(target.name, "queue_unavailable")
                worked = False
            if not worked:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(shutdown.wait(), timeout=0.5)

    async def drain_one(self, client: httpx.AsyncClient, target: Destination) -> bool:
        now = time.time()
        timeout = self.config.submission_timeout_seconds
        claim = await self.queue.claim(target.name, now, now + timeout + 5, uuid4().hex)
        if claim is None:
            return False
        entry = claim.entry
        retry = None
        retry_at = 0.0
        if claim.interrupted:
            outcome = "unconfirmed"
        elif entry.revision != target.revision:
            outcome = "failed"
        elif now - entry.created_at >= self.config.max_age_seconds:
            outcome = "failed"
        else:
            try:
                async with asyncio.timeout(timeout):
                    outcome = await target.adapter.submit(client, entry.document)
            except TimeoutError:
                outcome = "unconfirmed"
            except Exception:
                # Plugins cannot strand deliveries or leak upstream error bodies.
                logger.error("Output adapter raised for destination %s", target.name)
                outcome = "unconfirmed"
            if outcome == "retryable":
                attempts = entry.attempts + 1
                retry_at = time.time() + 2**attempts
                if (
                    attempts < self.config.max_attempts
                    and retry_at < entry.created_at + self.config.max_age_seconds
                ):
                    retry = replace(entry, attempts=attempts)
                    outcome = "retrying"
                else:
                    outcome = "failed"
        if await self.queue.settle(target.name, claim, retry, retry_at):
            _count(target.name, outcome)
        return True


class OutputRoutingMiddleware:
    """Resolve routing at ingress and propagate it through streaming and jobs."""

    def __init__(self, app: ASGIApp, service: OutputService) -> None:
        self.app = app
        self.service = service

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            request = Request(scope)
            if (
                request.method == "POST"
                and get_route_path(scope).rstrip("/") in _WORKLOAD_PATHS
            ):
                routing = self._routing(request)
                if isinstance(routing, Response):
                    await routing(scope, receive, send)
                    return
                with self.service.bind(routing):
                    await self.app(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _routing(self, request: Request) -> Routing | Response:
        names = request.headers.get("X-GroktoCrawl-Output-Destinations")
        schedule = request.headers.get("X-GroktoCrawl-Output-Schedule")
        if names is None and schedule is None:
            return self.service.defaults
        operator_key = os.environ.get("GROKTOCRAWL_OUTPUT_OPERATOR_KEY", "")
        supplied_key = request.headers.get("X-GroktoCrawl-Output-Key", "")
        if not operator_key or not hmac.compare_digest(
            supplied_key.encode(), operator_key.encode()
        ):
            return JSONResponse(
                {"error": "Output routing requires operator authorization"}, 403
            )
        if schedule is not None and not _SUBMISSION_NAME.fullmatch(schedule):
            return JSONResponse({"error": "Invalid output schedule name"}, 422)
        selected = (
            (tuple(name.strip() for name in names.split(",")) if names else ())
            if names is not None
            else self.service.defaults.names
        )
        if (
            len(set(selected)) != len(selected)
            or not set(selected) <= self.service.destinations.keys()
        ):
            return JSONResponse(
                {"error": "Duplicate or unknown output destination"}, 422
            )
        return Routing(selected, schedule)


def routing_snapshot() -> dict[str, Any] | None:
    active = _active.get()
    if active is None:
        return None
    service, routing = active
    return {
        "destinations": {
            name: service.destinations[name].revision for name in routing.names
        },
        "schedule": routing.schedule,
    }


def captures_sources() -> bool:
    active = _active.get()
    return bool(
        _automatic_source_capture.get()
        and active
        and active[0].targets(active[1], "source")
    )


@contextlib.contextmanager
def defer_source_capture() -> Iterator[None]:
    """Let a stricter producer capture only after its own validation."""
    token = _automatic_source_capture.set(False)
    try:
        yield
    finally:
        _automatic_source_capture.reset(token)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def capture_page(
    url: str, body: str, *, title: str = "", captured_at: str | None = None
) -> None:
    active = _active.get()
    if active is None or not body.strip():
        return
    service, routing = active
    targets = service.targets(routing, "source")
    if not targets:
        return
    source = urldefrag(url).url
    digest = _digest(body)
    identity = _digest(json.dumps([source, digest]))
    timestamp = captured_at or datetime.now(UTC).isoformat()
    metadata = f"Source: {source}\nContent SHA-256: {digest}\nCaptured: {timestamp}"
    if title:
        metadata += f"\nTitle: {title}"
    await service.enqueue(
        Document(identity, "source", f"{metadata}\n\n{body}"), targets
    )


async def capture_synthesis(
    result: dict[str, Any],
    *,
    publication_id: str | None = None,
    run_id: str | None = None,
) -> None:
    active = _active.get()
    if active is None:
        return
    service, routing = active
    targets = service.targets(routing, "synthesis")
    if not targets:
        return
    body = result.get("answer", result.get("result"))
    if not isinstance(body, str) or not body.strip():
        return
    # The legacy API completes normally with a diagnostic string when
    # acquisition found no evidence. That response is not a synthesis.
    if result.get("sources") == [] or (
        "answer" in result and result.get("citations") == []
    ):
        return
    reference = publication_id or uuid4().hex
    # Keep metadata stable for a queued submission, and give each run a distinct
    # document even when its synthesis text matches another run.
    metadata = f"Run: {run_id or reference}\nPublished: {datetime.now(UTC).isoformat()}"
    if routing.schedule:
        metadata += f"\nSchedule: {routing.schedule}"
    citations = (
        result.get("citations")
        or result.get("source_details")
        or result.get("sources_compact")
        or result.get("sources")
        or []
    )
    await service.enqueue(
        Document(
            reference,
            "synthesis",
            f"{metadata}\n\n{body}\n\nSources: {json.dumps(citations, ensure_ascii=False)}",
        ),
        targets,
    )
