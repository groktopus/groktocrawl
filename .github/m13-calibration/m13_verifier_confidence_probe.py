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
import json
import sys
from collections import Counter

import httpx
from agent.experimental.canonical import admit_canonical_json
from agent.research.claim_report import _MIN_CONFIDENCE
from agent.research.claim_verifier import (
    _SYSTEM_PROMPT,
    BlindedVerdict,
)
from pydantic import ValidationError

# Development-only cases, with no held-out text or source snapshots.
FIXTURES = (
    (
        "The Spruce maintenance release is publicly available to all customers.",
        "The Spruce maintenance release is restricted to registered preview tenants.",
        "contradicted",
    ),
    (
        "The Iris service supports read-only access for auditor accounts.",
        "Auditor accounts can view records. Their permissions exclude all write operations.",
        "supported",
    ),
    (
        "The Vale migration completed on the production server yesterday.",
        "The migration guide describes how operators can schedule and verify a migration.",
        "insufficient",
    ),
)
SCHEMA_VERSION = "claim-challenge-verdict/1"


def strict_schema(labels, explicit_scale):
    properties = {
        "schema_version": {"type": "string", "enum": [SCHEMA_VERSION]},
        "verdict": {
            "type": "string",
            "enum": ["supported", "contradicted", "insufficient", "indeterminate"],
        },
        "evidence_span_ids": {
            "type": "array",
            "items": {"type": "string", "enum": labels},
        },
        "contradiction_span_ids": {
            "type": "array",
            "items": {"type": "string", "enum": labels},
        },
        "confidence": {"type": "integer"},
        "reason": {"type": "string"},
    }
    if explicit_scale:
        properties["confidence"].update(
            minimum=0, maximum=100,
            description="Confidence on the integer scale from 0 (no confidence) to 100 (complete confidence).",
        )
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def result(envelope, expected_model, expected_verdict, labels):
    try:
        text = envelope["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return "provider_envelope"
    if envelope.get("model") != expected_model:
        return "unexpected_model"
    if not isinstance(text, str) or not text.strip():
        return "empty_content"
    try:
        parsed = admit_canonical_json(
            text.encode("utf-8"), schema_version=SCHEMA_VERSION
        )
    except ValueError:
        return "document"
    try:
        verdict = BlindedVerdict.model_validate_json(parsed.data)
    except ValidationError as error:
        return "record:" + ",".join(
            sorted({row["type"] for row in error.errors(include_input=False)})
        )
    cited, contrary = verdict.evidence_span_ids, verdict.contradiction_span_ids
    if len(set(cited)) != len(cited) or len(set(contrary)) != len(contrary):
        return "duplicate_label"
    try:
        verdict.model_copy(
            update={"evidence_span_ids": tuple(dict.fromkeys((*cited, *contrary)))}
        ).validate_spans(set(labels))
    except ValueError:
        return "passages"
    disposition = (
        "indeterminate" if verdict.verdict == "supported" and contrary else verdict.verdict
    )
    if disposition != expected_verdict:
        return "different_verdict"
    if expected_verdict == "insufficient":
        return "uncertainty_preserved"
    if verdict.confidence < _MIN_CONFIDENCE:
        return "confidence_below_gate"
    return "decisive_pass"


async def examine(parameters, client):
    summaries = {}
    labels = ["p1"]
    for mode in ("unscaled", "explicit_scale"):
        outcomes = Counter()
        for claim, passage, expected in FIXTURES:
            explicit = mode == "explicit_scale"
            schema = strict_schema(labels, explicit)
            vendor_schema = {
                "type": "json_schema",
                "json_schema": {"name": "claim_verifier", "strict": True, "schema": schema},
            }
            prompt = _SYSTEM_PROMPT
            if explicit:
                prompt += (
                    " Report confidence as an integer from 0 to 100. Use higher values "
                    "only when the evidence clearly establishes your assessment."
                )
            obligation = {
                "authority": "Current publisher notice",
                "temporal_scope": "The event quoted in the claim",
                "applicability": "The exact actor or instance named",
                "independence": "Use the publisher text",
            }
            payload = {
                "claim": claim,
                "obligation": obligation,
                "evidence": [
                    {"span_id": "p1", "origin_id": "fixture-notice", "text": passage}
                ],
            }
            request = {
                "model": parameters["verifier"],
                "messages": [
                    {
                        "role": "system",
                        "content": prompt
                        + "\nReturn JSON matching this schema:\n"
                        + json.dumps(schema),
                    },
                    {"role": "user", "content": json.dumps(payload)},
                ],
                "temperature": 0.3,
                "max_tokens": 4096,
                "response_format": vendor_schema,
            }
            try:
                response = await client.post(
                    parameters["base"] + "/chat/completions",
                    headers={"Authorization": "Bearer " + parameters["token"]},
                    json=request,
                )
                if response.status_code != 200:
                    outcomes[f"http_{response.status_code}"] += 1
                    # One failed provider request already establishes lack of
                    # reliable transport for this format in the smoke.
                    break
                label = result(
                    response.json(), parameters["resolved_verifier"], expected, labels
                )
            except (httpx.HTTPError, ValueError, TypeError):
                label = "invalid_transport"
            outcomes[label] += 1
        summaries[mode] = dict(outcomes)
    return summaries


async def main():
    parameters = json.load(sys.stdin)
    async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
        sys.stdout.write(
            json.dumps(await examine(parameters, client), sort_keys=True) + "\n"
        )


if __name__ == "__main__":
    asyncio.run(main())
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
                verifier,
                "--max-calls",
                "6",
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
                            "verifier": verifier,
                            "resolved_verifier": os.environ["M13_VERIFIER_RESOLVED"],
                        }
                    ).encode(),
                    timeout=165,
                )
            )
        except (RuntimeError, TimeoutExpired, ValueError):
            pass
        else:
            result["runtime_status"] = "collected"
        finally:
            docker("stop", "--time", "12", name)
            accounting = summarize(image, module, volume)
    if accounting["attempted_calls"] > 6:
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
    if not 2 <= accounting["attempted_calls"] <= 6:
        raise RuntimeError("Model response probe did not meter both formats")
    if not {"unscaled", "explicit_scale"} <= result.keys():
        raise RuntimeError("Model response probe returned an incomplete summary")


if __name__ == "__main__":
    run()
