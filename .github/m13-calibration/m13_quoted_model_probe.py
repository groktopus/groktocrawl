"""Smoke-test one planner and one verifier call on synthetic data."""

import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = r"""
import asyncio
from collections import Counter
import json
import sys

from agent.experimental.knowledge import text_digest
from agent.experimental.source_scope import SourceScope
from agent.llm import LLMClient
from agent.research.claim_challenge import ChallengeBudget
from agent.research.claim_retrieval import FollowupCapture
from agent.research.claim_shadow import ShadowAdapters, ShadowJob, run_shadow_challenge
from agent.research.claim_verifier import VerifierRoute
from agent.searxng_client import SearchHealth

MARKDOWN = (
    "# Aurora library deployment record\n\n"
    "Two provisional procurement assumptions are under review. The storefront "
    "announcement suggested that Aurora 2.1 is generally available to all tenants "
    "and supports encrypted archive import in every region. Rollout eligibility "
    "and archive compatibility are separate approval decisions.\n\n"
    + "\n\n".join(
        f"## Regional deployment note {index}\n"
        f"Office {index} uses a common inventory template for release eligibility "
        "and archive import. During onboarding, operators update client certificates, "
        "record the active software version, retain the original archive in read-only "
        "storage, test recovery in staging, and verify access restrictions. "
        "The overview has no authority to decide which release or region gets access."
        for index in range(1, 22)
    )
)
NOTICE_URL = "https://synthetic.example.test/aurora/release-notice"
NOTICE = (
    "# Binding Aurora 2.1 release notes\n\n"
    "The Aurora 2.1 release is available to approved preview tenants only. "
    "The current release is not generally available.\n\n"
    "Encrypted archive import in Aurora 2.1 is available in the West region only. "
    "Customers outside the West region cannot import encrypted archives. "
    "The two restrictions apply independently."
)
QUESTION = (
    "Should the deployment team approve the two separate assumptions that "
    "Aurora library release 2.1 is generally available and that encrypted archive "
    "import works in every region? Treat deployment eligibility and regional "
    "archive import as separate consequential claims."
)


async def examine(params):
    planner = LLMClient(params["base"], params["token"], params["planner"])
    verifier = LLMClient(params["base"], params["token"], params["verifier"])
    observed = Counter()

    async def search(query, limit):
        observed["fixture_queries"] += 1
        return [{"url": NOTICE_URL}], SearchHealth()

    async def fetch(url):
        if url != NOTICE_URL:
            raise RuntimeError("Fixture rejected an unallocated URL")
        observed["fixture_fetches"] += 1
        return {"success": True, "data": {"markdown": NOTICE}}

    job = ShadowJob(
        objective=QUESTION, scope_id="long-fixture", research_id="public-calibration",
        policy_version="m13-longer-fixture-1", source_scope=SourceScope(),
        baseline_captures=(FollowupCapture(
            "https://synthetic.example.test/aurora/deployment-overview", MARKDOWN,
            "fixture-overview", text_digest(MARKDOWN), search_ids=["synthetic-first-pass"],
        ),),
        budget=ChallengeBudget(
            search_queries=2, fetch_attempts=2, scrape_credits=2,
            model_attempts=3, elapsed_ms=35000,
        ),
        arm="targeted_followup",
    )
    try:
        result = await run_shadow_challenge(
            job, ShadowAdapters(
                planner, verifier,
                VerifierRoute(name="original-independent-fixture", expected_model=params["resolved_verifier"]),
                search, fetch,
            ),
            parallel_verification=True,
        )
    finally:
        await planner.close()
        await verifier.close()
    return {
        "planner_status": result.plan.status if result.plan else None,
        "planner_validation_stage": result.plan.invalid_output_stage if result.plan else None,
        "planner_input_tokens": result.plan.input_tokens if result.plan else None,
        "challenge_status": result.outcome,
        "challenge_elapsed_ms": result.elapsed_ms,
        "model_attempts_reserved": result.model_attempts_reserved,
        "fixture_queries": observed["fixture_queries"],
        "fixture_fetches": observed["fixture_fetches"],
        "verifier_statuses": [item.attempt.status for item in result.assessments],
        "verifier_validation_stages": [item.attempt.invalid_output_stage for item in result.assessments],
        "verifier_elapsed_ms": [item.attempt.elapsed_ms for item in result.assessments],
        "finding_dispositions": [item.finding.disposition for item in result.assessments],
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
                "3",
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
    if accounting["attempted_calls"] > 3:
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
        accounting["attempted_calls"] != 3
        or (accounting["provider_cost_microusd"] or 0) > 10_000
        or (accounting["known_quote_subtotal_microusd"] or 0) > 10_000
        or result.get("planner_status") != "proposed"
        or result.get("challenge_status") != "complete"
        or result.get("verifier_statuses") != ["assessed", "assessed"]
        or not result.get("planner_input_tokens")
        or result["planner_input_tokens"] < 2000
        or result.get("fixture_queries", 0) > 2
        or result.get("fixture_fetches", 0) > 2
    ):
        raise RuntimeError("The bounded priced calibration did not qualify")


if __name__ == "__main__":
    run()
