"""Main research loops: run_research, run_research_stream, run_answer,
run_answer_stream, run_extract."""

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any, cast

from common.stage_metrics import StreamTiming, observe_elapsed

from ..cancel import JobCancelledError
from ..exceptions import (
    CitationValidationError,
    ProviderOutputError,
    RetryableRateLimitError,
    StructuredOutputError,
)
from ..llm import LLMClient
from ..models import CitationStyle
from ..scraper_client import ScraperClient
from ..search_metadata import search_metadata
from ..searxng_client import SearXNGClient
from ..settings import load_settings
from .citation_recovery import (
    context_fallback_call_count,
    generate_cited_answer,
    generate_with_context_fallback,
    output_truncation_retry_count,
    stream_cited_answer,
)
from .citations import (
    _build_answer_user_prompt,
)
from .claim_retrieval import FirstPassSnapshot, snapshot_first_pass
from .discovery import (
    _build_answer_context,
    _run_answer_discover_and_scrape,
    _run_multi_query_discover_and_scrape,
    _run_research_discover_and_scrape,
    _scrape_answer_sources,
    _scrape_urls,
)
from .events import ResearchEvent
from .evidence import (
    DEFAULT_EVIDENCE_CHARS,
    build_evidence,
    build_evidence_async,
    run_evidence_builder_async,
    validate_evidence_budget,
)
from .gaps import _detect_gaps
from .jev_filter import JevContributionFilter
from .plan import _generate_research_plan
from .prompts import ANSWER_SYSTEM_PROMPT, EXTRACT_SYSTEM_PROMPT, SYSTEM_PROMPT
from .sources import (
    SourceArtifact,
    SourceRegistry,
    artifacts_to_documents_and_details,
    normalize_source_url,
)
from .utils import _validate_json_if_schema

logger = logging.getLogger(__name__)

_JEV_SCORE_INSTRUCTIONS = (
    "\nWhen a source has material_contribution_score, treat it only as Jev's "
    "estimate that the page may contribute a useful facet to this query. "
    "It is not confidence in factual correctness, authority, safety, or "
    "support for a particular claim. Make those judgments from the passage."
)


def _deep_source_target(query_count: int) -> int:
    """Set a bounded evidence floor for deep multi-query research."""
    return max(3, min(5, query_count))


