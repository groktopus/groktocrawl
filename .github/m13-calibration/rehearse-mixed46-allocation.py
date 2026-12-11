import collections
import hashlib
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import m13_capped_search_policy as policy
import m13_execute_live_trial as trialmod
from agent.research.claim_baseline import BaselineAllocation
from m13_budget_strata import sealed_ceilings
from scripts.prepare_m13_work_order import materialize, read_launch_step

cases = [
    {
        "case_id": f"m13-{i:012x}",
        "question": f"Synthetic decision case {i}?",
        "repetitions": 2 if i < 10 else 1,
    }
    for i in range(36)
]
order = {
    "schema_version": "m13-shadow-work-order/1",
    "purpose": "decision",
    "scope_id": "synthetic",
    "policy_version": "budget-mixed-fixture",
    "source_cutoff": "2026-01-01T00:00:00Z",
    "baseline_revision": "a" * 40,
    "candidate_revision": "b" * 40,
    "isolation_receipt_digest": "a" * 64,
    "reference_freeze_digest": "b" * 64,
    "total_searches": 2,
    "total_credits": 10,
    "deadline_ms": 120000,
    "reuse_combined_first_pass": True,
    "reuse_combined_claim_plan": True,
    "followup": {
        "search_queries": 1,
        "fetch_attempts": 3,
        "scrape_credits": 3,
        "model_attempts": 3,
        "elapsed_ms": 45000,
    },
    "cases": cases,
}
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp) / "launch"
    manifest = materialize(json.dumps(order).encode(), root)
    rows = manifest["trials"]
    assert len(rows) == 46
    groups = {
        i: [row for row in rows if int(row["case_id"][4:], 16) % 3 == i]
        for i in range(3)
    }
    chosen = [*groups[0][:5], *groups[1][:4], *groups[2][:4]]
    assert len(chosen) == len({x["allocation_path"] for x in chosen}) == 13
    for row in chosen:
        p = root / row["allocation_path"]
        allocation = json.loads(p.read_text())
        allocation["total_searches"] = 1
        raw = (json.dumps(allocation, sort_keys=True, indent=2) + "\n").encode()
        p.write_bytes(raw)
        row["allocation_sha256"] = hashlib.sha256(raw).hexdigest()
    manifest["qualification_allocation_overlay"] = {
        "schema_version": "m13-mixed-search-overlay/1",
        "default_per_arm": 2,
        "reduced_per_arm": 1,
        "reduced_allocation_paths": sorted(x["allocation_path"] for x in chosen),
    }
    raw = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    (root / "launch.json").write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    ceilings = []
    for row in rows:
        trial = f"{row['case_id']}-{row['repetition']:02}"
        data, _ = read_launch_step(
            root,
            manifest_sha256=digest,
            candidate_revision="b" * 40,
            trial_id=trial,
            step_number=1,
        )
        allocation = BaselineAllocation.model_validate_json(data)
        ceilings.append(allocation.total_searches)
    assert collections.Counter(ceilings) == {1: 13, 2: 33}
    assert sum(2 * x for x in ceilings) == 158
    limits = {"control": 2, "treatment": 2, "components": 2}
    args = {"require_reuse": True, "split_discovery": True, "mixed_decision": True}
    assert policy.validate_search_plan(root, digest, limits, 337, **args) == 158
    assert collections.Counter(sealed_ceilings(root, digest, "b" * 40).values()) == {
        1: 13,
        2: 33,
    }
    try:
        sealed_ceilings(root, digest, "c" * 40)
    except ValueError:
        pass
    else:
        raise AssertionError("unbound candidate accepted")
    for bad_prior, bad_limits in ((338, limits), (337, dict(limits, control=1))):
        try:
            policy.validate_search_plan(root, digest, bad_limits, bad_prior, **args)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid prior or meter policy accepted")
    bad = manifest.copy()
    bad["qualification_allocation_overlay"] = dict(
        manifest["qualification_allocation_overlay"]
    )
    bad["qualification_allocation_overlay"]["reduced_allocation_paths"] = bad[
        "qualification_allocation_overlay"
    ]["reduced_allocation_paths"][:-1]
    bad_raw = json.dumps(bad, sort_keys=True, indent=2).encode()
    (root / "launch.json").write_bytes(bad_raw)
    try:
        policy.validate_search_plan(
            root, hashlib.sha256(bad_raw).hexdigest(), limits, 337, **args
        )
    except ValueError:
        pass
    else:
        raise AssertionError("Missing reduced pair accepted")
    (root / "launch.json").write_bytes(raw)
    modified = root / rows[0]["allocation_path"]
    modified.write_bytes(modified.read_bytes() + b" ")
    try:
        policy.validate_search_plan(root, digest, limits, 337, **args)
    except ValueError:
        pass
    else:
        raise AssertionError("Tampered allocation accepted")
    assert sum(1 for c in cases if c["repetitions"] == 2) == 10
    assert collections.Counter(
        x["commands"][1]["fixed_control_first"] for x in rows
    ) == {True: 23, False: 23}
    # Restore the intentionally tampered synthetic allocation before dispatch rehearsal.
    modified.write_bytes(modified.read_bytes()[:-1])
    selected_low = next(
        row
        for row in rows
        if row["allocation_path"]
        in manifest["qualification_allocation_overlay"]["reduced_allocation_paths"]
    )
    selected_high = next(
        row
        for row in rows
        if row["allocation_path"]
        not in manifest["qualification_allocation_overlay"]["reduced_allocation_paths"]
    )
    observed = []

    def collect(options, *args, **kwargs):
        observed.append((options["total_searches"], dict(options["search_max"])))

    env = {
        "GITHUB_RUN_ID": "0",
        "M13_CANDIDATE_IMAGE": "candidate",
        "BASE_IMAGE": "base",
        "M13_METER_IMAGE": "meter",
        "M13_MODEL_BASE": "fixture",
        "M13_MODEL_KEY": "fixture",
        "M13_MODEL_ALIAS": "fixture-a",
        "M13_VERIFIER_ALIAS": "fixture-b",
        "M13_VERIFIER_RESOLVED": "fixture-b",
        "M13_BRAVE_KEY": "fixture",
    }
    with (
        patch.dict(os.environ, env),
        patch.object(trialmod, "run_combined", side_effect=collect),
        patch.object(trialmod, "run_components", side_effect=lambda *a, **k: None),
    ):
        for index, row in enumerate((selected_low, selected_high)):
            ident = f"{row['case_id']}-{row['repetition']:02}"
            trialmod.execute(
                root,
                digest,
                ident,
                Path(temp) / f"trial-{index}",
                {"mixed_search": True, "search_max": limits},
            )
    assert observed == [
        (1, {"control": 1, "treatment": 1, "components": 2}),
        (2, {"control": 2, "treatment": 2, "components": 2}),
    ]
    print(  # noqa: T201
        "Synthetic feasibility: 36 cases, all 10 critical cases repeated, 46 pairs, 13 equal reduced-budget pairs, 158 maximum attempts, balanced arm order. No provider calls."
    )
