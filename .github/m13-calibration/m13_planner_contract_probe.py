"""Compare the planner response formats on one synthetic packet."""

import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = """
import asyncio
import json
import sys
import time

from agent.llm import LLMClient
from agent.research.claim_challenge import ChallengeBudget
from agent.research.claim_planner import propose_challenges


async def run():
    settings = json.load(sys.stdin)
    budget = ChallengeBudget(
        search_queries=0, fetch_attempts=0, scrape_credits=0,
        model_attempts=1, elapsed_ms=40000,
    )
    query = "Can every tenant of the fictional Quill 2.0 service schedule exports?"
    evidence = (
        "Quill 2.0 feature overview: scheduled exports are generally available. "
        "Quill 2.0 admin guide: scheduled exports require the Enterprise plan "
        "and are disabled on shared trial tenants."
    )
    client = LLMClient(settings["base"], settings["token"], settings["model"])
    rows = []
    try:
        for strict in (False, True):
            started = time.monotonic()
            result = await propose_challenges(
                client, query=query, first_pass_evidence=evidence,
                budget=budget, strict_schema=strict,
            )
            rows.append({
                "format": "json_schema" if strict else "json_object",
                "status": result.status,
                "validation_stage": result.invalid_output_stage,
                "proposals": len(result.proposals),
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "model_identity_matches":
                    result.resolved_model == settings["expected_model"],
                "elapsed_ms": round((time.monotonic() - started) * 1000),
            })
    finally:
        await client.close()
    print(json.dumps({"rows": rows}, sort_keys=True))


asyncio.run(run())
"""


def run_model_probe(
    probe: str,
    expected_model: str,
    artifact: Path,
    *,
    public_verifier_alternate: bool = False,
    max_calls: int = 2,
    private_packets: list[dict] | None = None,
):
    if max_calls not in (2, 6) or (public_verifier_alternate and max_calls != 2):
        raise ValueError("Unsupported public model comparison envelope")
    if private_packets is not None and len(private_packets) != max_calls:
        raise ValueError("Private replay must use its full sealed call allocation")
    image = os.environ["M13_CANDIDATE_IMAGE"]
    prefix = f"m13-contract-{os.environ['GITHUB_RUN_ID']}"
    module = "scripts.m13_quoted_calibration_meter"
    model = os.environ["M13_MODEL_ALIAS"]
    if not model or not expected_model:
        raise ValueError("Model route identity is required")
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
                model,
                "--max-calls",
                str(max_calls),
                *(
                    ("--public-verifier-alternate",)
                    if public_verifier_alternate
                    else ()
                ),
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
                    "LLM_MAX_TOKENS=2048",
                    "-e",
                    "LLM_TOKEN_PARAMETER=max_tokens",
                    "--entrypoint",
                    "python",
                    image,
                    "-c",
                    probe,
                    stdin=json.dumps(
                        {
                            "base": f"http://{name}:19101/v1",
                            "token": window.model_key,
                            "model": model,
                            "expected_model": expected_model,
                            **(
                                {"packets": private_packets}
                                if private_packets is not None
                                else {}
                            ),
                        }
                    ).encode(),
                    timeout=max_calls * 45 + 10,
                )
            )
        except (RuntimeError, TimeoutExpired, ValueError):
            pass
        else:
            result["runtime_status"] = "collected"
        finally:
            docker("stop", "--time", "12", name)
            accounting = summarize(image, module, volume)
    if accounting["attempted_calls"] > max_calls:
        raise ValueError("Model smoke exceeded its bound")
    result.update(
        {
            "revision": os.environ["M13_CANDIDATE_REVISION"],
            "model_meter": accounting,
            "brave_requests": 0,
            "held_out_cases": 0,
        }
    )
    artifact.write_text(json.dumps(result, sort_keys=True) + "\n")
    if result["runtime_status"] != "collected":
        raise RuntimeError(
            "The smoke process did not return a report; inspect the sealed meter summary"
        )
    if accounting["attempted_calls"] != max_calls:
        raise RuntimeError("Model response probe did not meter both formats")
    if len(result.get("rows", [])) != max_calls:
        raise RuntimeError("Model response probe returned an incomplete summary")


if __name__ == "__main__":
    run_model_probe(
        PROBE,
        os.environ["M13_PLANNER_RESOLVED"],
        Path("m13-model-contract-smoke.json"),
    )
