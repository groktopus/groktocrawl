"""Check the configured verifier on two synthetic applicability cases."""

import json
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
from agent.research.claim_report import assess_claim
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
    excluded = capture(
        "current-admin-guide",
        "Quill 2.0 admin guide: scheduled exports require the Enterprise plan. "
        "The shared trial plan cannot schedule exports.",
    )
    contextual = capture("general-guide", "Quill 2.0 supports scheduled exports.")
    documented = capture(
        "update-manual",
        "Vela 5 administrator manual: standard tenants can configure hourly alerts. "
        "Hourly alerts are included in the standard tenant plan by default.",
    )
    cases = (
        ("trial_exclusion", "Shared trial tenants can schedule exports in Quill 2.0.",
         (excluded, contextual), "contradicted", excluded),
        ("documented_support", "Standard tenants can configure hourly alerts in Vela 5.",
         (documented,), "supported", documented),
    )
    budget = ChallengeBudget(
        search_queries=0, fetch_attempts=0, scrape_credits=0,
        model_attempts=1, elapsed_ms=40000,
    )

    client = LLMClient(settings["base"], settings["token"], settings["model"])
    rows = []
    try:
        for label, claim, sources, expected, decisive in cases:
            packet = ChallengePacket(
                scope_id="fixture", research_id="fixture-run", claim_id=label,
                claim_revision=1, policy_version="fixture-policy",
                proposal=ClaimProposal(
                    claim=claim,
                    relevance="A tenant administrator would use the advertised capability.",
                    alternatives=("The capability depends on the assigned tenant plan.",),
                    disconfirming_or_narrowing_evidence="The tenant plan excludes the capability.",
                    obligation=EvidenceObligation(
                        authority="Current administrator manual",
                        temporal_scope="The claimed version",
                        applicability="The claimed tenant plan",
                        independence="Identify common origin.",
                    ),
                ),
                budget=budget,
                evidence=sources,
            )
            route = VerifierRoute(
                name="approved-verifier", expected_model=settings["expected_model"],
                response_format="json_schema_passage_roles",
            )
            attempt = await verify_challenge(
                client, packet, route=route, generator_models=frozenset(),
                non_model_generator=True,
            )
            finding = assess_claim(packet, attempt)
            cites_decisive = any(
                item.passage_id == decisive.passages[0].passage_id
                for item in finding.passages
            )
            matches_model = attempt.resolved_model == settings["expected_model"]
            rows.append({
                "case": label,
                "status": attempt.status,
                "validation_stage": attempt.invalid_output_stage,
                "disposition": finding.disposition,
                "cites_decisive_passage": cites_decisive,
                "model_identity_matches": matches_model,
                "passed": attempt.status == "assessed" and matches_model
                          and finding.disposition == expected and cites_decisive,
                "input_tokens": attempt.input_tokens,
                "output_tokens": attempt.output_tokens,
                "elapsed_ms": attempt.elapsed_ms,
            })
    finally:
        await client.close()
    print(json.dumps({"rows": rows}, sort_keys=True))


asyncio.run(run())
"""


if __name__ == "__main__":
    artifact = Path("m13-verifier-format-smoke.json")
    run_model_probe(PROBE, os.environ["M13_VERIFIER_RESOLVED"], artifact)
    if not all(row["passed"] for row in json.loads(artifact.read_text())["rows"]):
        raise RuntimeError(
            "The configured verifier failed a synthetic applicability case"
        )