async def _discover_with_progress(
    factory, initial_pending=None, *, include_source_content: bool = False
):
    """Run discovery while forwarding search and acquisition events immediately."""
    progress: asyncio.Queue[ResearchEvent] = asyncio.Queue()

    async def on_artifact(artifact: SourceArtifact) -> None:
        event: ResearchEvent = {
            "type": "source_scraped",
            "url": artifact.url,
            "source": artifact.source,
            "chars": artifact.char_count,
        }
        if include_source_content and isinstance(artifact.markdown, str):
            event["markdown"] = artifact.markdown
        await progress.put(event)

    async def on_search_results(results) -> None:
        await progress.put(
            {
                "type": "sources_pending",
                "sources": [
                    {
                        "url": result["url"],
                        "title": result.get("title", ""),
                        "relevance": result.get("description", ""),
                        **search_metadata(result),
                    }
                    for result in results
                    if result.get("url")
                ],
            }
        )

    if initial_pending:
        await progress.put({"type": "sources_pending", "sources": initial_pending})

    task = asyncio.create_task(factory(on_artifact, on_search_results))
    event_task: asyncio.Task | None = None
    try:
        while not task.done():
            event_task = asyncio.create_task(progress.get())
            done, _ = await asyncio.wait(
                {task, event_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if event_task in done:
                yield event_task.result()
                event_task = None
            else:
                event_task.cancel()
                await asyncio.gather(event_task, return_exceptions=True)
                event_task = None
        discovered = await task
        while not progress.empty():
            yield progress.get_nowait()
        yield {"type": "_discovery_complete", "result": discovered}
    finally:
        if event_task is not None and not event_task.done():
            event_task.cancel()
            await asyncio.gather(event_task, return_exceptions=True)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _research_error_event(event: dict[str, Any]) -> ResearchEvent:
    """Preserve bounded LLM error metadata in the research event contract."""
    result: ResearchEvent = {
        "type": "error",
        "content": str(event.get("content", "LLM provider failed")),
    }
    error_code = event.get("error_code")
    if isinstance(error_code, str):
        result["error_code"] = error_code
    details = event.get("details")
    if isinstance(details, dict):
        result["details"] = details
    classification = event.get("classification")
    if isinstance(classification, str):
        result["classification"] = classification
    retry_after = event.get("retry_after_seconds")
    if isinstance(retry_after, int | float) and not isinstance(retry_after, bool):
        result["retry_after_seconds"] = float(retry_after)
    return result


async def _run_research_events(
    prompt: str,
    urls: list[str] | None = None,
    schema: dict | None = None,
    searxng_url: str = "http://searxng:8080",
    scraper_url: str = "http://scraper-svc:8001",
    llm_base_url: str = "https://api.openai.com/v1",
    llm_api_key: str = "",
    llm_model: str | None = None,
    requested_model: str | None = None,
    max_searches_per_request: int = 0,
    max_credits: int | None = None,
    include_images: bool = False,
    citation_style: Any = None,
    search_type: str = "deep",
    stream_tokens: bool = False,
    include_source_content: bool = False,
    evidence_budget_chars: int | None = DEFAULT_EVIDENCE_CHARS,
    *,
    first_pass_observer: Callable[[FirstPassSnapshot], Awaitable[None]] | None = None,
    gap_plan_observer: Callable[[tuple[str, ...]], Awaitable[None]] | None = None,
) -> AsyncGenerator[ResearchEvent, None]:
    """Execute the canonical research loop and emit progress and terminal events."""
    start = time.monotonic()
    validate_evidence_budget(evidence_budget_chars)
    if llm_model is None:
        raise ValueError("llm_model is required — set via LLM_MODEL env var")
    searxng = SearXNGClient(searxng_url, max_searches=max_searches_per_request)
    scraper = ScraperClient(scraper_url)
    effective_model = (
        requested_model
        if requested_model and requested_model != "default"
        else llm_model
    )
    llm = LLMClient(llm_base_url, llm_api_key, effective_model)
    settings = load_settings()
    jev_filter = (
        JevContributionFilter(
            settings.typesafe_api_key,
            min_score=settings.typesafe_jev_min_score,
        )
        if settings.typesafe_api_key
        else None
    )
    scrape_opts: dict | None = (
        {"formats": ["markdown", "images"]} if include_images else None
    )

    try:
        yield {"type": "status", "state": "planning"}
        research_plan = await _generate_research_plan(prompt, llm)
        queries = research_plan["focused_queries"]
        strategy = research_plan["research_strategy"]
        if search_type == "deep":
            strategy = "deep"
        elif search_type == "focused":
            strategy = "focused"
        yield {
            "type": "research_plan",
            "strategy": strategy,
            "queries": queries,
            "reasoning": research_plan.get("reasoning", ""),
        }

        pass_count = 0
        max_passes = 2 if search_type == "deep" else 1
        source_registry = SourceRegistry()
        all_source_details: list[dict] = []
        credits_used = 0
        combined_context = ""
        evidence_coverage: dict[str, Any] = {}
        gap_topics: list[str] = []
        answer = ""
        coverage: dict[str, Any] = {
            "planned_queries": 0,
            "executed_queries": 0,
            "candidate_urls": 0,
            "attempted_urls": 0,
            "successful_sources": 0,
            "refusals": 0,
            "failures": 0,
            "reused_sources": 0,
            "pass_count": 0,
            "minimum_sources": 0,
            "uncovered_queries": [],
        }
        coverage_candidates: set[str] = set()

        while pass_count < max_passes:
            pass_count += 1
            yield {
                "type": "research_pass",
                "pass": pass_count,
                "total_passes": max_passes,
            }
            yield {"type": "status", "state": "searching"}

            if pass_count == 1:
                # ── Pass 1: normal discovery ──────────────────────
                # Focused mode controls the number of research passes, not
                # whether a planner's distinct comparison queries are run.
                # Searching each planned side in the same pass prevents a
                # ranked result set for one subject from crowding out another.
                if len(queries) > 1:

                    async def discover_pass_one_multi(
                        on_artifact,
                        on_search_results,
                        _queries=queries,
                        _urls=urls,
                        _pass_count=pass_count,
                    ):
                        return await _run_multi_query_discover_and_scrape(
                            queries=_queries,
                            urls=_urls,
                            searxng=searxng,
                            scraper=scraper,
                            max_searches_per_request=max_searches_per_request,
                            scrape_options=scrape_opts,
                            max_credits=max_credits,
                            source_registry=source_registry,
                            pass_number=_pass_count,
                            on_artifact=on_artifact,
                            on_search_results=on_search_results,
                            min_sources=_deep_source_target(len(_queries)),
                        )
                else:
                    query = queries[0] if queries else prompt

                    async def discover_pass_one_single(
                        on_artifact,
                        on_search_results,
                        _query=query,
                        _urls=urls,
                        _pass_count=pass_count,
                    ):
                        return await _run_research_discover_and_scrape(
                            prompt=_query,
                            urls=_urls,
                            searxng=searxng,
                            scraper=scraper,
                            scrape_options=scrape_opts,
                            max_credits=max_credits,
                            source_registry=source_registry,
                            pass_number=_pass_count,
                            on_artifact=on_artifact,
                            on_search_results=on_search_results,
                        )
            else:
                # ── Pass 2: gap-focused discovery ─────────────────
                async def discover_pass_two(
                    on_artifact,
                    on_search_results,
                    _gap_topics=gap_topics,
                    _pass_count=pass_count,
                    _credits_used=credits_used,
                ):
                    return await _run_multi_query_discover_and_scrape(
                        queries=_gap_topics,
                        urls=None,
                        searxng=searxng,
                        scraper=scraper,
                        max_searches_per_request=max_searches_per_request,
                        scrape_options=scrape_opts,
                        max_credits=(
                            max_credits - _credits_used
                            if max_credits is not None
                            else None
                        ),
                        source_registry=source_registry,
                        pass_number=_pass_count,
                        on_artifact=on_artifact,
                        on_search_results=on_search_results,
                        min_sources=_deep_source_target(len(_gap_topics)),
                    )

            discovery_factory = (
                discover_pass_two
                if pass_count > 1
                else (
                    discover_pass_one_multi
                    if len(queries) > 1
                    else discover_pass_one_single
                )
            )
            discovered = None
            initial_pending = (
                [{"url": url, "title": "", "relevance": ""} for url in urls]
                if urls and pass_count == 1
                else None
            )
            async with contextlib.aclosing(
                _discover_with_progress(
                    discovery_factory,
                    initial_pending,
                    include_source_content=include_source_content,
                )
            ) as discovery_events:
                async for progress_event in discovery_events:
                    if progress_event["type"] == "_discovery_complete":
                        discovered = cast(dict[str, Any], progress_event["result"])
                    else:
                        yield cast(ResearchEvent, progress_event)
            if discovered is None:
                raise RuntimeError("Discovery ended without a result")

            context = discovered["context"]
            source_details = discovered["source_details"]
            novel_artifacts = discovered.get("new_artifacts", [])
            pass_coverage = discovered.get("coverage", {})
            coverage["planned_queries"] += pass_coverage.get("planned_queries", 0)
            coverage["executed_queries"] += pass_coverage.get("executed_queries", 0)
            coverage["attempted_urls"] += pass_coverage.get("attempted_urls", 0)
            coverage["refusals"] += pass_coverage.get("refusals", 0)
            coverage["failures"] += pass_coverage.get("failures", 0)
            coverage["reused_sources"] += pass_coverage.get("reused_sources", 0)
            coverage["minimum_sources"] = max(
                coverage["minimum_sources"],
                pass_coverage.get("minimum_sources", 0),
            )
            coverage_candidates.update(
                normalize_source_url(url) for url in discovered.get("target_urls", [])
            )
            coverage["uncovered_queries"] = list(
                dict.fromkeys(
                    [
                        *coverage["uncovered_queries"],
                        *pass_coverage.get("uncovered_queries", []),
                    ]
                )
            )
            coverage["pass_count"] = pass_count
            if (
                pass_count == 1
                and search_type == "deep"
                and first_pass_observer is not None
            ):
                try:
                    await first_pass_observer(
                        FirstPassSnapshot(
                            captures=snapshot_first_pass(discovered["artifacts"]),
                            search_attempts=searxng.search_attempts,
                            fetch_attempts=pass_coverage.get("attempted_urls", 0),
                            credits_used=discovered.get(
                                "credits_used", len(novel_artifacts)
                            ),
                        )
                    )
                except JobCancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "First-pass observer failed (%s)", type(exc).__name__
                    )
            no_source_result = "I was unable to find or scrape any relevant web pages."
            if jev_filter is not None:
                await jev_filter.assess_all(prompt, novel_artifacts)
                retained = [
                    artifact
                    for artifact in discovered["artifacts"]
                    if jev_filter.retain(artifact)
                ]
                logger.info(
                    "Jev contribution filter retained %d/%d acquired research sources",
                    len(retained),
                    len(discovered["artifacts"]),
                )
                context = "\n\n---\n\n".join(
                    artifact.to_document() for artifact in retained
                )
                source_details = [artifact.to_source_detail() for artifact in retained]
                if discovered["artifacts"] and not retained:
                    no_source_result = (
                        "I found pages, but none appeared to materially contribute "
                        "to this research question."
                    )
            selected_artifacts = (
                retained if jev_filter is not None else discovered.get("artifacts", [])
            )
            evidence_sources = [
                {
                    "id": artifact.url,
                    "url": artifact.url,
                    "markdown": artifact.markdown or "",
                    "material_contribution_score": artifact.material_contribution_score,
                }
                for artifact in selected_artifacts
            ]
            if not evidence_sources and context:
                evidence_sources = [{"id": "legacy-context", "markdown": context}]
            selected = await build_evidence_async(
                evidence_sources, prompt, evidence_budget_chars
            )
            context = selected["context"]
            context_blocks = [
                f"[{index}] {block}"
                for index, block in enumerate(selected["contexts"], start=1)
            ]
            evidence_coverage = selected["coverage"]
            coverage["evidence"] = evidence_coverage
            for detail in source_details:
                detail["evidence_coverage"] = next(
                    (
                        item
                        for item in evidence_coverage["sources"]
                        if item["id"] == detail.get("url")
                    ),
                    None,
                )
            previous_context = combined_context
            if not context and not combined_context:
                yield {"type": "sources", "sources": []}
                no_source_done: ResearchEvent = {
                    "type": "done",
                    "result": no_source_result,
                    "sources": [],
                    "source_details": [],
                    "latency_ms": int((time.monotonic() - start) * 1000),
                }
                if include_source_content:
                    no_source_done["source_contents"] = {}
                no_source_done["coverage"] = coverage
                yield no_source_done
                return

            all_source_details = list(source_details)
            coverage["successful_sources"] = len(all_source_details)
            coverage["candidate_urls"] = len(coverage_candidates)
            credits_used += discovered.get("credits_used", len(novel_artifacts))
            combined_context = context

            # A duplicate-only gap pass leaves the final evidence unchanged.
            if pass_count > 1 and context == previous_context:
                break

            if not combined_context:
                yield {"type": "sources", "sources": []}
                no_source_done = {
                    "type": "done",
                    "result": no_source_result,
                    "sources": [],
                    "source_details": [],
                    "latency_ms": int((time.monotonic() - start) * 1000),
                }
                if include_source_content:
                    no_source_done["source_contents"] = {}
                no_source_done["coverage"] = coverage
                yield no_source_done
                return

            # Only multi-pass deep research plans a follow-up before final synthesis.
            if pass_count == 1 and max_passes > 1:
                # Count novel successful acquisitions; reuse remains free.
                budget_spent = max_credits is not None and credits_used >= max_credits
                if budget_spent:
                    coverage["gap_check"] = {"status": "budget_exhausted"}
                    break
                try:
                    gap_topics = await _detect_gaps(
                        combined_context, llm, original_query=prompt
                    )
                except (ProviderOutputError, RetryableRateLimitError) as exc:
                    if not stream_tokens:
                        raise
                    coverage["gap_check"] = {"status": "failed"}
                    gap_error: ResearchEvent = {
                        "type": "error",
                        "classification": (
                            "retryable"
                            if isinstance(exc, RetryableRateLimitError)
                            else "non_retryable"
                        ),
                        "content": exc.detail,
                        "coverage": coverage,
                    }
                    if isinstance(exc, RetryableRateLimitError):
                        gap_error["retry_after_seconds"] = exc.retry_after_seconds
                    yield gap_error
                    return
                coverage["gap_check"] = {
                    "status": "gaps" if gap_topics else "adequate",
                }
                if gap_plan_observer is not None:
                    try:
                        await gap_plan_observer(tuple(gap_topics))
                    except JobCancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "Gap-plan observer failed (%s)", type(exc).__name__
                        )
                if not gap_topics:
                    break
                max_passes = 2  # Enable second pass

        yield {"type": "status", "state": "synthesizing"}
        synthesis_prompt = (
            SYSTEM_PROMPT + _JEV_SCORE_INSTRUCTIONS
            if jev_filter is not None
            else SYSTEM_PROMPT
        )
        if schema or not stream_tokens:
            try:
                if schema:
                    answer = await generate_with_context_fallback(
                        llm,
                        system_prompt=synthesis_prompt,
                        user_prompt=prompt,
                        context=combined_context,
                        context_blocks=context_blocks,
                        schema=schema,
                        stage="synthesis",
                    )
                else:
                    answer, _ = await generate_cited_answer(
                        llm,
                        system_prompt=synthesis_prompt,
                        user_prompt=prompt,
                        context=combined_context,
                        context_blocks=context_blocks,
                        source_map=all_source_details,
                        citation_style=citation_style or CitationStyle.inline,
                        stage="synthesis",
                    )
            except RetryableRateLimitError as exc:
                if stream_tokens:
                    yield {
                        "type": "error",
                        "classification": "retryable",
                        "retry_after_seconds": exc.retry_after_seconds,
                        "content": exc.detail,
                    }
                    return
                raise
            except ProviderOutputError as exc:
                if stream_tokens:
                    error_event: ResearchEvent = {
                        "type": "error",
                        "classification": "non_retryable",
                        "content": exc.detail,
                        "error_code": exc.error_code,
                    }
                    if exc.details:
                        error_event["details"] = exc.details
                    yield error_event
                    return
                raise
            try:
                _validate_json_if_schema(answer, schema)
            except StructuredOutputError as exc:
                if stream_tokens:
                    yield {
                        "type": "error",
                        "classification": "non_retryable",
                        "content": exc.detail,
                    }
                    return
                raise
            if not schema and not stream_tokens:
                yield {
                    "type": "sources",
                    "sources": [s["url"] for s in all_source_details],
                }
        else:
            yield {
                "type": "sources",
                "sources": [s["url"] for s in all_source_details],
            }
            answer = ""
            async for event in stream_cited_answer(
                llm,
                system_prompt=synthesis_prompt,
                user_prompt=prompt,
                context=combined_context,
                context_blocks=context_blocks,
                source_map=all_source_details,
                citation_style=citation_style or CitationStyle.inline,
                stage="synthesis",
            ):
                if event["type"] == "token":
                    yield {"type": "token", "content": event["content"]}
                elif event["type"] == "error":
                    yield _research_error_event(event)
                    return
                elif event["type"] == "done":
                    answer = event["full_content"]

        source_list = [source["url"] for source in all_source_details]
        if schema:
            yield {"type": "sources", "sources": source_list}
        done_event: ResearchEvent = {
            "type": "done",
            "result": answer,
            "sources": source_list,
            "source_details": all_source_details,
            "evidence_coverage": evidence_coverage,
            "latency_ms": int((time.monotonic() - start) * 1000),
        }
        done_event["source_contents"] = {
            artifact.url: artifact.markdown or ""
            for artifact in source_registry.artifacts()
            if artifact.markdown
        }
        coverage["successful_sources"] = len(all_source_details)
        synthesis_coverage = {
            "mode": "hierarchical" if context_fallback_call_count(llm) else "direct",
            "reduction_calls": context_fallback_call_count(llm),
            "source_text_retained": True,
            "output_truncation_retries": output_truncation_retry_count(llm),
        }
        evidence_coverage["synthesis"] = synthesis_coverage
        coverage["evidence_synthesis"] = synthesis_coverage
        coverage["candidate_urls"] = len(coverage_candidates)
        coverage["discovery_target_met"] = not coverage["uncovered_queries"] and (
            coverage["successful_sources"] >= coverage["minimum_sources"]
        )
        coverage["coverage_complete"] = False
        coverage["scope"] = "bounded_discovery_not_exhaustive"
        done_event["coverage"] = coverage
        yield done_event
    except CitationValidationError as exc:
        if not stream_tokens:
            raise
        yield {
            "type": "error",
            "content": exc.detail,
            "error_code": exc.error_code,
            "classification": "non_retryable",
        }
    finally:
        if jev_filter is not None:
            await jev_filter.close()
        observe_elapsed(
            "groktocrawl_research_total_seconds",
            "Total research pipeline latency by search type",
            {"search_type": search_type},
            start,
        )
        await searxng.close()
        await scraper.close()
        await llm.close()


