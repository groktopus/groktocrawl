from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import hashlib
import json
import os

import m13_execute_work_order as work

from scripts.prepare_m13_work_order import materialize

workspace = TemporaryDirectory()
root = Path(workspace.name)
launch = root / "launch"
order = {
    "schema_version": "m13-shadow-work-order/1",
    "purpose": "decision",
    "scope_id": "offline-admission-fixture",
    "policy_version": "offline-fixture",
    "baseline_revision": "a" * 40,
    "candidate_revision": "b" * 40,
    "reference_freeze_digest": "c" * 64,
    "isolation_receipt_digest": "d" * 64,
    "source_cutoff": "2026-11-01T00:00:00Z",
    "total_searches": 2,
    "total_credits": 10,
    "deadline_ms": 120000,
    "reuse_combined_first_pass": True,
    "followup": {
        "elapsed_ms": 45000,
        "search_queries": 1,
        "fetch_attempts": 3,
        "model_attempts": 3,
        "scrape_credits": 3,
    },
    "cases": [
        {
            "case_id": f"m13-{index:012x}",
            "question": f"Synthetic fixture question {index}?",
            "repetitions": 2 if index < 10 else 1,
            "component_proposal": {"claim":"A release is available.","relevance":"Availability matters.","alternatives":[],"disconfirming_or_narrowing_evidence":"A restriction is documented.","obligation":{"authority":"Publisher","temporal_scope":"Current","applicability":"All users","independence":"Distinct origin"}},
        }
        for index in range(36)
    ],
}
manifest = materialize(json.dumps(order).encode(), launch)
manifest["qualification_route_overlay"] = {
    "schema_version": "m13-paired-route-overlay/1",
    "default_serving_engine": "brave",
    "alternate_serving_engine": "bing-rss",
    "alternate_allocation_paths": [
        r["allocation_path"] for r in manifest["trials"][:9]
    ],
}
(launch / "launch.json").write_text(json.dumps(manifest, sort_keys=True, indent=2))
raw = (launch / "launch.json").read_bytes()
launch_sha = hashlib.sha256(raw).hexdigest()
policy = {
    "model_gateway_quotes": {name: {"resolved_model": name, "input_usd_per_token": "0.1", "output_usd_per_token": "0.2", "basis": "fixture"} for name in ("incumbent", "verifier")},
    "search_max": {"control": 2, "treatment": 2, "components": 2},
    "discovery_engine": "bing-rss",
    "independent46_previous_sha256": "f" * 64,
    "frozen_components": True,
    "retained_prefix": {"launch_sha256": launch_sha, "archive_sha256": "a" * 64, "completed": 9, "ungradable": {}},
    "live_isolation_receipt_sha256": "d" * 64,
    "brave_price_sha256": "e" * 64,
    "verifier_response_format": "json_schema",
    "verifier_contract_sha256": "e7902e9b8adb87a8787c2848d2e991ed79fc0918b195df251e1a33df635236ca",
    "verifier_confidence_scale_sha256": "88b888c4be805a21b45beee0482323d86774e05b069a2621f636766fce2ebf79",
}

budget = {
    "phase_allocations": {
        "calibration": {"ceiling": 14, "settled_attempts": 9},
        "requalification": {"ceiling": 7},
        "decision": {"ceiling": 315},
    },
    "retained_reservations": 345,
    "attempted_requests": 345,
}


def exercise(*, missing=False, invalid=False, ungradable=False, bing_failure=False, quote_failure=False):
    calls = []

    def ledger(action, **kwargs):
        calls.append((action, kwargs))
        if action == "status":
            return budget
        assert action == "admit" and kwargs["projected"] == 148
        assert kwargs["decision_retry"]["prefix_sha256"] == "a" * 64

    def execution(*args, **kwargs):
        case = args[2]
        assert case not in {f"{row['case_id']}-{row['repetition']:02d}" for row in manifest["trials"][:9]}
        calls.append(("execute", {}))

    with TemporaryDirectory() as temp:
        environment = {"M13_ADMITTED_PHASE": "successor46-resume", "M13_SEARCH_CONFIG": "/fixture", "M13_MODEL_ALIAS": "incumbent", "M13_VERIFIER_ALIAS": "verifier"}
        candidate_policy = deepcopy(policy)
        if invalid:
            candidate_policy["verifier_confidence_scale_sha256"] = "0" * 64
        with (
            patch.dict(os.environ, environment),
            patch.object(work, "campaign_ledger", side_effect=ledger),
            patch.object(work, "execute", side_effect=execution),
            patch.object(work, "alternate_route_unavailable", return_value=False),
            patch.object(
                work, "alternate_serving_unavailable", return_value=bing_failure
            ),
            patch.object(work, "has_component_receipts", return_value=not missing),
            patch.object(
                work,
                "ungradable_comparisons",
                return_value={"matched_discovery"} if ungradable else set(),
            ),
            patch.object(work, "combined_accounting_available", return_value=True),
            patch.object(work, "estimate_model", return_value=None if quote_failure else 0),
            patch.object(
                work, "combined_completion_counts_available", return_value=True
            ),
        ):
            try:
                status = work.execute_batch(
                    Path(temp), launch, launch_sha, candidate_policy
                )
            except ValueError:
                if invalid:
                    assert [name for name, _ in calls] == ["status"]
                    return
                raise
            if invalid:
                raise AssertionError("invalid policy admitted")
            assert sum(name == "admit" for name, _ in calls) == 1
            assert sum(name == "execute" for name, _ in calls) == (
                1 if missing or bing_failure or quote_failure else 5 if ungradable else 37
            )
            assert status[1] == (
                "quoted_model_cost_unavailable"
                if quote_failure
                else "alternate_serving_unavailable"
                if bing_failure
                else "component_input_receipts_unavailable"
                if missing
                else "pair_reliability_unreachable"
                if ungradable
                else None
            )


exercise()
exercise(missing=True)
exercise(invalid=True)
exercise(ungradable=True)

exercise(quote_failure=True)
print(
    "Offline entry point admitted 148, honored missing-receipt and unreachable-gate stops, and rejected a wrong verifier binding. Provider calls: zero."
)

# A legitimate no-claim terminal must reconcile exactly; incomplete traces fail.
with TemporaryDirectory() as temp:
    trial = Path(temp)
    case, research = "synthetic-case-01", "synthetic-research"
    combined = trial / "receipts" / f"combined-{case}"
    meter = trial / "meter" / "treatment" / "model"
    combined.mkdir(parents=True)
    meter.mkdir(parents=True)
    trace = {"research_id": research, "outcome": "unverified_no_claim", "calls": [
        {"outcome": "success", "stage": "plan", "requested_model": "g", "resolved_model": "g-model", "input_tokens": 2, "output_tokens": 1}
    ]}
    (combined / "provider-calls.json").write_text(json.dumps(trace))
    (meter / "call.intent.json").write_text(json.dumps({"model": "g"}))
    (meter / "call.json").write_text(json.dumps({"delivered": True, "upstream_status": 200, "provider_call_id": "one", "requested_model": "g", "reported_model": "g-model", "input_tokens": 2, "output_tokens": 1}))
    assert work.combined_completion_counts_available(trial, case, research)
    trace["calls"] = []
    (combined / "provider-calls.json").write_text(json.dumps(trace))
    assert not work.combined_completion_counts_available(trial, case, research)
print("No-claim accounting accepts matched receipts and rejects incomplete traces.")
