import collections, hashlib, json, tempfile
from pathlib import Path
import os
from unittest.mock import patch
import m13_capped_search_policy as policy
from agent.research.claim_baseline import BaselineAllocation
from scripts.prepare_m13_work_order import materialize, read_launch_step
from scripts.serve_m13_candidate import combined_research
from m13_route_strata import sealed_routes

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
    "policy_version": "paired-route-fixture",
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


async def ordinary(**kwargs):
    return {}


with tempfile.TemporaryDirectory() as temp:
    root = Path(temp) / "launch"
    manifest = materialize(json.dumps(order).encode(), root)
    rows = manifest["trials"]
    assert len(rows) == 46
    groups = {
        i: [row for row in rows if int(row["case_id"][4:], 16) % 3 == i]
        for i in range(3)
    }
    chosen = [*groups[0][:3], *groups[1][:2], *groups[2][:2]]
    assert len(chosen) == len({x["allocation_path"] for x in chosen}) == 7
    manifest["qualification_route_overlay"] = {
        "schema_version": "m13-paired-route-overlay/1",
        "default_serving_engine": "brave",
        "alternate_serving_engine": "bing-rss",
        "alternate_allocation_paths": sorted(x["allocation_path"] for x in chosen),
    }
    raw = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    (root / "launch.json").write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    routes = []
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
        assert (
            allocation.total_searches == 2 and allocation.followup.search_queries == 1
        )
        assert callable(combined_research(ordinary, allocation, Path(temp) / "unused"))
        routes.append(
            "bing"
            if row["allocation_path"]
            in manifest["qualification_route_overlay"]["alternate_allocation_paths"]
            else "brave"
        )
    assert collections.Counter(routes) == {"bing": 7, "brave": 39}
    assert routes.count("brave") * 2 * 2 == 156
    assert sum(x["repetitions"] == 2 for x in cases) == 10
    limits = {"control": 2, "treatment": 2, "components": 2}
    kw = {"require_reuse": True, "split_discovery": True, "paired_route": True}
    assert policy.validate_search_plan(root, digest, limits, 337, **kw) == 156
    assert collections.Counter(sealed_routes(root, digest, "b" * 40).values()) == {
        "brave": 39,
        "bing-rss": 7,
    }
    try:
        sealed_routes(root, digest, "c" * 40)
    except ValueError:
        pass
    else:
        raise AssertionError("Unbound candidate accepted")
    for bad_prior, bad_limits in ((338, limits), (337, dict(limits, control=1))):
        try:
            policy.validate_search_plan(root, digest, bad_limits, bad_prior, **kw)
        except ValueError:
            pass
        else:
            raise AssertionError("Wrong ledger or arm limit admitted")
    bad = manifest.copy()
    bad["qualification_route_overlay"] = dict(manifest["qualification_route_overlay"])
    bad["qualification_route_overlay"]["alternate_allocation_paths"] = bad[
        "qualification_route_overlay"
    ]["alternate_allocation_paths"][:-1]
    body = json.dumps(bad, sort_keys=True, indent=2).encode()
    (root / "launch.json").write_bytes(body)
    try:
        policy.validate_search_plan(
            root, hashlib.sha256(body).hexdigest(), limits, 337, **kw
        )
    except ValueError:
        pass
    else:
        raise AssertionError("Missing route assignment admitted")
    for mutation in ("duplicate", "unknown", "wrong_engine"):
        bad = json.loads(raw)
        overlay = bad["qualification_route_overlay"]
        if mutation == "duplicate":
            overlay["alternate_allocation_paths"][-1] = overlay[
                "alternate_allocation_paths"
            ][0]
        elif mutation == "unknown":
            overlay["alternate_allocation_paths"][-1] = "cases/m13-000000000fff-01.json"
        else:
            overlay["alternate_serving_engine"] = "unapproved"
        body = json.dumps(bad, sort_keys=True, indent=2).encode()
        (root / "launch.json").write_bytes(body)
        try:
            policy.validate_search_plan(
                root, hashlib.sha256(body).hexdigest(), limits, 337, **kw
            )
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid route overlay accepted: " + mutation)
    (root / "launch.json").write_bytes(raw)
    changed = root / rows[0]["allocation_path"]
    changed.write_bytes(changed.read_bytes() + b" ")
    try:
        policy.validate_search_plan(root, digest, limits, 337, **kw)
    except ValueError:
        pass
    else:
        raise AssertionError("Altered allocation admitted")
    # Restore the synthetic allocation after the intentional tamper test.
    changed.write_bytes(changed.read_bytes()[:-1])
    import m13_execute_live_trial as trialmod

    selected_bing = next(
        row
        for row in rows
        if row["allocation_path"]
        in manifest["qualification_route_overlay"]["alternate_allocation_paths"]
    )
    selected_brave = next(
        row
        for row in rows
        if row["allocation_path"]
        not in manifest["qualification_route_overlay"]["alternate_allocation_paths"]
    )
    observed = []

    def collect(options, *args, **kwargs):
        observed.append(
            (
                options["serving_engine"],
                options["total_searches"],
                dict(options["search_max"]),
            )
        )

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
        for index, row in enumerate((selected_bing, selected_brave)):
            ident = f"{row['case_id']}-{row['repetition']:02}"
            trialmod.execute(
                root,
                digest,
                ident,
                Path(temp) / f"trial-{index}",
                {"paired_route": True, "search_max": limits},
            )
    assert observed == [("bing-rss", 2, limits), ("brave", 2, limits)]
    print(
        "Synthetic route feasibility: 46 pairs, every job retains two searches and the real first-pass boundary; 39 paired Brave routes cap at 156 attempts, seven paired Bing routes; no provider calls."
    )
