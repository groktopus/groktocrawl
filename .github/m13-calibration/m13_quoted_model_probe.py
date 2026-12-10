"""Smoke-test one planner and one verifier call on synthetic data."""

import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = """
import asyncio
import hashlib
import json
import sys
import time

from agent.experimental.answer_units import SourcePassage
from agent.experimental.knowledge import text_digest
from agent.experimental.knowledge_context import ContentReference
from agent.llm import LLMClient
from agent.research.claim_challenge import (
    CapturedEvidence, ChallengeBudget, ChallengePacket, ClaimProposal, EvidenceObligation,
)
from agent.research.claim_planner import propose_challenges
from agent.research.claim_verifier import VerifierRoute, verify_challenge

FIXTURE = (
    "Aurora library release notice, version 2.1, current deployment scope. "
    "This release is available to approved preview tenants. The current release is "
    "not generally available. General availability has not been scheduled."
)

def packet(budget):
    digest = text_digest(FIXTURE)
    return ChallengePacket(
        scope_id="smoke-test", research_id="public-fixture", claim_id="availability",
        claim_revision=1, policy_version="model-contract-smoke-1", budget=budget,
        proposal=ClaimProposal(
            claim="Aurora library 2.1 is generally available.",
            relevance="Availability determines who can install it.",
            alternatives=("Preview tenants only.",),
            disconfirming_or_narrowing_evidence="A published notice restricting eligibility.",
            obligation=EvidenceObligation(
                authority="The publisher release notice", temporal_scope="Current 2.1 release",
                applicability="Deployment eligibility", independence="Use the primary source.",
            ),
        ),
        evidence=(CapturedEvidence(
            content_ref=ContentReference(
                scope_id="smoke-test", research_id="public-fixture", snapshot_id="current-release",
            ),
            source_id="synthetic-release-notice", content_digest=digest,
            normalization_version="markdown-1", origin_id="synthetic-publisher",
            acquisition_ids=("synthetic-input",),
            passages=(SourcePassage(
                passage_id=CapturedEvidence.passage_id("current-release", digest, 0, len(FIXTURE)),
                snapshot_id="current-release", start=0, end=len(FIXTURE),
                quote=FIXTURE, quote_digest=digest,
            ),),
        ),),
    )

async def examine(params):
    budget = ChallengeBudget(search_queries=0, fetch_attempts=0, scrape_credits=0,
                             model_attempts=1, elapsed_ms=25000)
    planner = LLMClient(params["base"], params["token"], params["planner"])
    verifier = LLMClient(params["base"], params["token"], params["verifier"])
    started = time.monotonic()
    try:
        plan = await propose_challenges(
            planner, query="Which tenants can install Aurora library 2.1?",
            first_pass_evidence=FIXTURE, budget=budget,
        )
        planned_ms = round((time.monotonic() - started) * 1000)
        if plan.status != "proposed":
            return {
                "planner_status": plan.status, "planner_validation_stage": plan.invalid_output_stage,
                "planner_elapsed_ms": planned_ms, "verifier_status": "not_dispatched",
                "synthetic_contradiction_recognized": False,
            }
        assessment = await verify_challenge(
            verifier, packet(budget),
            route=VerifierRoute(name="authorized-smoke-route", expected_model=params["resolved_verifier"]),
            generator_models=frozenset({plan.resolved_model}) if plan.resolved_model else frozenset(),
        )
    finally:
        await planner.close()
        await verifier.close()
    return {
        "planner_status": plan.status, "planner_validation_stage": plan.invalid_output_stage,
        "planner_elapsed_ms": planned_ms,
        "verifier_status": assessment.status,
        "returned_distinct_model": bool(plan.resolved_model and assessment.resolved_model)
            and plan.resolved_model != assessment.resolved_model,
        "verifier_returned_requested_alias": assessment.resolved_model == params["verifier"],
        "returned_verifier_identity_sha256": hashlib.sha256(assessment.resolved_model.encode()).hexdigest()
            if assessment.resolved_model else None,
        "verifier_validation_stage": assessment.invalid_output_stage,
        "verifier_elapsed_ms": assessment.elapsed_ms,
        "synthetic_contradiction_recognized": assessment.assessment is not None
            and assessment.assessment.verdict == "contradicted",
    }

print(json.dumps(asyncio.run(examine(json.load(sys.stdin)))))
"""


