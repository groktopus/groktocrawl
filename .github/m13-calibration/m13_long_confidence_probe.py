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

# Independent development documents. The inserts distinguish a current
# release fact, a neighboring policy, and a missing instance-level record.
FIXTURES = (
    (
        "The Iris service gives auditors read-only record access in its current release.",
        "The publisher's current Iris access policy grants auditor accounts permission to view records, but bars all writes, approvals, and changes to records.",
        "The Iris engineering forum previously proposed enabling constrained writes for a different role, the onboarding coordinator. The proposal did not cover auditor accounts.",
        "supported",
    ),
    (
        "The current Juniper firmware release is generally available to every customer.",
        "The current Juniper release notice limits firmware version 2.3 to invited tenants in the preview. It explicitly says the version is not generally available.",
        "The older Juniper version 2.1 reached general availability. The community overview describes the ordinary release channel for version 2.1 rather than the 2.3 rollout.",
        "contradicted",
    ),
    (
        "The Alder staging job installed the signed service package at 16:10 yesterday.",
        "The Alder operations guide states that operators can queue deployment and can confirm installation from the run receipt and host readback. This guide does not contain any actual job record.",
        "The Alder guide's worked example includes a planned install at 16:10 on a training host. The example says the printed time is a demonstration and does not describe any staging run.",
        "insufficient",
    ),
)

BACKGROUND = (
    "Each environment retains independent deployment state. Documentation describes how to inspect the active version, but public reference material does not record activity in a particular tenant. An operator verifies the execution identifier, host name, active image digest and the generation of its configuration before recording the rollout as completed. Workflow badges can provide a coarse status across several different jobs.",
    "Approval for a change and successful application of the change are recorded separately. Approval allows a job to attempt the requested operation. Runtime admission can still fail because prerequisites are missing, the host is in maintenance, or the requested resource is already allocated. Records from a sample environment show only the behavior of those examples.",
    "The maintenance schedule lists expected windows and the escalation policy for late jobs. A window may be skipped when its preflight checks fail. The scheduling system does not treat a planned timestamp as an execution receipt, and a green dashboard indicator alone does not identify the environment or package version involved.",
    "Roles are scoped to a workspace and a deployment environment. Granting a role for one product installation does not grant the same permissions in another installation. The access matrix distinguishes view, edit, approval and administration. General statements about accounts must be checked against the specific release and workspace policy.",
    "The operations handbook separates default settings from per-job overrides. A deployment can select a non-default environment or pass an explicit configuration path to a job. Operator documentation recommends keeping a copy of the resolved settings and a matching job identifier when an investigation needs to establish which options were in effect.",
    "For upgrades, the default action is to retain the old build until the replacement passes readiness checks. Completion messages can arrive after the rollout has proceeded to another phase. Procedures therefore call for reading the current runtime state rather than inferring it from a user interface that may display a cached event.",
    "Publication is coordinated with support and operations. An internal maintenance report should identify its working assumptions and use the release record for a specific version. A change entry from one release train does not guarantee behavior in a different train. When the official reference and an older discussion differ, the policy for the requested release controls.",
    "The monitoring procedure establishes evidence quality before attributing a status. A remote check can show a service is responding while giving no indication of its feature flags or installed package. A separate readback supplies those details in systems that produce authenticated deployment receipts.",
    "Release candidate exercises may use demonstration tenants and synthetic account names. Their results do not establish that the customer release is generally available. A tenant-specific receipt or explicit publisher notice is required to connect a capability or release to a stated audience and operational scope.",
    "Changelog entries usually summarize modifications. The detailed policy and environment-specific release decisions live in separate documents. References to earlier versions can be useful context as long as their dates and version ranges are preserved when evidence is compared.",
    "When resolving a change dispute, operators inspect both the command invocation and the activity that followed. A successful process exit may indicate that a command was accepted without establishing the full state of a later asynchronous operation.",
    "The repository includes fixtures for checking reports before external publication. Fixtures record scenario inputs and expected categories and do not hold production data. The owner of the release is responsible for turning accepted observations into an auditable decision record.",
    "Access is reviewed against the documented version and the named role or tenant. Permissions cannot be assumed solely from the action name. A similar application or environment may implement the corresponding behavior under a different policy.",
    "An evidence inventory records source provenance, issuance date and material conditions. The evaluator should use a direct source when available and should maintain the distinction between a general specification and a record of a particular deployment.",
)


def passages(decisive, distractor):
    texts = (*BACKGROUND[:3], decisive, *BACKGROUND[3:8], distractor, *BACKGROUND[8:])
    return [
        {"span_id": f"p{index}", "origin_id": "publisher" if index == 4 else f"reference-{(index % 3)+1}",
         "text": text}
        for index, text in enumerate(texts, start=1)
    ]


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
            minimum=0,
            maximum=100,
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
        "indeterminate"
        if verdict.verdict == "supported" and contrary
        else verdict.verdict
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
    for mode in ("unscaled", "explicit_scale"):
        outcomes = Counter()
        for claim, decisive, distractor, expected in FIXTURES:
            evidence = passages(decisive, distractor)
            labels = [span["span_id"] for span in evidence]
            explicit = mode == "explicit_scale"
            schema = strict_schema(labels, explicit)
            vendor_schema = {
                "type": "json_schema",
                "json_schema": {
                    "name": "claim_verifier",
                    "strict": True,
                    "schema": schema,
                },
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
                "evidence": evidence,
            }
            request = {
                "model": parameters["verifier"],
                "messages": [
                    {
                        "role": "system",
                        "content": prompt
                        + "\n\nYou MUST respond with valid JSON matching this schema:\n"
                        + json.dumps(schema, indent=2),
                    },
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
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
