"""Isolated durable Ask policy. Server-owned adapters dispatch once per operation."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NoReturn

import httpx

from ..barrier_guard import is_barrier_flagged, is_block_flagged
from ..exceptions import (
    ContextLimitError,
    OutputTruncatedError,
    ProviderFilteredOutputError,
    ProviderOutputError,
    ProviderRefusalError,
    RetryableRateLimitError,
)
from ..models import CitationStyle
from ..research.citation_recovery import stream_cited_answer
from ..research.citations import _build_answer_user_prompt
from ..research.discovery import _build_answer_context, _dedupe_urls
from ..research.evidence import DEFAULT_EVIDENCE_CHARS, run_evidence_builder_async
from ..research.prompts import ANSWER_SYSTEM_PROMPT
from ..research.scoring import _is_video_platform_url
from ..research.sources import SourceArtifact
from .durable_research import (
    MAX_OPERATION_RECEIPT_BYTES,
    DurableResearchLedger,
    OutcomeUnknownError,
)
from .live_policy import LEGACY_QUICK_ASK_POLICY, QUICK_ASK_POLICY
from .source_scope import SourceScope

# The incumbent retains five sources and requests twice that many candidates
# to cover misses. Acquisition falls back at most once for each candidate.
ASK_SOURCES = 5
ASK_CANDIDATES = 2 * ASK_SOURCES
# Normal synthesis, a citation correction, a concise output-limit retry,
# one evidence reduction and one synthesis retry after the reduction.
ASK_MODEL_CALLS = 5

Payload = dict[str, Any]
Dispatch = Callable[..., Awaitable[Payload]]


class QuickAskBudgetError(ProviderOutputError):
    error_code = "QUICK_ASK_BUDGET"
    detail = "Ask exceeded its recorded execution budget"


@dataclass(frozen=True)
class QuickAskAdapters:
    """Trusted single-dispatch adapters.

    Search returns rows or an explicit known failure. Scrape returns one known
    result envelope. Model returns one fully received and parsed completion
    envelope (content or a sanitized known failure). For stream requests the
    transport must establish completion before returning content. Raise if
    dispatch is interrupted or the response cannot establish a known outcome.
    No adapter may retry or dispatch a second request behind this interface.
    """

    search: Dispatch
    scrape: Dispatch
    model: Dispatch


class _SiblingDispatchError(OutcomeUnknownError):
    """Dispatch stopped because a peer already failed."""


@dataclass
class QuickAskRecorder:
    ledger: DurableResearchLedger
    run_id: str
    owner_id: str
    generation: int
    _failed: bool = False
    policy: str = QUICK_ASK_POLICY
    failed_operation: str | None = None
    unconfirmed: int = 0
    skipped: int = 0
    captured: int = 0
    browser_exclusions: int = 0
    stop_refill: bool = False
    optional: asyncio.Event = field(default_factory=asyncio.Event)

    async def _browser(self, dispatch: Dispatch, request: Payload) -> Payload:
        # Give an already-running fifth source a short chance to finish.
        # Cancellation of this worker must still reach the ledger as unknown.
        task = asyncio.ensure_future(dispatch(**request))
        ready = asyncio.create_task(self.optional.wait())
        try:
            await asyncio.wait((task, ready), return_when=asyncio.FIRST_COMPLETED)
            if not task.done():
                await asyncio.wait((task,), timeout=0.25)
            if not task.done():
                raise TimeoutError("Optional browser capture still outstanding")
            return task.result()
        finally:
            task.cancel()
            ready.cancel()
            await asyncio.gather(task, ready, return_exceptions=True)

    async def perform(
        self, identity: str, request: Payload, dispatch: Dispatch
    ) -> Payload:
        if self._failed:
            raise _SiblingDispatchError("a prior Ask dispatch has an unknown outcome")
        digest = hashlib.sha256(
            json.dumps(
                [self.policy, request],
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        capture = self.policy == QUICK_ASK_POLICY and identity.startswith("ask:scrape:")
        step = (self.run_id, self.owner_id, self.generation, identity, digest)
        try:
            browser = capture and request["force_browser"]
            if browser and self.optional.is_set():
                replay, response = await asyncio.to_thread(
                    self.ledger.step, *step, skip_browser=True
                )
                if not replay:
                    raise OutcomeUnknownError(
                        "Optional capture decision was not recorded"
                    )
            else:
                replay, response = await asyncio.to_thread(self.ledger.step, *step)
            if not replay:
                if self._failed:
                    raise _SiblingDispatchError(
                        "a prior Ask dispatch has an unknown outcome"
                    )
                reason = None
                try:
                    if browser:
                        response = await self._browser(dispatch, request)
                    else:
                        response = await dispatch(**request)
                except (TimeoutError, httpx.TransportError) as exc:
                    if not capture:
                        raise OutcomeUnknownError(
                            "Ask dispatch outcome is unknown"
                        ) from exc
                    reason = "unconfirmed"
                except Exception as exc:
                    raise OutcomeUnknownError(
                        "Ask dispatch outcome is unknown"
                    ) from exc
                if reason:
                    winner = await asyncio.to_thread(
                        self.ledger.exclude_capture, *step, reason
                    )
                    response = (
                        winner if winner is not None else {"ask_excluded": reason}
                    )
                else:
                    if not isinstance(response, dict):
                        raise OutcomeUnknownError(
                            "Ask adapter did not confirm an outcome"
                        )
                    # A positively received oversized outcome can fail
                    # durably, but cannot become truncated evidence.
                    encoded = json.dumps(
                        response, separators=(",", ":"), allow_nan=False
                    )
                    if len(encoded.encode("utf-8")) > MAX_OPERATION_RECEIPT_BYTES:
                        response = {"ask_budget_exceeded": True}
                    await asyncio.to_thread(
                        self.ledger.step, *step, output=response, complete=True
                    )
        except BaseException:
            if not self._failed:
                self.failed_operation = identity.split(":")[1]
            self._failed = True
            raise
        if response.get("ask_budget_exceeded"):
            self._failed = True
            raise QuickAskBudgetError()
        return response


def _raise_model_failure(error: Payload) -> NoReturn:
    if error.get("classification") == "retryable":
        raise RetryableRateLimitError(
            detail="Answer provider rate limit exceeded",
            retry_after_seconds=error.get("retry_after_seconds"),
        )
    for failure in (
        ContextLimitError,
        OutputTruncatedError,
        ProviderFilteredOutputError,
        ProviderRefusalError,
    ):
        if error.get("error_code") == failure.error_code:
            raise failure()
    raise ProviderOutputError()


class _RecordedAskModel:
    """Translate recorded replies into the shared citation-recovery contract."""

    def __init__(
        self, model: str, recorder: QuickAskRecorder, dispatch: Dispatch
    ) -> None:
        self._model = model
        self._recorder = recorder
        self._dispatch = dispatch
        self._calls = 0
        self.context_fallback_calls = 0
        self.output_truncation_retries = 0

    async def _invoke(
        self,
        system_prompt: str,
        user_prompt: str,
        context: str | None,
        *,
        stream: bool,
    ) -> Payload:
        if self._calls >= ASK_MODEL_CALLS:
            raise QuickAskBudgetError()
        self._calls += 1

        async def completed_or_known_failure(**request: Any) -> Payload:
            reply = await self._dispatch(**request)
            if error := reply.get("error"):
                if (
                    error.get("error_code") == "LLM_STREAM_INCOMPLETE"
                    or error.get("classification") == "malformed"
                    or not isinstance(error.get("content"), str)
                ):
                    raise OutcomeUnknownError("Ask model completion is unknown")
                return {"error": error}
            if not isinstance(reply.get("content"), str):
                raise OutcomeUnknownError("Ask model completion is unknown")
            return {"content": reply["content"]}

        return await self._recorder.perform(
            f"ask:model:{self._calls}",
            {
                "model": self._model,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "context": context,
                "stream": stream,
            },
            completed_or_known_failure,
        )

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        context: str | None = None,
        schema: dict | None = None,
        stage: str = "other",
    ) -> str:
        if schema is not None or stage != "answer":
            raise ValueError("Ask model supports only answer synthesis and recovery")
        result = await self._invoke(system_prompt, user_prompt, context, stream=False)
        error = result.get("error")
        if error is not None:
            _raise_model_failure(error)
        return str(result["content"])

    async def generate_stream(
        self,
        system_prompt: str,
        user_prompt: str,
        context: str | None = None,
        schema: dict | None = None,
        stage: str = "other",
    ) -> AsyncGenerator[Payload, None]:
        if schema is not None or stage != "answer":
            raise ValueError("Ask model supports only answer synthesis and recovery")
        result = await self._invoke(system_prompt, user_prompt, context, stream=True)
        if error := result.get("error"):
            yield {**error, "type": "error"}
            return
        content = result["content"]
        yield {"type": "token", "content": content}
        yield {"type": "done", "full_content": content}


async def _capture(
    url: str,
    recorder: QuickAskRecorder,
    dispatch: Dispatch,
) -> tuple[SourceArtifact, str] | None:
    async def acquire(url: str, force_browser: bool) -> Payload:
        response = await dispatch(url=url, force_browser=force_browser)
        return {"response": response, "received_at": datetime.now(UTC).isoformat()}

    url_key = hashlib.sha256(url.encode()).hexdigest()
    for tier in ("lightweight", "browser"):
        receipt = await recorder.perform(
            f"ask:scrape:{url_key}:{tier}",
            {"url": url, "force_browser": tier == "browser"},
            acquire,
        )
        if "ask_excluded" in receipt:
            if tier == "browser":
                recorder.browser_exclusions += 1
            if receipt["ask_excluded"] == "skipped":
                recorder.skipped += 1
            elif receipt["ask_excluded"] == "unconfirmed":
                recorder.unconfirmed += 1
            else:
                raise OutcomeUnknownError("Unknown capture exclusion")
            return None
        result = receipt["response"]
        if is_block_flagged(result) or result.get("error_code") in {
            "BARRIER_DETECTED",
            "CAPTCHA_UNRESOLVED",
            "ROBOTS_BLOCKED",
        }:
            return None
        data = result.get("data") or {}
        markdown = data.get("markdown")
        metadata = data.get("metadata")
        title = metadata.get("title") if isinstance(metadata, dict) else None
        if (
            result.get("success")
            and not is_barrier_flagged(result)
            and isinstance(markdown, str)
            and markdown.strip()
        ):
            recorder.captured += 1
            if recorder.captured == ASK_SOURCES - 1:
                recorder.optional.set()
            return (
                SourceArtifact(
                    url=url,
                    title=title[:1000] if isinstance(title, str) else "",
                    markdown=markdown,
                    source=data.get("source", "unknown"),
                    char_count=len(markdown),
                    cache_state="live",
                ),
                receipt["received_at"],
            )
        if (
            result.get("success")
            and data.get("download")
            and not is_barrier_flagged(result)
        ):
            # Incumbent does not try browser again for a completed binary download.
            return None
    return None


async def _acquire_ordered(
    urls: list[str],
    count: int,
    recorder: QuickAskRecorder,
    dispatch: Dispatch,
) -> list[tuple[SourceArtifact, str]]:
    survivors: list[tuple[SourceArtifact, str]] = []
    remaining_urls = iter(urls)
    while missing := count - len(survivors):
        batch = []
        for _ in range(missing):
            url = next(remaining_urls, None)
            if url is None:
                break
            batch.append(_capture(url, recorder, dispatch))
        if not batch:
            break
        # Settle every started dispatch before proceeding. A failure in one
        # slot must never make us cancel and later redispatch successful peers.
        previous = recorder.browser_exclusions
        outcomes = await asyncio.gather(*batch, return_exceptions=True)
        # Gather orders by rank. Surface the cause before a higher-ranked
        # sibling's dispatch guard, including when the cause was cancellation.
        for error in outcomes:
            if isinstance(error, BaseException) and not isinstance(
                error, _SiblingDispatchError
            ):
                raise error
        for item in outcomes:
            if isinstance(item, BaseException):
                raise item
            if item is not None:
                survivors.append(item)
        if recorder.optional.is_set() and recorder.browser_exclusions > previous:
            recorder.stop_refill = True
            break
    return survivors


async def run_quick_ask(
    objective: str,
    *,
    model: str,
    policy_version: str,
    source_scope: SourceScope,
    recorder: QuickAskRecorder,
    adapters: QuickAskAdapters,
    progress: Callable[[str, int], Awaitable[None]] | None = None,
    sources_ready: Callable[[list[dict[str, Any]]], None] | None = None,
) -> Payload:
    """Execute an already admitted open Ask. Return only an accepted result."""
    if (
        policy_version not in (QUICK_ASK_POLICY, LEGACY_QUICK_ASK_POLICY)
        or source_scope.constrained
        or not model
    ):
        raise ValueError("Unsupported Ask policy, source scope, or model")
    recorder.policy = policy_version
    search = await recorder.perform(
        "ask:search", {"query": objective, "limit": ASK_CANDIDATES}, adapters.search
    )
    if search.get("error_code") == "RATE_LIMITED":
        raise RetryableRateLimitError(
            detail="Search provider rate limit exceeded",
            retry_after_seconds=search.get("retry_after_seconds"),
        )
    if search.get("error_code"):
        raise ProviderOutputError(detail="Search provider unavailable")

    # The durable ledger's Lua JSON round trip encodes empty arrays as {}.
    rows = (search["rows"] or [])[:ASK_CANDIDATES]
    urls = _dedupe_urls([row["url"] for row in rows if row.get("url")])
    if progress is not None:
        await progress("sources_pending", len(urls))
    preferred = [url for url in urls if not _is_video_platform_url(url)]
    video = [url for url in urls if _is_video_platform_url(url)]
    captures = await _acquire_ordered(preferred, ASK_SOURCES, recorder, adapters.scrape)
    remaining = ASK_SOURCES - len(captures)
    if remaining and not recorder.stop_refill:
        captures.extend(
            await _acquire_ordered(
                video[: 2 * remaining], remaining, recorder, adapters.scrape
            )
        )
    artifacts = [artifact for artifact, _ in captures]
    built = await run_evidence_builder_async(
        _build_answer_context, rows, artifacts, objective, DEFAULT_EVIDENCE_CHARS
    )
    for source_row, artifact in zip(built["source_map"], artifacts, strict=True):
        if artifact.title.strip():
            source_row["title"] = artifact.title
    if progress is not None:
        await progress("sources", len(artifacts))
    if sources_ready is not None:
        sources_ready(built["source_map"])
    coverage = built["evidence_coverage"]
    coverage["acquisition"] = {"candidates": len(urls), "captured": len(captures)}
    if policy_version == QUICK_ASK_POLICY:
        coverage["acquisition"].update(
            unconfirmed=recorder.unconfirmed, skipped=recorder.skipped
        )
    result = {
        "sources": built["source_map"],
        "source_contents": built["source_contents"],
        "source_acquired_at": {artifact.url: instant for artifact, instant in captures},
        "evidence_coverage": coverage,
        "policy_version": policy_version,
    }
    if not built["context"]:
        return {
            **result,
            "answer": "No relevant web pages found.",
            "citations": [],
            "evidence_outcome": "insufficient",
        }
    cited_model = _RecordedAskModel(model, recorder, adapters.model)
    async for event in stream_cited_answer(
        cited_model,
        system_prompt=ANSWER_SYSTEM_PROMPT,
        user_prompt=_build_answer_user_prompt(objective, CitationStyle.inline),
        context=built["context"],
        source_map=built["source_map"],
        context_blocks=built["context_parts"],
        citation_style=CitationStyle.inline,
        stage="answer",
    ):
        if event["type"] == "error":
            _raise_model_failure(event)
        if event["type"] == "done":
            if not event["full_content"].strip():
                raise ProviderOutputError(
                    detail="Ask provider returned an empty answer"
                )
            coverage["synthesis"] = {
                "mode": "hierarchical"
                if cited_model.context_fallback_calls
                else "direct",
                "reduction_calls": cited_model.context_fallback_calls,
                "source_text_retained": True,
                "output_truncation_retries": cited_model.output_truncation_retries,
            }
            return {
                **result,
                "answer": event["full_content"],
                "citations": event["citations"],
                "evidence_outcome": "citation_validated",
            }
    raise ProviderOutputError(detail="Ask ended without a validated completion")
