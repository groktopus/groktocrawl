"""Run one isolated claim challenge arm against retained first-pass captures."""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Literal

from ..cancel import raise_if_cancelled
from ..experimental.knowledge import text_digest
from ..experimental.source_scope import SourceScope, canonical_source_url
from ..llm import LLMClient
from ..outputs.service import defer_source_capture
from .claim_challenge import MAX_CHALLENGE_CLAIMS, ChallengeBudget, ChallengePacket
from .claim_planner import ClaimPlanResult, claim_plan_input_digest, propose_challenges
from .claim_report import ClaimFinding, assess_claim
from .claim_retrieval import (
    MAX_CAPTURE_CHARS,
    Fetch,
    FollowupCapture,
    FollowupResult,
    Search,
    challenge_queries,
    followup_passages,
    retrieve_followup,
)
from .claim_verifier import VerifierAttempt, VerifierRoute, verify_challenge

_MAX_FIRST_PASS_CAPTURES = 20
_MAX_PLANNER_EVIDENCE_CHARS = 10_000
Arm = Literal["fixed_packet", "ordinary_followup", "targeted_followup"]
Outcome = Literal["complete", "scope", "budget", "deadline", "unavailable_plan"]


@dataclass(frozen=True)
class ShadowJob:
    objective: str
    scope_id: str
    research_id: str
    policy_version: str
    source_scope: SourceScope
    baseline_captures: tuple[FollowupCapture, ...]
    budget: ChallengeBudget
    arm: Arm
    ordinary_queries: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShadowAdapters:
    planner: LLMClient
    verifier: LLMClient
    verifier_route: VerifierRoute
    search: Search
    fetch: Fetch
    strict_planner_schema: bool = False


@dataclass(frozen=True)
class ShadowAssessment:
    packet: ChallengePacket
    attempt: VerifierAttempt
    finding: ClaimFinding


@dataclass
class ShadowRun:
    """Internal evidence for the isolated harness. Never produces an API response."""

    arm: Arm
    outcome: Outcome = "complete"
    plan: ClaimPlanResult | None = None
    followup: FollowupResult | None = None
    assessments: list[ShadowAssessment] = field(default_factory=list)
    model_attempts_reserved: int = 0
    elapsed_ms: int = 0
    used_shared_plan: bool = False
    prepared_packets: list[ChallengePacket] = field(default_factory=list)


def _validate_baseline(job: ShadowJob) -> None:
    captures = job.baseline_captures
    if not 1 <= len(captures) <= _MAX_FIRST_PASS_CAPTURES:
        raise ValueError("shadow job needs a bounded first-pass capture set")
    if len({capture.snapshot_id for capture in captures}) != len(captures):
        raise ValueError("first-pass capture IDs must be unique")
    for capture in captures:
        if (
            not capture.text.strip()
            or len(capture.text) > MAX_CAPTURE_CHARS
            or capture.digest != text_digest(capture.text)
            or not capture.search_ids
            or not job.source_scope.permits_url(canonical_source_url(capture.url))
        ):
            raise ValueError(
                "first-pass capture is outside the shadow evidence contract"
            )