def run():
    image = os.environ["M13_CANDIDATE_IMAGE"]
    prefix = f"m13-contract-{os.environ['GITHUB_RUN_ID']}"
    module = "scripts.m13_quoted_calibration_meter"
    planner = os.environ["M13_MODEL_ALIAS"]
    verifier = os.environ["M13_VERIFIER_ALIAS"]
    if not planner or not verifier or planner == verifier:
        raise ValueError("Smoke test requires distinct configured model routes")
    result = {"runtime_status": "unavailable"}
    with (
        TemporaryDirectory(prefix="m13-contract-") as path,
        Window(prefix, "fixture", Path(path)) as window,
    ):
        volume, _ = window.seed_volume("ledger", image)
        name = window.name("model-meter")
        window.broker(
            "model-meter",
            image,
            module,
            {
                "GROKTOCRAWL_M13_PROVIDER_URL": os.environ["M13_MODEL_BASE"],
                "GROKTOCRAWL_M13_PROVIDER_KEY": os.environ["M13_MODEL_KEY"],
                "GROKTOCRAWL_M13_METER_KEY": window.model_key,
            },
            (
                "serve",
                "--ledger",
                "/proof",
                "--bind-host",
                "0.0.0.0",
                "--port",
                "19101",
                "--model",
                planner,
                "--model",
                verifier,
                "--max-calls",
                "2",
            ),
            volume,
        )
        docker(
            "run",
            "--rm",
            "--network",
            window.private,
            *RESTRICTIONS,
            "--entrypoint",
            "python",
            image,
            "-c",
            READY,
            name,
            "19101",
        )
        try:
            result = json.loads(
                docker(
                    "run",
                    "-i",
                    "--rm",
                    "--network",
                    window.private,
                    *RESTRICTIONS,
                    "-e",
                    "LLM_MAX_TOKENS=4096",
                    "-e",
                    "LLM_TOKEN_PARAMETER=max_tokens",
                    "--entrypoint",
                    "python",
                    image,
                    "-c",
                    PROBE,
                    stdin=json.dumps(
                        {
                            "base": f"http://{name}:19101/v1",
                            "token": window.model_key,
                            "planner": planner,
                            "verifier": verifier,
                            "resolved_verifier": os.environ["M13_VERIFIER_RESOLVED"],
                        }
                    ).encode(),
                    timeout=70,
                )
            )
        except (RuntimeError, TimeoutExpired, ValueError):
            pass
        else:
            result["runtime_status"] = "collected"
        finally:
            docker("stop", "--time", "12", name)
            accounting = summarize(image, module, volume)
    if accounting["attempted_calls"] > 2:
        raise ValueError("Model smoke exceeded its bound")
    result.update(
        {
            "revision": os.environ["M13_CANDIDATE_REVISION"],
            "model_meter": accounting,
            "brave_requests": 0,
            "held_out_cases": 0,
        }
    )
    Path("m13-model-contract-smoke.json").write_text(
        json.dumps(result, sort_keys=True) + "\n"
    )
    if result["runtime_status"] != "collected":
        raise RuntimeError(
            "The smoke process did not return a report; inspect the sealed meter summary"
        )
    if (
        accounting["attempted_calls"] != 2
        or (accounting["provider_cost_microusd"] or 0) > 10_000
        or (accounting["known_quote_subtotal_microusd"] or 0) > 10_000
        or result.get("planner_status") != "proposed"
        or not result.get("synthetic_contradiction_recognized")
    ):
        raise RuntimeError("The bounded priced calibration did not qualify")


if __name__ == "__main__":
    run()
