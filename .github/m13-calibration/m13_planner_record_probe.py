"""Run one model-only planner replay using retained public source passages."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = """
import asyncio
import json
import sys

from pydantic import ValidationError

from agent.experimental.canonical import admit_canonical_json
from agent.llm import LLMClient, ProviderOutputError
from agent.research.claim_planner import (
    _PLAN_SCHEMA, _SYSTEM_PROMPT, _PlannerReply, claim_plan_input_digest,
)

FIELDS = {
    "schema_version", "proposals", "claim", "relevance", "alternatives",
    "disconfirming_or_narrowing_evidence", "obligation", "authority",
    "temporal_scope", "applicability", "independence",
}

async def examine(settings):
    sample = settings["sample"]
    query = sample["query"]
    evidence = sample["first_pass_evidence"]
    if claim_plan_input_digest(query, evidence) != sample["input_digest"]:
        raise ValueError("Replayed evidence changed")
    client = LLMClient(settings["base"], settings["token"], settings["planner"])
    try:
        async with asyncio.timeout(35):
            completion = await client.generate_with_provenance(
                system_prompt=_SYSTEM_PROMPT,
                user_prompt=json.dumps({
                    "task": "Identify candidate claims raised by these sources."
                    if evidence else "Identify working premises whose truth could change the answer.",
                    "query": query,
                    "evidence": evidence,
                }, ensure_ascii=False),
                schema=_PlannerReply.model_json_schema(),
                stage="claim_challenge_planner",
            )
    except TimeoutError:
        return {"status": "deadline"}
    except ProviderOutputError:
        return {"status": "provider_failure"}
    finally:
        await client.close()
    result = {"input_tokens": completion.input_tokens, "output_tokens": completion.output_tokens}
    try:
        document = admit_canonical_json(completion.content.encode("utf-8"), schema_version=_PLAN_SCHEMA)
    except ValueError:
        return {**result, "status": "invalid_document"}
    try:
        reply = _PlannerReply.model_validate_json(document.data)
    except ValidationError as error:
        errors = error.errors(include_input=False, include_context=False, include_url=False)
        fields = [{
            "type": entry["type"],
            "location": [
                part if type(part) is int or part in FIELDS else "<unexpected-key>"
                for part in entry["loc"]
            ],
        } for entry in errors[:20]]
        return {**result, "status": "invalid_record", "error_count": error.error_count(), "errors": fields}
    return {**result, "status": "valid_record", "proposals": len(reply.proposals)}

print(json.dumps(asyncio.run(examine(json.load(sys.stdin)))))
"""


def run():
    raw = os.environ.pop("M13_REPLAY_SAMPLE").encode()
    expected = os.environ["M13_REPLAY_SHA256"]
    if len(raw) > 40_000 or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Replay sample differs from the admitted digest")
    sample = json.loads(raw)
    image = os.environ["M13_CANDIDATE_IMAGE"]
    planner = os.environ["M13_MODEL_ALIAS"]
    module = "scripts.run_m13_provider_meter"
    prefix = f"m13-replay-{os.environ['GITHUB_RUN_ID']}"
    with TemporaryDirectory(prefix="m13-replay-") as root, Window(prefix, "fixture", Path(root)) as window:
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
             "--model", planner, "--max-calls", "1"),
            volume,
        )
        try:
            docker("run", "--rm", "--network", window.private, *RESTRICTIONS,
                   "--entrypoint", "python", image, "-c", READY, meter, "19101")
            payload = {
                "base": f"http://{meter}:19101/v1", "token": window.model_key,
                "planner": planner, "sample": sample,
            }
            result = json.loads(docker(
                "run", "-i", "--rm", "--network", window.private, *RESTRICTIONS,
                "--entrypoint", "python", image, "-c", PROBE,
                stdin=json.dumps(payload).encode(), timeout=45,
            ))
        finally:
            docker("stop", "--time", "15", meter)
            accounting = summarize(image, module, volume)
    if accounting["attempted_calls"] != 1:
        raise ValueError("Replay expected exactly one bounded model request")
    result.update(
        candidate_revision=os.environ["M13_CANDIDATE_REVISION"],
        replay_sha256=expected,
        prior_validation_stage=sample["prior_validation_stage"],
        prior_input_tokens=sample["prior_input_tokens"],
        model_meter=accounting, brave_requests=0, held_out_cases=0,
    )
    Path("m13-planner-record-replay.json").write_text(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    run()
