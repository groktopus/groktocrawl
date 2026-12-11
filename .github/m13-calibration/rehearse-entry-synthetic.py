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
    "reuse_combined_claim_plan": True,
    "followup": {"elapsed_ms":45000, "search_queries":1, "fetch_attempts":3,
                 "model_attempts":3, "scrape_credits":3},
    "cases": [
        {"case_id":f"m13-{index:012x}", "question":f"Synthetic fixture question {index}?",
         "repetitions":2 if index < 9 else 1}
        for index in range(36)
    ],
}
materialize(json.dumps(order).encode(), launch)
raw = (launch / "launch.json").read_bytes()
launch_sha = hashlib.sha256(raw).hexdigest()
policy = {
    "search_max":{"control":2,"treatment":2,"components":2},
    "discovery_engine":"bing-rss",
    "live_isolation_receipt_sha256":"d"*64,
    "brave_price_sha256":"e"*64,
    "verifier_response_format":"json_schema",
    "verifier_contract_sha256":"e7902e9b8adb87a8787c2848d2e991ed79fc0918b195df251e1a33df635236ca",
    "verifier_confidence_scale_sha256":"88b888c4be805a21b45beee0482323d86774e05b069a2621f636766fce2ebf79",
}

budget = {
    "phase_allocations": {
        "calibration": {"ceiling": 14, "settled_attempts": 9},
        "requalification": {"ceiling": 7},
        "decision": {"ceiling": 315},
    },
    "retained_reservations": 260,
    "attempted_requests": 260,
}

def exercise(*, missing=False, invalid=False, ungradable=False):
    calls = []
    def ledger(action, **kwargs):
        calls.append((action, kwargs))
        if action == "status":
            return budget
        assert action == "admit" and kwargs["projected"] == 180
        assert kwargs["decision_retry"]["stopped_launch"] == "5456af2d8192899c5026de39e1d1580559ae6010e03a46600b793edea768363e"
    def execution(*args, **kwargs):
        calls.append(("execute", {}))
    with TemporaryDirectory() as temp:
        environment = {"M13_ADMITTED_PHASE": "split-decision", "M13_SEARCH_CONFIG": "/fixture"}
        candidate_policy = deepcopy(policy)
        if invalid:
            candidate_policy["verifier_confidence_scale_sha256"] = "0"*64
        with (
            patch.dict(os.environ, environment),
            patch.object(work, "campaign_ledger", side_effect=ledger),
            patch.object(work, "execute", side_effect=execution),
            patch.object(work, "alternate_route_unavailable", return_value=False),
            patch.object(work, "has_component_receipts", return_value=not missing),
            patch.object(work, "ungradable_comparisons", return_value={"matched_discovery"} if ungradable else set()),
            patch.object(work, "combined_accounting_available", return_value=True),
            patch.object(work, "combined_completion_counts_available", return_value=True),
        ):
            try:
                status = work.execute_batch(Path(temp), launch, launch_sha, candidate_policy)
            except ValueError:
                if invalid:
                    assert [name for name, _ in calls] == ["status"]
                    return
                raise
            if invalid:
                raise AssertionError("invalid policy admitted")
            assert sum(name == "admit" for name, _ in calls) == 1
            assert sum(name == "execute" for name, _ in calls) == (1 if missing else 5 if ungradable else 45)
            assert status[1] == ("component_input_receipts_unavailable" if missing else "pair_reliability_unreachable" if ungradable else None)

exercise()
exercise(missing=True)
exercise(invalid=True)
exercise(ungradable=True)
print("Offline entry point admitted 180, honored missing-receipt and unreachable-gate stops, and rejected a wrong verifier binding. Provider calls: zero.")
