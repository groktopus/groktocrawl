"""Exercise the exact component image without a search or model connection."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

from agent.experimental.knowledge import text_digest
from agent.experimental.source_scope import SourceScope
from agent.llm import LLMClient, LLMCompletion
from agent.research.claim_challenge import ChallengeBudget, ClaimProposal, EvidenceObligation
from agent.research.claim_planner import ClaimPlanResult, claim_plan_input_digest
from agent.research.claim_retrieval import FollowupCapture
from agent.research.claim_shadow import ShadowAdapters, ShadowJob, run_shadow_challenge
from agent.research.claim_shadow_store import ShadowReceiptBundle
from agent.research.claim_verifier import VerifierRoute
from scripts.m13_fixed_control import run_fixed_control


async def main():
    text = "The public release is available only to invited accounts."
    query = "Who can access the release?"
    capture = FollowupCapture(
        "https://example.test/release", text, "first-pass", text_digest(text),
        search_ids=["first-search"],
    )
    job = ShadowJob(
        objective=query, scope_id="offline-overlay", research_id="fixture",
        policy_version="fixture-1", source_scope=SourceScope(),
        baseline_captures=(capture,), budget=ChallengeBudget(
            search_queries=1, fetch_attempts=1, scrape_credits=1,
            model_attempts=3, elapsed_ms=2000,
        ), arm="fixed_packet",
    )
    plan = ClaimPlanResult(
        status="proposed", input_digest=claim_plan_input_digest(query, text),
        resolved_model="ordinary-fixture", proposals=(
            ClaimProposal(
                claim="Everyone can access the release.",
                relevance="Eligibility affects the answer.",
                alternatives=("Access is limited to invited accounts.",),
                disconfirming_or_narrowing_evidence="An authoritative eligibility exception.",
                obligation=EvidenceObligation(
                    authority="Public release notes", temporal_scope="Current release",
                    applicability="Invited accounts", independence="Original publisher",
                ),
            ),
        ),
    )
    disallowed = AsyncMock(side_effect=AssertionError("Offline fixture made a provider call"))
    ordinary = AsyncMock(spec=LLMClient)
    ordinary.generate_with_provenance.return_value = LLMCompletion(
        "The release is limited to invited accounts.", resolved_model="ordinary-fixture"
    )
    adapters = ShadowAdapters(
        planner=disallowed, verifier=disallowed,
        verifier_route=VerifierRoute(name="fixture", expected_model="verifier-fixture"),
        search=disallowed, fetch=disallowed,
    )
    prepared = await run_shadow_challenge(job, adapters, shared_plan=plan, prepare_only=True)
    bundle = ShadowReceiptBundle(job=job, result=prepared)
    assert prepared.used_shared_plan and len(prepared.prepared_packets) == 1
    with TemporaryDirectory() as temp:
        out = Path(temp) / "control"
        assert await run_fixed_control(bundle, ordinary, out) == "complete"
        receipt = json.loads((out / "control.json").read_bytes())
        assert receipt["packet_digests"] == [prepared.prepared_packets[0].input_digest()]
    disallowed.assert_not_awaited()
    ordinary.generate_with_provenance.assert_awaited_once()
    print("Exact component overlay accepted a packet bound to a retained plan without provider traffic.")


asyncio.run(main())