async def run_research(
    prompt: str,
    urls: list[str] | None = None,
    schema: dict | None = None,
    searxng_url: str = "http://searxng:8080",
    scraper_url: str = "http://scraper-svc:8001",
    llm_base_url: str = "https://api.openai.com/v1",
    llm_api_key: str = "",
    llm_model: str | None = None,
    requested_model: str | None = None,
    max_searches_per_request: int = 0,
    max_credits: int | None = None,
    include_images: bool = False,
    citation_style: Any = None,
    search_type: str = "deep",
    include_source_content: bool = False,
    evidence_budget_chars: int | None = DEFAULT_EVIDENCE_CHARS,
    *,
    first_pass_observer: Callable[[FirstPassSnapshot], Awaitable[None]] | None = None,
    gap_plan_observer: Callable[[tuple[str, ...]], Awaitable[None]] | None = None,
) -> dict:
    """Consume the canonical research event stream and return its terminal result."""
    async with contextlib.aclosing(
        _run_research_events(
            prompt,
            urls,
            schema,
            searxng_url,
            scraper_url,
            llm_base_url,
            llm_api_key,
            llm_model,
            requested_model,
            max_searches_per_request,
            max_credits,
            include_images,
            citation_style,
            search_type,
            include_source_content=include_source_content,
            evidence_budget_chars=evidence_budget_chars,
            first_pass_observer=first_pass_observer,
            gap_plan_observer=gap_plan_observer,
        )
    ) as research_events:
        async for event in research_events:
            if event["type"] == "done":
                result = event["result"]
                if not event["sources"] and result == (
                    "I was unable to find or scrape any relevant web pages."
                ):
                    result = (
                        "I was unable to find or scrape any relevant web pages "
                        "to answer your question."
                    )
                result_payload: dict[str, Any] = {
                    "result": result,
                    "sources": event["sources"],
                    "source_details": event["source_details"],
                    **(
                        {"evidence_coverage": event["evidence_coverage"]}
                        if "evidence_coverage" in event
                        else {}
                    ),
                }
                if "source_contents" in event:
                    result_payload["source_contents"] = event["source_contents"]
                if "coverage" in event:
                    result_payload["coverage"] = event["coverage"]
                return result_payload
    raise RuntimeError("Research event engine ended without a terminal done event")


