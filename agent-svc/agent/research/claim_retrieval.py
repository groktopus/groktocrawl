"""Bounded follow-up retrieval for an isolated claim challenge run."""

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from ..barrier_guard import is_barrier_flagged
from ..cancel import JobCancelledError, raise_if_cancelled
from ..experimental.answer_units import SourcePassage
from ..experimental.knowledge import text_digest
from ..experimental.knowledge_context import ContentReference
from ..experimental.source_scope import SourceScope, canonical_source_url
from ..outputs.service import defer_source_capture
from ..searxng_client import SearchHealth
from .claim_challenge import CapturedEvidence, ChallengeBudget, ClaimProposal
from .evidence import build_evidence_async
from .sources import SourceArtifact

MAX_QUERY_CHARS = 300
MAX_RESULTS_PER_QUERY = 8
MAX_FOLLOWUP_QUERIES = 8
MAX_FOLLOWUP_FETCHES = 20
FOLLOWUP_FETCH_CONCURRENCY = 2
MAX_CAPTURE_CHARS = 200_000
MAX_PASSAGES = 20

Search = Callable[[str, int], Awaitable[tuple[list[dict], SearchHealth]]]
Fetch = Callable[[str], Awaitable[dict]]
StopReason = Literal["complete", "scope", "budget", "deadline", "no_queries"]
FetchOutcome = Literal["captured", "reused", "refused", "failed", "out_of_scope"]


@dataclass
class FollowupCapture:
    url: str
    text: str
    snapshot_id: str
    digest: str
    discovered_urls: list[str] = field(default_factory=list)
    search_ids: list[str] = field(default_factory=list)
    origin_id: str | None = None


@dataclass(frozen=True)
class FirstPassSnapshot:
    captures: tuple[FollowupCapture, ...]
    search_attempts: int
    fetch_attempts: int
    credits_used: int


def snapshot_first_pass(
    artifacts: Iterable[SourceArtifact],
) -> tuple[FollowupCapture, ...]:
    """Detach an eligible bounded snapshot before filters and synthesis mutate it."""
    captures: dict[str, FollowupCapture] = {}
    for artifact in artifacts:
        text = artifact.markdown
        if not text or not text.strip() or len(text) > MAX_CAPTURE_CHARS:
            continue
        try:
            url = canonical_source_url(artifact.url)
        except ValueError:
            continue
        digest = text_digest(text)
        if digest not in captures:
            if len(captures) >= MAX_FOLLOWUP_FETCHES:
                continue
            captures[digest] = FollowupCapture(
                url=url,
                text=text,
                snapshot_id="first-" + text_digest(f"{digest}:{url}"),
                digest=digest,
            )
        _record_lineage(captures[digest], url, ["first-pass-" + text_digest(url)])
    return tuple(captures.values())


@dataclass
class FollowupResult:
    stop_reason: StopReason = "complete"
    queries_started: int = 0
    fetch_attempts: int = 0
    credits_used: int = 0
    failed_searches: int = 0
    degraded_searches: int = 0
    discovered_by: dict[str, list[str]] = field(default_factory=dict)
    fetch_outcomes: dict[str, FetchOutcome] = field(default_factory=dict)
    captures: list[FollowupCapture] = field(default_factory=list)


