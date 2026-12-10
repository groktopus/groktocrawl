"""Run one metered model composition with captured acquisition and no Brave."""

import base64
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import zlib

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = """
import asyncio
import json
import sys

from pydantic import TypeAdapter, ValidationError

from agent.experimental.canonical import admit_canonical_json
from agent.experimental.knowledge import text_digest
from agent.llm import LLMClient
from agent.research.claim_retrieval import FollowupCapture
from agent.research.claim_shadow import ShadowAdapters, ShadowJob, run_shadow_challenge
from agent.research.claim_verifier import BlindedVerdict, VerifierRoute
from agent.searxng_client import SearchHealth

VERDICT_FIELDS = {"schema_version", "verdict", "evidence_span_ids", "contradiction_span_ids", "confidence", "reason"}

class DiagnosticVerifier(LLMClient):
    def __init__(self, *args):
        super().__init__(*args)
        self.validation = []

    async def generate_with_provenance(self, **kwargs):
        completion = await super().generate_with_provenance(**kwargs)
        try:
            document = admit_canonical_json(
                completion.content.encode("utf-8"), schema_version="claim-challenge-verdict/1"
            )
        except ValueError:
            self.validation.append({"stage": "document"})
            return completion
        try:
            verdict = BlindedVerdict.model_validate_json(document.data)
        except ValidationError as error:
            fields = []
            for item in error.errors(include_input=False, include_url=False, include_context=False)[:20]:
                fields.append({
                    "type": item["type"],
                    "location": [key if type(key) is int or key in VERDICT_FIELDS else "<unexpected-key>"
                                 for key in item["loc"]],
                })
            self.validation.append({"stage": "record", "errors": fields, "error_count": error.error_count()})
            return completion
        available = {row["span_id"] for row in json.loads(kwargs["user_prompt"])["evidence"]}
        try:
            verdict.validate_spans(available)
        except ValueError:
            cited, contrary = set(verdict.evidence_span_ids), set(verdict.contradiction_span_ids)
            self.validation.append({
                "stage": "passages", "unknown_citations": len((cited | contrary) - available),
                "duplicate_evidence_ids": len(verdict.evidence_span_ids) - len(cited),
                "duplicate_contradiction_ids": len(verdict.contradiction_span_ids) - len(contrary),
                "contradictions_not_in_evidence": len(contrary - cited),
                "required_support_missing": verdict.verdict == "supported" and not cited - contrary,
                "required_contradiction_missing": verdict.verdict == "contradicted" and not contrary,
            })
        else:
            self.validation.append({"stage": "valid"})
        return completion


async def evaluate(settings):
    fixture = settings["sample"]
    job = TypeAdapter(ShadowJob).validate_json(json.dumps(fixture["job"]))
    if job.arm != "targeted_followup" or job.budget.elapsed_ms != 35000:
        raise ValueError("Replay lost its original challenge policy")
    captures = TypeAdapter(list[FollowupCapture]).validate_json(json.dumps(fixture["followup_captures"]))
    if not captures or any(row.digest != text_digest(row.text) for row in captures):
        raise ValueError("Follow-up source snapshots changed")
    saved = {row.url: row.text for row in captures}
    planned_model = LLMClient(settings["base"], settings["token"], settings["planner"])
    verifier = DiagnosticVerifier(settings["base"], settings["token"], settings["verifier"])
    search_calls = fetch_calls = 0

    async def search(_query, limit):
        nonlocal search_calls
        search_calls += 1
        if search_calls != 1:
            raise ValueError("Replay admitted extra acquisition")
        await asyncio.sleep(fixture["followup_delay_ms"] / 1000)
        return [{"url": url} for url in list(saved)[:limit]], SearchHealth()

    async def fetch(url):
        nonlocal fetch_calls
        fetch_calls += 1
        if url not in saved:
            raise ValueError("Replay requested an uncaptured source")
        return {"success": True, "data": {"markdown": saved[url]}}

    try:
        result = await run_shadow_challenge(job, ShadowAdapters(
            planned_model, verifier,
            VerifierRoute(name="captured-deadline-replay", expected_model=settings["resolved_verifier"]),
            search, fetch,
        ), parallel_verification=True)
    finally:
        await planned_model.close()
        await verifier.close()
    return {
        "outcome": result.outcome,
        "elapsed_ms": result.elapsed_ms,
        "planner_status": result.plan.status if result.plan else None,
        "planner_input_tokens": result.plan.input_tokens if result.plan else None,
        "planner_output_tokens": result.plan.output_tokens if result.plan else None,
        "proposals": len(result.plan.proposals) if result.plan else 0,
        "model_calls_reserved": result.model_attempts_reserved,
        "fixture_searches": search_calls,
        "fixture_fetches": fetch_calls,
        "verifier_statuses": [item.attempt.status for item in result.assessments],
        "verifier_validation_stages": [item.attempt.invalid_output_stage for item in result.assessments],
        "verifier_validation": verifier.validation,
        "verifier_elapsed_ms": [item.attempt.elapsed_ms for item in result.assessments],
    }

print(json.dumps(asyncio.run(evaluate(json.load(sys.stdin)))))
"""