async def run_research_stream(
    prompt: str,
    urls: list[str] | None = None,
    schema: dict | None = None,
    searxng_url: str = "http://searxng:8080",
    scraper_url: str = "http://scraper-svc:8001",
    llm_base_url: str = "https://api.openai.com/v1",
    llm_api_key: str = "",
    llm_model: str | None = None,
    requested_model: str | None = None,
    max_searches_per_request: int = 0,
    max_credits: int | None = None,
    include_images: bool = False,
    citation_style: Any = None,
    search_type: str = "deep",
    include_source_content: bool = False,
    evidence_budget_chars: int | None = DEFAULT_EVIDENCE_CHARS,
) -> AsyncGenerator[ResearchEvent, None]:
    """Expose events from the canonical research engine for SSE adaptation."""
    async with contextlib.aclosing(
        _run_research_events(
            prompt,
            urls,
            schema,
            searxng_url,
            scraper_url,
            llm_base_url,
            llm_api_key,
            llm_model,
            requested_model,
            max_searches_per_request,
            max_credits,
            include_images,
            citation_style,
            search_type,
            stream_tokens=True,
            include_source_content=include_source_content,
            evidence_budget_chars=evidence_budget_chars,
        )
    ) as research_events:
        async for event in research_events:
            yield event


async def run_extract(
    urls: list[str],
    prompt: str | None = None,
    schema: dict | None = None,
    scraper_url: str = "http://scraper-svc:8001",
    llm_base_url: str = "https://api.openai.com/v1",
    llm_api_key: str = "",
    llm_model: str | None = None,
    evidence_budget_chars: int | None = DEFAULT_EVIDENCE_CHARS,
) -> dict:
    """Extract structured data from given URLs. No search step."""
    if llm_model is None:
        raise ValueError("llm_model is required — set via LLM_MODEL env var")
    scraper = ScraperClient(scraper_url)
    llm = LLMClient(llm_base_url, llm_api_key, llm_model)

    try:
        artifacts = await _scrape_urls(urls, scraper)
        _documents, source_details = artifacts_to_documents_and_details(artifacts)
        selected = await build_evidence_async(
            [
                {"id": a.url, "url": a.url, "markdown": a.markdown or ""}
                for a in artifacts
            ],
            prompt or "Extract the requested information",
            evidence_budget_chars,
        )
        context = selected["context"]

        if not context:
            return {
                "result": "No content could be extracted from the provided URLs.",
                "sources": [],
                "source_details": [],
            }

        user_prompt = (
            prompt or "Extract the requested information from the provided content."
        )
        answer = await llm.generate(
            system_prompt=EXTRACT_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            context=context,
            schema=schema,
            stage="extract",
        )
        _validate_json_if_schema(answer, schema)
        return {
            "result": answer,
            "sources": [s["url"] for s in source_details],
            "source_details": source_details,
            "evidence_coverage": selected["coverage"],
        }
    finally:
        await scraper.close()
        await llm.close()