def challenge_queries(proposal: ClaimProposal) -> tuple[str, ...]:
    """Use the claim and its evidence cue even when only one search is allowed."""
    claim = " ".join(proposal.claim.split())
    cue = " ".join(proposal.disconfirming_or_narrowing_evidence.split())
    # Share the bound when both are long, and lend unused space to the other field.
    claim_limit = max(MAX_QUERY_CHARS // 2, MAX_QUERY_CHARS - len(cue) - 1)
    subject = _clip_query_text(claim, claim_limit)
    cue_limit = MAX_QUERY_CHARS - len(subject) - 1
    primary = f"{subject} {_clip_query_text(cue, cue_limit)}".strip()
    return (
        primary,
        f"{claim} correction exception effective date",
        cue,
        *proposal.alternatives,
    )


def _clip_query_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    prefix = text[:limit]
    if text[limit] == " ":
        return prefix
    return prefix.rpartition(" ")[0] or prefix


def _normalize_queries(queries: tuple[str, ...]) -> list[str]:
    result: dict[str, str] = {}
    for raw in queries:
        query = " ".join(raw.split())[:MAX_QUERY_CHARS].strip()
        if query:
            result.setdefault(query.casefold(), query)
    return list(result.values())


def _eligible_url(raw: object, scope: SourceScope) -> str | None:
    if not isinstance(raw, str):
        return None
    try:
        url = canonical_source_url(raw)
    except ValueError:
        return None
    return url if scope.permits_url(url) else None


def _record_lineage(capture: FollowupCapture, url: str, source_ids: list[str]) -> None:
    if len(capture.discovered_urls) < 32 and url not in capture.discovered_urls:
        capture.discovered_urls.append(url)
    for identity in source_ids:
        if len(capture.search_ids) >= 32:
            break
        if identity not in capture.search_ids:
            capture.search_ids.append(identity)


async def retrieve_followup(
    queries: tuple[str, ...],
    *,
    budget: ChallengeBudget,
    scope: SourceScope,
    existing: tuple[FollowupCapture, ...],
    search: Search,
    fetch: Fetch,
    result: FollowupResult | None = None,
) -> FollowupResult:
    """Run either arm with the same caps, URL policy and isolated capture path.

    Callers supply the remaining budget after first-pass dispatches. The fetch
    adapter performs one charged acquisition per call through the configured
    scraper and enforces its network and robots policy. Only open discovery is
    supported here. The caller skips follow-up for requests with narrower scope.
    No retry is implicit. Results stay with the caller's isolated run.
    """
    result = result if result is not None else FollowupResult()
    if scope.constrained:
        result.stop_reason = "scope"
        return result
    unique_queries = _normalize_queries(queries)
    if not unique_queries:
        result.stop_reason = "no_queries"
        return result
    max_queries = min(budget.search_queries, MAX_FOLLOWUP_QUERIES)
    max_fetch = min(budget.fetch_attempts, budget.scrape_credits, MAX_FOLLOWUP_FETCHES)
    if not max_queries or not max_fetch or not budget.elapsed_ms:
        result.stop_reason = "budget"
        return result

    try:
        async with asyncio.timeout(budget.elapsed_ms / 1_000):
            await _discover_followup(
                result, unique_queries[:max_queries], scope, search
            )
            await _acquire_followup(result, existing, scope, fetch, max_fetch)
            if len(unique_queries) > result.queries_started:
                result.stop_reason = "budget"
    except TimeoutError:
        result.stop_reason = "deadline"
    return result


async def _discover_followup(
    result: FollowupResult, queries: list[str], scope: SourceScope, search: Search
) -> None:
    for query in queries:
        raise_if_cancelled()
        result.queries_started += 1
        search_id = "followup-" + text_digest(query)
        try:
            rows, health = await search(query, MAX_RESULTS_PER_QUERY)
        except JobCancelledError:
            raise
        except Exception:
            result.failed_searches += 1
            continue
        if not rows and not health.empty_result:
            result.failed_searches += 1
        if health.degraded:
            result.degraded_searches += 1
        for row in rows[:MAX_RESULTS_PER_QUERY]:
            if url := _eligible_url(row.get("url"), scope):
                result.discovered_by.setdefault(url, []).append(search_id)


async def _acquire_followup(
    result: FollowupResult,
    existing: tuple[FollowupCapture, ...],
    scope: SourceScope,
    fetch: Fetch,
    max_fetch: int,
) -> None:
    existing_urls = {
        url for capture in existing for url in (capture.url, *capture.discovered_urls)
    }
    existing_digests = {capture.digest for capture in existing}
    seen_text: dict[str, FollowupCapture] = {}
    batch: list[str] = []

    async def fetch_one(url: str) -> dict | None:
        raise_if_cancelled()
        # Debit before dispatch, including attempts that fail or time out.
        result.fetch_attempts += 1
        result.credits_used += 1
        result.fetch_outcomes[url] = "failed"
        try:
            with defer_source_capture():
                return await fetch(url)
        except JobCancelledError:
            raise
        except Exception:
            return None

    async def flush() -> None:
        tasks = [asyncio.create_task(fetch_one(url)) for url in batch]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            replies = await asyncio.gather(*tasks, return_exceptions=True)
            # Completion order must not change evidence ordering or dedup lineage.
            for url, reply in zip(batch, replies, strict=True):
                if isinstance(reply, dict):
                    _retain_followup(
                        result, url, reply, scope, existing_digests, seen_text
                    )
            batch.clear()

    for url in result.discovered_by:
        raise_if_cancelled()
        if url in existing_urls:
            result.fetch_outcomes[url] = "reused"
            continue
        if result.fetch_attempts + len(batch) >= max_fetch:
            result.stop_reason = "budget"
            break
        batch.append(url)
        if len(batch) == FOLLOWUP_FETCH_CONCURRENCY:
            await flush()
    if batch:
        await flush()


def _retain_followup(
    result: FollowupResult,
    url: str,
    response: dict,
    scope: SourceScope,
    existing_digests: set[str],
    seen_text: dict[str, FollowupCapture],
) -> None:
    if is_barrier_flagged(response):
        result.fetch_outcomes[url] = "refused"
        return
    data = response.get("data") or {}
    text = data.get("markdown")
    if (
        not response.get("success")
        or not isinstance(text, str)
        or not text.strip()
        or len(text) > MAX_CAPTURE_CHARS
    ):
        return
    metadata = data.get("metadata") or {}
    final_url = _eligible_url(
        metadata.get("sourceURL") or metadata.get("url") or url, scope
    )
    if final_url is None:
        result.fetch_outcomes[url] = "out_of_scope"
        return
    digest = text_digest(text)
    source_ids = result.discovered_by[url]
    if digest in seen_text:
        _record_lineage(seen_text[digest], url, source_ids)
        result.fetch_outcomes[url] = "reused"
        return
    if digest in existing_digests:
        result.fetch_outcomes[url] = "reused"
        return
    snapshot_id = "followup-" + text_digest(f"{digest}:{final_url}")
    capture = FollowupCapture(final_url, text, snapshot_id, digest)
    _record_lineage(capture, url, source_ids)
    seen_text[digest] = capture
    result.captures.append(capture)
    result.fetch_outcomes[url] = "captured"


def _source_kind(url: str) -> Literal["github_issue"] | None:
    """Retain issue identity without putting the source URL in the packet."""
    parsed = urlsplit(url)
    if parsed.hostname == "github.com" and re.fullmatch(
        r"/[^/]+/[^/]+/issues/[0-9]+/?", parsed.path
    ):
        return "github_issue"
    return None


async def followup_passages(
    captures: list[FollowupCapture],
    *,
    scope_id: str,
    research_id: str,
    query: str,
    chars: int = 12_000,
) -> tuple[CapturedEvidence, ...]:
    """Select exact passages and retain their references into the isolated store."""
    if not captures:
        return ()
    source_rows = [
        {
            "id": c.snapshot_id,
            "snapshot_id": c.snapshot_id,
            "url": c.url,
            "markdown": c.text,
        }
        for c in captures
    ]
    selection = await build_evidence_async(source_rows, query, min(chars, 12_000))
    retained: list[CapturedEvidence] = []
    remaining = MAX_PASSAGES
    for capture, source in zip(captures, selection["coverage"]["sources"], strict=True):
        passages: list[SourcePassage] = []
        for item in source["spans"][:remaining]:
            start, end = item["start"], item["end"]
            passages.append(
                SourcePassage(
                    passage_id=CapturedEvidence.passage_id(
                        capture.snapshot_id, capture.digest, start, end
                    ),
                    snapshot_id=capture.snapshot_id,
                    start=start,
                    end=end,
                    quote=capture.text[start:end],
                    quote_digest=item["quote_digest"],
                )
            )
        if passages:
            evidence = CapturedEvidence(
                content_ref=ContentReference(
                    scope_id=scope_id,
                    research_id=research_id,
                    snapshot_id=capture.snapshot_id,
                ),
                source_id="source-" + text_digest(capture.url),
                content_digest=capture.digest,
                normalization_version="scraper-markdown-1",
                origin_id=capture.origin_id,
                source_kind=_source_kind(capture.url),
                acquisition_ids=tuple(capture.search_ids),
                passages=tuple(passages),
            )
            evidence.verify_retained_text(capture.text)
            retained.append(evidence)
            remaining -= len(passages)
        if not remaining:
            break
    return tuple(retained)
