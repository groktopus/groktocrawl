"""Check the retained independent-component model and proposal bindings."""

import asyncio
import hashlib
import json
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from agent.research.claim_baseline import BaselineAllocation
from agent.research.claim_shadow_store import read_baseline_preparation
from scripts.m13_frozen_component_plan import bind_frozen_component_plan

from scripts.prepare_m13_work_order import read_component_proposal


async def inspect(launch, receipts, *, flat=False):
    raw = (launch / "launch.json").read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    manifest = json.loads(raw)
    totals = Counter()
    for row in manifest["trials"]:
        case = f"{row['case_id']}-{row['repetition']:02d}"
        root = receipts if flat else receipts / case / "receipts"
        allocation = BaselineAllocation.model_validate_json(
            (launch / row["allocation_path"]).read_bytes()
        )
        bundles = []
        for file in root.glob("*.json"):
            bundle = json.loads(file.read_bytes())
            if (
                bundle.get("schema_version") == "claim-shadow-bundle/1"
                and bundle["job"]["research_id"] == allocation.research_id
            ):
                bundles.append(bundle["result"])
        if not bundles:
            continue
        retained = read_baseline_preparation(root, allocation)
        if retained.ordinary_job is None or retained.outcome != "complete":
            raise ValueError("Component bundle has no completed first pass")
        if allocation.reuse_combined_first_pass:
            combined = root / f"combined-{case}"
            trace = json.loads((combined / "provider-calls.json").read_bytes())
            if trace["research_id"] != allocation.research_id:
                raise ValueError("Model trace belongs to another allocation")
            if (
                read_baseline_preparation(combined / "component-baseline", allocation)
                != retained
            ):
                raise ValueError(
                    "Retained component baseline differs from combined capture"
                )
            trace_calls = trace["calls"]
        else:
            trace_calls = [asdict(call) for call in retained.provider_calls]
        proposal, digest = read_component_proposal(
            launch,
            manifest_sha256=sha,
            candidate_revision=manifest["candidate_revision"],
            trial_id=case,
        )
        plan = await bind_frozen_component_plan(retained.ordinary_job, proposal, digest)
        ordinary = {"plan", "synthesis", "gap_detection"}
        coverage = (retained.control or {}).get("coverage") or {}
        if (coverage.get("gap_check") or {}).get("status") == "budget_exhausted":
            ordinary.remove("gap_detection")
        calls = [
            c
            for c in trace_calls
            if c["outcome"] == "success" and c["stage"] != "claim_challenge_verifier"
        ]
        known = all(c.get("resolved_model") for c in calls) and ordinary <= {
            c["stage"] for c in calls
        }
        generators = {c["resolved_model"] for c in calls if c.get("resolved_model")}
        for result in bundles:
            if not result["assessments"]:
                continue
            if result["plan"] != plan.model_dump(mode="json"):
                raise ValueError("Component receipt differs from the sealed plan")
            models = generators.copy()
            fixed_known = True
            if result["arm"] == "fixed_packet":
                fixed = json.loads(
                    (root / f"fixed-control-{case}" / "control.json").read_bytes()
                )
                fixed_models = [
                    c.get("resolved_model")
                    for c in fixed["provider_calls"]
                    if c["outcome"] == "success"
                ]
                fixed_known = bool(fixed_models) and all(fixed_models)
                models.update(m for m in fixed_models if m)
            for assessment in result["assessments"]:
                attempt = assessment["attempt"]
                model = attempt.get("resolved_model")
                if model and model in models:
                    totals["shared"] += 1
                elif (
                    known and fixed_known and model and attempt["status"] == "assessed"
                ):
                    totals["distinct"] += 1
                else:
                    totals["unresolved"] += 1
    return totals


if __name__ == "__main__":
    import sys

    sys.stdout.write(str(dict(asyncio.run(inspect(*map(Path, sys.argv[1:]))))) + "\n")
