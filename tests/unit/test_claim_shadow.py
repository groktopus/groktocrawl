import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from agent.experimental.knowledge import text_digest
from agent.experimental.source_scope import SourceScope
from agent.llm import LLMClient, LLMCompletion
from agent.research.claim_challenge import ChallengeBudget
from agent.research.claim_retrieval import FollowupCapture
from agent.research.claim_shadow import ShadowAdapters, ShadowJob, run_shadow_challenge
from agent.research.claim_verifier import VerifierRoute
from agent.searxng_client import SearchHealth

PREVIEW_NOTE = "Version 2 remains in preview and is limited to selected tenants."
BASELINE = "The vendor's announcement says Version 2 is available."
QUESTION = "Is Version 2 generally available?"
PROPOSAL = {
    "claim": "Version 2 is generally available.",
    "relevance": "Availability determines who can adopt the release.",
    "alternatives": ["Version 2 is available by invitation."],
    "disconfirming_or_narrowing_evidence": "Versioned preview notes with an exception.",
    "obligation": {
        "authority": "Release notes",
        "temporal_scope": "Version 2",
        "applicability": "All eligible tenants",
        "independence": "Track the publisher.",
    },
}


@pytest.fixture
def job():
    return ShadowJob(
        objective=QUESTION,
        scope_id="fixture",
        research_id="isolated-run",
        policy_version="shadow-v1",
        source_scope=SourceScope(),
        baseline_captures=(
            FollowupCapture(
                "https://example.test/announcements",
                BASELINE,
                "first-pass",
                text_digest(BASELINE),
                search_ids=["initial-search"],
            ),
        ),
        budget=ChallengeBudget(
            search_queries=1,
            fetch_attempts=1,
            scrape_credits=1,
            model_attempts=2,
            elapsed_ms=5_000,
        ),
        arm="targeted_followup",
        ordinary_queries=("Version 2 overview",),
    )


@pytest.fixture
def adapters():
    planner = AsyncMock(spec=LLMClient)
    planner.model = "planner-alias"
    planner.generate_with_provenance.return_value = LLMCompletion(
        json.dumps(
            {"schema_version": "claim-challenge-proposals/1", "proposals": [PROPOSAL]}
        ),
        resolved_model="planner-actual",
    )
    verifier = AsyncMock(spec=LLMClient)
    verifier.model = "verifier-alias"

    async def assess(**kwargs):
        packet = json.loads(kwargs["user_prompt"])
        assert set(packet) == {"claim", "obligation", "evidence"}
        decisive = [
            e["span_id"] for e in packet["evidence"] if "selected tenants" in e["text"]
        ]
        return LLMCompletion(
            json.dumps(
                {
                    "schema_version": "claim-challenge-verdict/1",
                    "verdict": "contradicted" if decisive else "insufficient",
                    "evidence_span_ids": decisive,
                    "contradiction_span_ids": decisive,
                    "confidence": 90,
                    "reason": "Release scope checked against the available evidence.",
                }
            ),
            resolved_model="verifier-actual",
        )

    async def search(query, _limit):
        url = "https://example.test/announcements"
        if "exception" in query:
            url = "https://example.test/release-notes"
        return [{"url": url}], SearchHealth()

    async def fetch(_url):
        return {"success": True, "data": {"markdown": PREVIEW_NOTE}}

    verifier.generate_with_provenance.side_effect = assess
    return ShadowAdapters(
        planner=planner,
        verifier=verifier,
        verifier_route=VerifierRoute(
            name="isolated-review", expected_model="verifier-actual"
        ),
        search=AsyncMock(side_effect=search),
        fetch=AsyncMock(side_effect=fetch),
    )


@pytest.mark.asyncio
async def test_paired_shadow_arms_share_input_and_detect_a_targeted_contradiction(
    job, adapters
):
    targeted = await run_shadow_challenge(job, adapters)
    ordinary = await run_shadow_challenge(
        replace(job, arm="ordinary_followup"), adapters, shared_plan=targeted.plan
    )
    assert targeted.outcome == ordinary.outcome == "complete"
    assert targeted.followup is not None and ordinary.followup is not None
    assert targeted.followup.queries_started == ordinary.followup.queries_started == 1
    assert targeted.followup.fetch_attempts == 1
    assert ordinary.followup.fetch_attempts == 0
    assert targeted.model_attempts_reserved == 2
    assert ordinary.model_attempts_reserved == 1
    assert ordinary.used_shared_plan
    assert targeted.assessments[0].finding.disposition == "contradicted"
    assert targeted.assessments[0].finding.passages[0].quote == PREVIEW_NOTE
    assert ordinary.assessments[0].finding.disposition == "unresolved"
    adapters.planner.generate_with_provenance.assert_awaited_once()
    assert job.baseline_captures[0].discovered_urls == []


@pytest.mark.asyncio
async def test_reused_plan_cannot_cross_to_a_different_first_pass_input(job, adapters):
    fixed = await run_shadow_challenge(replace(job, arm="fixed_packet"), adapters)
    with pytest.raises(ValueError, match="different first-pass input"):
        await run_shadow_challenge(
            replace(job, objective="different question"),
            adapters,
            shared_plan=fixed.plan,
        )
    adapters.search.assert_not_awaited()
    adapters.fetch.assert_not_awaited()
    adapters.verifier.generate_with_provenance.assert_awaited_once()


@pytest.mark.asyncio
async def test_model_budget_and_unknown_generator_never_produce_support(job, adapters):
    capped = await run_shadow_challenge(
        replace(
            job,
            arm="fixed_packet",
            budget=job.budget.model_copy(update={"model_attempts": 1}),
        ),
        adapters,
    )
    assert capped.outcome == "budget"
    assert capped.assessments == []
    adapters.verifier.generate_with_provenance.assert_not_awaited()

    assert capped.plan is not None
    unknown = await run_shadow_challenge(
        replace(job, arm="fixed_packet"),
        adapters,
        shared_plan=capped.plan.model_copy(update={"resolved_model": None}),
    )
    assert unknown.assessments[0].finding.disposition == "unresolved"
    adapters.verifier.generate_with_provenance.assert_not_awaited()


@pytest.mark.asyncio
async def test_global_deadline_excludes_partial_decisions(job, adapters):
    async def stall(*args):
        await asyncio.Future()

    adapters.search.side_effect = stall
    result = await run_shadow_challenge(
        replace(job, budget=job.budget.model_copy(update={"elapsed_ms": 40})), adapters
    )
    assert result.outcome == "deadline"
    assert result.assessments == []
    adapters.verifier.generate_with_provenance.assert_not_awaited()