def run():
    sample_bytes = os.environ.pop("M13_REPLAY_SAMPLE").encode()
    expected = os.environ["M13_REPLAY_SHA256"]
    if len(sample_bytes) > 40_000:
        raise ValueError("Replay transport exceeds its sealed limit")
    zipped = base64.b64decode(sample_bytes, validate=True)
    decompressor = zlib.decompressobj()
    raw = decompressor.decompress(zipped, 1_500_001)
    if (
        len(raw) > 1_500_000 or not decompressor.eof or decompressor.unused_data
        or hashlib.sha256(raw).hexdigest() != expected
    ):
        raise ValueError("Replay corpus changed")
    sample = json.loads(raw)
    if sample["schema_version"] != "m13-retired-deadline-replay/1":
        raise ValueError("Unrecognized retired development case")
    image = os.environ["M13_CANDIDATE_IMAGE"]
    planner = os.environ["M13_MODEL_ALIAS"]
    verifier = os.environ["M13_VERIFIER_ALIAS"]
    if planner == verifier:
        raise ValueError("The planner and verifier must use different model routes")
    module = "scripts.run_m13_provider_meter"
    prefix = f"m13-deadline-{os.environ['GITHUB_RUN_ID']}"
    result = {"outcome": "runtime_unavailable"}
    with TemporaryDirectory(prefix="m13-deadline-") as root, Window(prefix, "fixture", Path(root)) as window:
        volume, _ = window.seed_volume("ledger", image)
        meter = window.name("model-meter")
        window.broker(
            "model-meter", image, module,
            {
                "GROKTOCRAWL_M13_PROVIDER_URL": os.environ["M13_MODEL_BASE"],
                "GROKTOCRAWL_M13_PROVIDER_KEY": os.environ["M13_MODEL_KEY"],
                "GROKTOCRAWL_M13_METER_KEY": window.model_key,
            },
            ("serve", "--ledger", "/proof", "--bind-host", "0.0.0.0", "--port", "19101",
             "--model", planner, "--model", verifier, "--max-calls", "3"),
            volume,
        )
        try:
            docker("run", "--rm", "--network", window.private, *RESTRICTIONS,
                   "--entrypoint", "python", image, "-c", READY, meter, "19101")
            payload = {
                "base": f"http://{meter}:19101/v1", "token": window.model_key,
                "planner": planner, "verifier": verifier, "sample": sample,
                "resolved_verifier": os.environ["M13_VERIFIER_RESOLVED"],
            }
            result = json.loads(docker(
                "run", "-i", "--rm", "--network", window.private, *RESTRICTIONS,
                "--entrypoint", "python", image, "-c", PROBE,
                stdin=json.dumps(payload).encode(), timeout=50,
            ))
        finally:
            docker("stop", "--time", "15", meter)
            accounting = summarize(image, module, volume)
    result.update(
        candidate_revision=os.environ["M13_CANDIDATE_REVISION"], replay_sha256=expected,
        original_launch_sha256=sample["original_launch_sha256"], model_meter=accounting,
        brave_requests=0, held_out_cases=0,
    )
    Path("m13-deadline-replay.json").write_text(json.dumps(result, sort_keys=True) + "\n")
    if (
        result.get("outcome") != "complete" or result.get("proposals") != 2
        or result.get("verifier_statuses") != ["assessed", "assessed"]
        or result.get("elapsed_ms", 35001) > 35000 or accounting["attempted_calls"] != 3
    ):
        raise ValueError("Captured deadline replay did not complete both assessments")


if __name__ == "__main__":
    run()