async def run_shadow_challenge(
    job: ShadowJob,
    adapters: ShadowAdapters,
    *,
    shared_plan: ClaimPlanResult | None = None,
    prepare_only: bool = False,
    parallel_verification: bool = False,
    non_model_generator: bool = False,
) -> ShadowRun:
    """Compose all shadow stages under one absolute deadline and call allowance.

    The harness binds the same retained input and proposal plan to the discovery
    arms. A reused plan avoids dispatching or billing the planner again. The
    supplied search/fetch adapters must already be approved for the experiment.
    The result belongs to the isolated evidence harness, including partial work.
    """
    if prepare_only and job.arm != "fixed_packet":
        raise ValueError("only the fixed-packet arm can prepare packets")
    result = ShadowRun(arm=job.arm, used_shared_plan=shared_plan is not None)
    if job.source_scope.constrained:
        result.outcome = "scope"
        return result
    if not job.budget.elapsed_ms or not job.budget.model_attempts:
        result.outcome = "budget"
        return result

    started = time.monotonic()
    overall_seconds = job.budget.elapsed_ms / 1_000
    verification_tasks: list[asyncio.Task[ShadowAssessment]] = []
    retrieving_followup = False

    async def assess_packet(
        packet: ChallengePacket, generators: frozenset[str]
    ) -> ShadowAssessment:
        attempt = await verify_challenge(
            adapters.verifier,
            packet,
            route=adapters.verifier_route,
            generator_models=generators,
            non_model_generator=non_model_generator,
        )
        return ShadowAssessment(packet, attempt, assess_claim(packet, attempt))

    def remaining_budget() -> ChallengeBudget:
        return job.budget.model_copy(
            update={
                "model_attempts": max(
                    0, job.budget.model_attempts - result.model_attempts_reserved
                ),
                "elapsed_ms": max(
                    0, int((overall_seconds - (time.monotonic() - started)) * 1_000)
                ),
            }
        )

    try:
        async with asyncio.timeout(overall_seconds):
            raise_if_cancelled()
            _validate_baseline(job)
            base = list(job.baseline_captures)
            baseline_evidence = await followup_passages(
                base,
                scope_id=job.scope_id,
                research_id=job.research_id,
                query=job.objective,
                chars=_MAX_PLANNER_EVIDENCE_CHARS,
            )
            planner_context = "\n\n".join(
                passage.quote
                for evidence in baseline_evidence
                for passage in evidence.passages
            )
            if shared_plan is None:
                remaining = remaining_budget()
                result.model_attempts_reserved += int(bool(remaining.elapsed_ms))
                result.plan = await propose_challenges(
                    adapters.planner,
                    query=job.objective,
                    first_pass_evidence=planner_context,
                    budget=remaining,
                    strict_schema=adapters.strict_planner_schema,
                )
            else:
                if shared_plan.input_digest != claim_plan_input_digest(
                    job.objective, planner_context
                ):
                    raise ValueError("shared plan refers to different first-pass input")
                result.plan = shared_plan
            if result.plan.status != "proposed" or not result.plan.proposals:
                result.outcome = (
                    "deadline"
                    if result.plan.status == "deadline"
                    else "unavailable_plan"
                )
                return result

            proposals = result.plan.proposals[:MAX_CHALLENGE_CLAIMS]
            if job.arm != "fixed_packet":
                queries = (
                    job.ordinary_queries
                    if job.arm == "ordinary_followup"
                    else tuple(
                        q for proposal in proposals for q in challenge_queries(proposal)
                    )
                )
                result.followup = FollowupResult()
                retrieving_followup = True
                with defer_source_capture():
                    await retrieve_followup(
                        queries,
                        budget=remaining_budget(),
                        scope=job.source_scope,
                        existing=job.baseline_captures,
                        search=adapters.search,
                        fetch=adapters.fetch,
                        result=result.followup,
                    )
                retrieving_followup = False
                if result.followup.stop_reason == "deadline":
                    result.outcome = "deadline"
                    return result
                base.extend(result.followup.captures)

            generator = result.plan.resolved_model
            generators = frozenset({generator}) if generator else frozenset()
            for i, proposal in enumerate(proposals):
                raise_if_cancelled()
                remaining = remaining_budget()
                if not remaining.model_attempts:
                    result.outcome = "budget"
                    break
                if not remaining.elapsed_ms:
                    result.outcome = "deadline"
                    break
                evidence = await followup_passages(
                    base,
                    scope_id=job.scope_id,
                    research_id=job.research_id,
                    query=f"{proposal.claim} {proposal.disconfirming_or_narrowing_evidence}",
                )
                packet = ChallengePacket(
                    scope_id=job.scope_id,
                    research_id=job.research_id,
                    claim_id=f"claim-{i + 1}",
                    claim_revision=1,
                    proposal=proposal,
                    policy_version=job.policy_version,
                    budget=job.budget,
                    evidence=evidence,
                )
                result.model_attempts_reserved += 1
                if prepare_only:
                    result.prepared_packets.append(packet)
                    continue
                if parallel_verification:
                    verification_tasks.append(
                        asyncio.create_task(assess_packet(packet, generators))
                    )
                else:
                    result.assessments.append(await assess_packet(packet, generators))
            if verification_tasks:
                await asyncio.gather(*verification_tasks)
    except TimeoutError:
        result.outcome = "deadline"
        if retrieving_followup and result.followup is not None:
            result.followup.stop_reason = "deadline"
    finally:
        if verification_tasks:
            for task in verification_tasks:
                task.cancel()
            settled = await asyncio.gather(*verification_tasks, return_exceptions=True)
            # Keep completed assessments in proposal order after a deadline.
            result.assessments.extend(
                item for item in settled if isinstance(item, ShadowAssessment)
            )
        result.elapsed_ms = int((time.monotonic() - started) * 1_000)
    return result


async def assess_prepared_fixed_packets(
    job: ShadowJob,
    prepared: ShadowRun,
    adapters: ShadowAdapters,
    *,
    non_model_generator: bool = False,
) -> ShadowRun:
    """Assess the sealed inputs without recomputing the plan or passages."""
    if (
        job.arm != "fixed_packet"
        or prepared.arm != job.arm
        or prepared.outcome != "complete"
        or prepared.plan is None
        or not prepared.prepared_packets
    ):
        raise ValueError("fixed treatment requires a complete packet preparation")
    result = ShadowRun(
        arm=job.arm, plan=prepared.plan, used_shared_plan=prepared.used_shared_plan
    )
    generator = prepared.plan.resolved_model
    generators = frozenset({generator}) if generator else frozenset()
    time_left = max(0, job.budget.elapsed_ms - prepared.elapsed_ms)
    if not time_left:
        result.outcome = "deadline"
        return result
    started = time.monotonic()
    planner_attempts = prepared.model_attempts_reserved - len(prepared.prepared_packets)
    result.model_attempts_reserved = planner_attempts
    try:
        async with asyncio.timeout(time_left / 1000):
            for packet in prepared.prepared_packets:
                raise_if_cancelled()
                result.model_attempts_reserved += 1
                attempt = await verify_challenge(
                    adapters.verifier,
                    packet,
                    route=adapters.verifier_route,
                    generator_models=generators,
                    non_model_generator=non_model_generator,
                )
                result.assessments.append(
                    ShadowAssessment(packet, attempt, assess_claim(packet, attempt))
                )
    except TimeoutError:
        result.outcome = "deadline"
    finally:
        result.elapsed_ms = prepared.elapsed_ms + int(
            (time.monotonic() - started) * 1000
        )
    return result