async def run_answer(
    query: str,
    num_sources: int = 5,
    search_type: str = "auto",
    retrieval_mode: str = "keyword",
    searxng_url: str = "http://searxng:8080",
    scraper_url: str = "http://scraper-svc:8001",
    semantic_url: str = "http://semantic-svc:8003",
    llm_base_url: str = "https://api.openai.com/v1",
    llm_api_key: str = "",
    llm_model: str | None = None,
    requested_model: str | None = None,
    max_searches_per_request: int = 0,
    output_schema: dict | None = None,
    citation_style: Any = None,
    evidence_budget_chars: int | None = DEFAULT_EVIDENCE_CHARS,
    include_source_content: bool = False,
) -> dict:
    """Run a grounded Q&A pipeline: search → scrape → LLM → citations.

    Returns a dict with keys: answer, sources (list of dicts), citations (list of dicts),
    search_type, latency_ms.
    """
    start = time.monotonic()
    validate_evidence_budget(evidence_budget_chars)

    cs = (
        citation_style
        if isinstance(citation_style, CitationStyle)
        else CitationStyle.inline
    )

    searxng = SearXNGClient(searxng_url, max_searches=max_searches_per_request)
    scraper = ScraperClient(scraper_url)
    if llm_model is None:
        raise ValueError("llm_model is required — set via LLM_MODEL env var")
    effective_model = (
        requested_model
        if requested_model and requested_model != "default"
        else llm_model
    )
    llm = LLMClient(llm_base_url, llm_api_key, effective_model)

    try:
        discovered = await _run_answer_discover_and_scrape(
            query=query,
            num_sources=num_sources,
            retrieval_mode=retrieval_mode,
            searxng=searxng,
            scraper=scraper,
            semantic_url=semantic_url,
            llm_base_url=llm_base_url,
            llm_api_key=llm_api_key,
            llm_model=llm_model,
            requested_model=requested_model,
            evidence_budget_chars=evidence_budget_chars,
        )

        context = discovered["context"]
        source_map = discovered["source_map"]

        if not context:
            elapsed = int((time.monotonic() - start) * 1000)
            return {
                "answer": "I was unable to find or scrape any relevant web pages to answer your question.",
                "evidence_coverage": build_evidence([], query, evidence_budget_chars)[
                    "coverage"
                ],
                "sources": [],
                "citations": [],
                "search_type": search_type,
                "latency_ms": elapsed,
                **({"source_contents": {}} if include_source_content else {}),
            }

        # Call LLM — adjust user prompt based on citation style and schema
        if output_schema:
            user_prompt = (
                f"Answer the following question using ONLY the sources provided above.\n\n"
                f"Question: {query}\n\n"
                f"Cite sources using [1], [2], etc. corresponding to the source numbers above."
            )
            answer = await generate_with_context_fallback(
                llm,
                system_prompt=ANSWER_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                context=context,
                context_blocks=discovered.get("context_parts"),
                schema=output_schema,
                stage="answer",
            )
            _validate_json_if_schema(answer, output_schema)
        else:
            user_prompt = _build_answer_user_prompt(query, cs)
            answer, citations = await generate_cited_answer(
                llm,
                system_prompt=ANSWER_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                context=context,
                source_map=source_map,
                context_blocks=discovered.get("context_parts"),
                citation_style=cs,
                stage="answer",
            )

        if output_schema:
            # Structured output is opaque to the Markdown citation grammar.
            citations = []

        elapsed = int((time.monotonic() - start) * 1000)

        evidence_coverage = discovered.get("evidence_coverage", {})
        evidence_coverage["synthesis"] = {
            "mode": "hierarchical" if context_fallback_call_count(llm) else "direct",
            "reduction_calls": context_fallback_call_count(llm),
            "source_text_retained": True,
            "output_truncation_retries": output_truncation_retry_count(llm),
        }
        return {
            "answer": answer,
            "sources": source_map,
            "citations": citations,
            "search_type": search_type,
            "latency_ms": elapsed,
            "evidence_coverage": evidence_coverage,
            **(
                {"source_contents": discovered.get("source_contents", {})}
                if include_source_content
                else {}
            ),
        }
    finally:
        await searxng.close()
        await scraper.close()
        await llm.close()


