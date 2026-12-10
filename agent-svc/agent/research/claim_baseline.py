"""Prepare paired shadow inputs from one capped, ordinary deep research run."""

import asyncio
import time
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from ..experimental.knowledge import Identity, Text
from ..experimental.knowledge_context import Count, StrictRecord
from ..experimental.source_scope import SourceScope
from ..llm import ProviderCall, collect_provider_calls
from ..outputs.service import defer_source_capture
from .claim_challenge import ChallengeBudget
from .claim_planner import ClaimPlanResult
from .claim_retrieval import FirstPassSnapshot
from .claim_shadow import ShadowJob
from .loop import run_research


class BaselineAllocation(StrictRecord):
    schema_version: Literal["claim-baseline-allocation/1"]
    objective: Text
    scope_id: Identity
    research_id: Identity
    policy_version: Identity
    total_searches: Annotated[int, Field(ge=1, le=50)]
    preparation_search_limit: Annotated[int, Field(ge=1, le=50)] | None = None
    reuse_combined_first_pass: bool = False
    reuse_combined_claim_plan: bool = False
    total_credits: Annotated[int, Field(ge=1, le=100)]
    deadline_ms: Annotated[int, Field(ge=1, le=300_000)]
    followup: ChallengeBudget

    @model_validator(mode="after")
    def reserve_followup_searches(self) -> Self:
        if self.reuse_combined_claim_plan and not self.reuse_combined_first_pass:
            raise ValueError(
                "combined claim-plan reuse requires combined first-pass reuse"
            )
        if self.reuse_combined_first_pass and self.preparation_search_limit is not None:
            raise ValueError(
                "combined first-pass reuse has no separate preparation search"
            )
        if (
            self.preparation_search_limit is not None
            and self.preparation_search_limit + self.followup.search_queries
            > self.total_searches
        ):
            raise ValueError(
                "preparation search limit must preserve the follow-up allowance"
            )
        return self


@dataclass(frozen=True)
class BaselineProviders:
    llm_url: str
    llm_key: str
    llm_model: str
    search_url: str
    scraper_url: str


class BaselinePreparation(StrictRecord):
    schema_version: Literal["claim-baseline-preparation/1"] = (
        "claim-baseline-preparation/1"
    )
    allocation: BaselineAllocation
    ordinary_job: ShadowJob | None = None
    first_pass: FirstPassSnapshot | None = None
    outcome: Literal["complete", "unavailable", "deadline"]
    control: dict[str, Any] | None = None
    elapsed_ms: Count
    first_pass_elapsed_ms: Count | None = None
    combined_claim_plan: ClaimPlanResult | None = None
    provider_calls: tuple[ProviderCall, ...] = ()


async def prepare_shadow_baseline(
    allocation: BaselineAllocation, providers: BaselineProviders
) -> BaselinePreparation:
    """Capture ordinary deep research and preserve its unmodified result."""
    if allocation.reuse_combined_first_pass:
        raise ValueError("this allocation requires a retained combined first pass")
    started = time.monotonic()
    first_pass: FirstPassSnapshot | None = None
    first_pass_elapsed: int | None = None
    ordinary_queries: tuple[str, ...] = ()

    async def observe_first(snapshot: FirstPassSnapshot) -> None:
        nonlocal first_pass, first_pass_elapsed
        first_pass = snapshot
        first_pass_elapsed = elapsed()

    async def observe_gap(queries: tuple[str, ...]) -> None:
        nonlocal ordinary_queries
        ordinary_queries = queries

    def elapsed() -> int:
        return int((time.monotonic() - started) * 1_000)

    provider_calls: list[ProviderCall] = []
    try:
        async with asyncio.timeout(allocation.deadline_ms / 1_000):
            # The benchmark process has no ordinary output routing. This also
            # suppresses automatic source capture if a caller happens to bind it.
            with defer_source_capture(), collect_provider_calls() as provider_calls:
                control = await run_research(
                    allocation.objective,
                    search_type="deep",
                    llm_base_url=providers.llm_url,
                    llm_api_key=providers.llm_key,
                    llm_model=providers.llm_model,
                    searxng_url=providers.search_url,
                    scraper_url=providers.scraper_url,
                    max_searches_per_request=(
                        allocation.preparation_search_limit or allocation.total_searches
                    ),
                    max_credits=allocation.total_credits,
                    first_pass_observer=observe_first,
                    gap_plan_observer=observe_gap,
                )
    except TimeoutError:
        return BaselinePreparation(
            allocation=allocation,
            first_pass=first_pass,
            outcome="deadline",
            elapsed_ms=elapsed(),
            provider_calls=tuple(provider_calls),
        )
    if first_pass is None or first_pass_elapsed is None or not first_pass.captures:
        return BaselinePreparation(
            allocation=allocation,
            first_pass=first_pass,
            outcome="unavailable",
            control=control,
            elapsed_ms=elapsed(),
            provider_calls=tuple(provider_calls),
        )

    return bind_shadow_baseline(
        allocation,
        first_pass,
        ordinary_queries,
        first_pass_elapsed_ms=first_pass_elapsed,
        elapsed_ms=elapsed(),
        control=control,
        provider_calls=tuple(provider_calls),
    )


def bind_shadow_baseline(
    allocation: BaselineAllocation,
    first_pass: FirstPassSnapshot,
    ordinary_queries: tuple[str, ...],
    *,
    first_pass_elapsed_ms: int,
    elapsed_ms: int,
    control: dict[str, Any],
    provider_calls: tuple[ProviderCall, ...] = (),
    combined_claim_plan: ClaimPlanResult | None = None,
) -> BaselinePreparation:
    """Bind the discovery arms to one measured ordinary first pass."""
    granted = allocation.followup
    search_remaining = max(0, allocation.total_searches - first_pass.search_attempts)
    credit_remaining = max(0, allocation.total_credits - first_pass.credits_used)
    followup = ChallengeBudget(
        search_queries=min(granted.search_queries, search_remaining),
        fetch_attempts=min(granted.fetch_attempts, credit_remaining),
        scrape_credits=min(granted.scrape_credits, credit_remaining),
        model_attempts=granted.model_attempts,
        elapsed_ms=min(
            granted.elapsed_ms, max(0, allocation.deadline_ms - first_pass_elapsed_ms)
        ),
    )
    return BaselinePreparation(
        allocation=allocation,
        ordinary_job=ShadowJob(
            objective=allocation.objective,
            scope_id=allocation.scope_id,
            research_id=allocation.research_id,
            policy_version=allocation.policy_version,
            source_scope=SourceScope(),
            baseline_captures=first_pass.captures,
            budget=followup,
            arm="ordinary_followup",
            ordinary_queries=ordinary_queries,
        ),
        first_pass=first_pass,
        first_pass_elapsed_ms=first_pass_elapsed_ms,
        outcome="complete",
        control=control,
        combined_claim_plan=combined_claim_plan,
        elapsed_ms=elapsed_ms,
        provider_calls=provider_calls,
    )
