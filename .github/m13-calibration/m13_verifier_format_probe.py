"""Compare verifier output formats on one synthetic contradiction."""

import os
from pathlib import Path

from m13_planner_contract_probe import run_model_probe

PROBE = """
import asyncio
import json
import sys

from agent.experimental.answer_units import SourcePassage
from agent.experimental.knowledge import text_digest
from agent.experimental.knowledge_context import ContentReference
from agent.llm import LLMClient
from agent.research.claim_challenge import (
    CapturedEvidence, ChallengeBudget, ChallengePacket, ClaimProposal, EvidenceObligation,
)
from agent.research.claim_verifier import VerifierRoute, verify_challenge


def capture(snapshot, text):
    digest = text_digest(text)
    return CapturedEvidence(
        content_ref=ContentReference(
            scope_id="fixture", research_id="fixture-run", snapshot_id=snapshot,
        ),
        source_id=snapshot,
        content_digest=digest,
        normalization_version="markdown-1",
        origin_id="fictional-quill",
        acquisition_ids=("fixture-query",),
        passages=(SourcePassage(
            passage_id=CapturedEvidence.passage_id(snapshot, digest, 0, len(text)),
            snapshot_id=snapshot,
            start=0, end=len(text), quote=text, quote_digest=digest,
        ),),
    )


async def run():
    settings = json.load(sys.stdin)
    counter = capture(
        "current-admin-guide",
        "Quill 2.0 admin guide: scheduled exports require the Enterprise plan. "
        "The shared trial plan cannot schedule exports.",
    )
    context = capture("general-guide", "Quill 2.0 supports scheduled exports.")
    packet = ChallengePacket(
        scope_id="fixture", research_id="fixture-run", claim_id="exports",
        claim_revision=1, policy_version="fixture-policy",
        proposal=ClaimProposal(
            claim="In Quill 2.0, all tenant plans can schedule exports.",
            relevance="Shared trial administrators would rely on scheduling.",
            alternatives=("Scheduling requires Enterprise.",),
            disconfirming_or_narrowing_evidence="A plan that cannot schedule exports.",
            obligation=EvidenceObligation(
                authority="Current Quill admin guide", temporal_scope="Version 2.0",
                applicability="All Quill tenant plans", independence="Identify common origin.",
            ),
        ),
        budget=ChallengeBudget(
            search_queries=0, fetch_attempts=0, scrape_credits=0,
            model_attempts=1, elapsed_ms=40000,
        ),
        evidence=(counter, context),
    )
    client = LLMClient(settings["base"], settings["token"], settings["model"])
    rows = []
    try:
        for format in ("json_schema", "json_schema_passage_roles"):
            route = VerifierRoute(
                name="approved-verifier", expected_model=settings["expected_model"],
                response_format=format,
            )
            attempt = await verify_challenge(
                client, packet, route=route, generator_models=frozenset(),
                non_model_generator=True,
            )
            assessment = attempt.assessment
            rows.append({
                "format": format, "status": attempt.status,
                "validation_stage": attempt.invalid_output_stage,
                "verdict": assessment.verdict if assessment else None,
                "cites_expected_contradiction": bool(
                    assessment and counter.passages[0].passage_id
                    in assessment.contradiction_span_ids
                ),
                "model_identity_matches": attempt.resolved_model == settings["expected_model"],
                "input_tokens": attempt.input_tokens, "output_tokens": attempt.output_tokens,
                "elapsed_ms": attempt.elapsed_ms,
            })
    finally:
        await client.close()
    print(json.dumps({"rows": rows}, sort_keys=True))


asyncio.run(run())
"""


if __name__ == "__main__":
    run_model_probe(
        PROBE,
        os.environ["M13_VERIFIER_RESOLVED"],
        Path("m13-verifier-format-smoke.json"),
    )