async def run_answer_stream(
    query: str,
    num_sources: int = 5,
    search_type: str = "auto",
    retrieval_mode: str = "keyword",
    searxng_url: str = "http://searxng:8080",
    scraper_url: str = "http://scraper-svc:8001",
    semantic_url: str = "http://semantic-svc:8003",
    llm_base_url: str = "https://api.openai.com/v1",
    llm_api_key: str = "",
    llm_model: str | None = None,
    requested_model: str | None = None,
    max_searches_per_request: int = 0,
    output_schema: dict | None = None,
    citation_style: Any = None,
    evidence_budget_chars: int | None = DEFAULT_EVIDENCE_CHARS,
    include_source_content: bool = False,
) -> AsyncGenerator[dict[str, Any], None]:
    """Streaming version of run_answer. Yields SSE-suitable dicts.

    Yields:
      {"type": "sources", "sources": [...]} — source list (sent once before tokens)
      {"type": "token", "content": "..."} — individual tokens from the LLM
      {"type": "done", "answer": "...", "citations": [...], "latency_ms": N} — final
      {"type": "error", "content": "..."} — error
    """
    start = time.monotonic()
    validate_evidence_budget(evidence_budget_chars)
    timing = StreamTiming("answer")

    cs = (
        citation_style
        if isinstance(citation_style, CitationStyle)
        else CitationStyle.inline
    )

    searxng = SearXNGClient(searxng_url, max_searches=max_searches_per_request)
    scraper = ScraperClient(scraper_url)
    if llm_model is None:
        raise ValueError("llm_model is required — set via LLM_MODEL env var")
    effective_model = (
        requested_model
        if requested_model and requested_model != "default"
        else llm_model
    )
    llm = LLMClient(llm_base_url, llm_api_key, effective_model)

    try:
        # Step 1: Search (fetch extra results to allow for scrape failures)
        logger.info("Answer (stream): searching for: %s", query)
        if retrieval_mode == "hybrid_vector":
            # Defer web search to the hybrid planner (concurrent web+vector).
            search_results: list[dict] = []
        else:
            search_results, _health = await searxng.search(
                query, limit=num_sources * 2, raise_on_rate_limit=True
            )

        rerank_artifacts: list[SourceArtifact] = []
        if retrieval_mode != "keyword":
            from .rerank import _rerank_answer_sources

            search_results, rerank_artifacts = await _rerank_answer_sources(
                search_results,
                query,
                retrieval_mode,
                semantic_url,
                scraper_url,
                num_sources,
                searxng=searxng,
            )
        target_urls = [r["url"] for r in search_results if r.get("url")]

        # Yield pending sources for progress visibility
        pending_sources = [
            {
                "url": r["url"],
                "title": r.get("title", ""),
                "relevance": r.get("description", ""),
                **search_metadata(r),
            }
            for r in search_results
            if r.get("url")
        ]
        timing.on_first_event()
        yield {"type": "sources_pending", "sources": pending_sources}

        # Step 2: Scrape only missing content, reusing rerank artifacts
        artifacts = await _scrape_answer_sources(
            target_urls, rerank_artifacts, scraper, num_sources
        )

        # Step 3: Build context + citation source map from artifacts
        built = await run_evidence_builder_async(
            _build_answer_context,
            search_results,
            artifacts,
            query,
            evidence_budget_chars,
        )
        context = built["context"]
        source_map = built["source_map"]

        if not context:
            yield {"type": "sources", "sources": []}
            yield {
                "type": "done",
                "answer": "No relevant web pages found.",
                "evidence_coverage": built["evidence_coverage"],
                "citations": [],
                "latency_ms": int((time.monotonic() - start) * 1000),
                **({"source_contents": {}} if include_source_content else {}),
            }
            return

        # Yield sources before streaming tokens
        yield {"type": "sources", "sources": source_map}

        # Step 4: Stream LLM response (or schema-based single call)
        if output_schema:
            user_prompt = (
                f"Answer the following question using ONLY the sources provided above.\n\n"
                f"Question: {query}\n\n"
                f"Cite sources using [1], [2], etc. corresponding to the source numbers above."
            )
            try:
                full_answer = await generate_with_context_fallback(
                    llm,
                    system_prompt=ANSWER_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    context=context,
                    context_blocks=built.get("context_parts"),
                    schema=output_schema,
                    stage="answer",
                )
            except RetryableRateLimitError as exc:
                yield {
                    "type": "error",
                    "classification": "retryable",
                    "retry_after_seconds": exc.retry_after_seconds,
                    "content": exc.detail,
                }
                return
            except ProviderOutputError as exc:
                error_event: ResearchEvent = {
                    "type": "error",
                    "classification": "non_retryable",
                    "content": exc.detail,
                    "error_code": exc.error_code,
                }
                if exc.details:
                    error_event["details"] = exc.details
                yield cast(dict[str, Any], error_event)
                return
            try:
                _validate_json_if_schema(full_answer, output_schema)
            except StructuredOutputError as exc:
                yield {
                    "type": "error",
                    "classification": "non_retryable",
                    "content": exc.detail,
                }
                return
        else:
            user_prompt = _build_answer_user_prompt(query, cs)
            full_answer = ""
            citations = []
            async for event in stream_cited_answer(
                llm,
                system_prompt=ANSWER_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                context=context,
                source_map=source_map,
                context_blocks=built.get("context_parts"),
                citation_style=cs,
                stage="answer",
            ):
                if event["type"] == "token":
                    timing.on_first_token()
                    yield {"type": "token", "content": event["content"]}
                elif event["type"] == "error":
                    yield dict(_research_error_event(event))
                    return
                elif event["type"] == "done":
                    full_answer = event["full_content"]
                    citations = event["citations"]

        if output_schema:
            # Structured output is opaque to the Markdown citation grammar.
            citations = []

        elapsed = int((time.monotonic() - start) * 1000)
        evidence_coverage = built["evidence_coverage"]
        evidence_coverage["synthesis"] = {
            "mode": "hierarchical" if context_fallback_call_count(llm) else "direct",
            "reduction_calls": context_fallback_call_count(llm),
            "source_text_retained": True,
            "output_truncation_retries": output_truncation_retry_count(llm),
        }
        yield {
            "type": "done",
            "answer": full_answer,
            "evidence_coverage": evidence_coverage,
            **(
                {"source_contents": built.get("source_contents", {})}
                if include_source_content
                else {}
            ),
            "citations": citations,
            "latency_ms": elapsed,
        }

    except CitationValidationError as exc:
        yield {
            "type": "error",
            "content": exc.detail,
            "error_code": exc.error_code,
            "classification": "non_retryable",
        }
    finally:
        await searxng.close()
        await scraper.close()
        await llm.close()
