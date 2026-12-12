"""Replay admitted development packets and seal a local diagnostic receipt."""

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

from m13_execute_work_order import seal_receipts
from m13_local_model_route import load_free_provider_config
from m13_planner_contract_probe import run_model_probe

PROBE = """
import asyncio
import json
import sys

from agent.llm import LLMClient
from agent.research.claim_challenge import ChallengePacket
from agent.research.claim_verifier import VerifierRoute, verify_challenge


async def run():
    settings = json.load(sys.stdin)
    prepared = []
    for row in settings["packets"]:
        packet = ChallengePacket.model_validate_json(json.dumps(row["packet"]))
        if packet.input_digest() != row["input_digest"]:
            raise ValueError("Private replay packet digest differs")
        prepared.append((row["slot"], packet))
    if [slot for slot, _ in prepared] != list(range(1, 7)):
        raise ValueError("Private replay requires six distinct ordered slots")
    model = LLMClient(settings["base"], settings["token"], settings["model"])
    route = VerifierRoute(
        name="private-development-verifier",
        expected_model=settings["expected_model"],
        response_format="json_schema_passage_roles",
    )
    rows = []
    try:
        for slot, packet in prepared:
            attempt = await verify_challenge(
                model, packet, route=route, generator_models=frozenset(),
                non_model_generator=True,
            )
            assessment = attempt.assessment
            rows.append({
                "slot": slot,
                "input_digest": attempt.input_digest,
                "status": attempt.status,
                "validation_stage": attempt.invalid_output_stage,
                "passage_rejection": attempt.passage_rejection,
                "model_identity_matches": attempt.resolved_model == settings["expected_model"],
                "input_tokens": attempt.input_tokens,
                "output_tokens": attempt.output_tokens,
                "elapsed_ms": attempt.elapsed_ms,
                "prompt_version": attempt.prompt_version,
                "assessment": None if assessment is None else {
                    "verdict": assessment.verdict,
                    "supporting_or_context_span_ids": assessment.evidence_span_ids,
                    "contradiction_span_ids": assessment.contradiction_span_ids,
                    "confidence": assessment.confidence,
                },
            })
    finally:
        await model.close()
    print(json.dumps({"rows": rows}, sort_keys=True))


asyncio.run(run())
"""


def read_bound(path: Path, expected: str) -> bytes:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_uid != os.getuid()
        or info.st_size > 256_000
    ):
        raise ValueError("Expected a bounded owner-private replay input")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Private replay input does not match its launch")
    return raw


def main(work: Path, launch: str, output: Path) -> None:
    os.umask(0o077)
    request = work / "request"
    capsule = json.loads(read_bound(request / "capsule.json", launch))
    if (
        capsule["mode"] != "verifier_private_replay"
        or capsule["model_attempt_cap"] != 6
    ):
        raise ValueError("Invalid private replay launch scope")
    plan = json.loads(
        read_bound(request / "development-replay.json", capsule["plan_sha256"])
    )
    certificate = request / "operator.crt"
    read_bound(certificate, capsule["certificate_sha256"])
    revision = os.environ["M13_CANDIDATE_REVISION"]
    if (
        plan["schema"] != "m13-private-verifier-development-replay/1"
        or plan["class_of_evidence"] != "development_only"
        or plan["acquisition_attempt_cap"] != 0
        or plan["search_attempt_cap"] != 0
        or plan["model_attempt_cap"] != 6
        or plan["diagnostics_revision"] != revision
        or len(plan["records"]) != 6
    ):
        raise ValueError("Private replay plan is outside its admitted scope")
    load_free_provider_config(request / "provider-env.json")
    expected_model = os.environ["M13_VERIFIER_RESOLVED"]
    os.environ["M13_MODEL_ALIAS"] = os.environ["M13_VERIFIER_ALIAS"]
    if os.environ["M13_MODEL_ALIAS"] != plan["expected_model_alias"]:
        raise ValueError("Private replay model route differs from its admission")
    if {row["retained_attempt"]["resolved_model"] for row in plan["records"]} != {
        expected_model
    }:
        raise ValueError("Private replay model identity differs from retained evidence")
    packets = [
        {
            "slot": row["probe_slot"],
            "packet": row["retained_packet"],
            "input_digest": row["retained_attempt"]["input_digest"],
        }
        for row in plan["records"]
    ]
    journal = work / "trial-status"
    journal.mkdir(mode=0o700)
    report = work / "replay.json"
    outcome = "completed"
    try:
        run_model_probe(
            PROBE, expected_model, report, max_calls=6, private_packets=packets
        )
    except (OSError, ValueError, RuntimeError) as error:
        outcome = type(error).__name__
    terminal = {
        "launch_sha256": launch,
        "status": outcome,
        "class_of_evidence": "development_only",
        "diagnostics_revision": revision,
        "candidate": json.loads(report.read_bytes()) if report.is_file() else None,
    }
    (journal / "runner-terminal.private.json").write_text(json.dumps(terminal) + "\n")
    seal_receipts(work, certificate, output)
    if outcome != "completed":
        raise RuntimeError(
            "Private replay stopped; encrypted terminal receipt is in Saru custody"
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
