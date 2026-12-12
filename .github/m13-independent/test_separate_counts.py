"""Count only exact relay-confirmed completions on failed worker traces."""

import json
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_reconcile_completed_stages import reconciled_counts


def check():
    completion = {
        "stage": "plan",
        "outcome": "success",
        "requested_model": "alias",
        "resolved_model": "incumbent",
        "input_tokens": 4,
        "output_tokens": 2,
    }
    skipped = {
        "stage": "claim_challenge_planner",
        "outcome": "cancelled",
        "requested_model": "alias",
        "resolved_model": None,
        "input_tokens": None,
        "output_tokens": None,
    }
    trace = {
        "research_id": "fixture",
        "outcome": "failed",
        "calls": [
            completion,
            skipped,
            {**skipped, "stage": "synthesis", "outcome": "provider_error"},
        ],
    }
    receipt = {
        "provider_call_id": "confirmed",
        "upstream_status": 200,
        "delivered": True,
        "requested_model": "alias",
        "reported_model": "incumbent",
        "input_tokens": 4,
        "output_tokens": 2,
    }
    with TemporaryDirectory() as directory:
        ledger = Path(directory)
        (ledger / "a.intent.json").write_text('{"model":"alias"}')
        (ledger / "a.json").write_text(json.dumps(receipt))
        assert reconciled_counts(trace, "fixture", ledger) == {
            "planner_completions": 1,
            "verifier_completions": 0,
        }
        for field in ("resolved_model", "output_tokens"):
            invalid = deepcopy(trace)
            invalid["calls"][1][field] = "unexpected"
            assert reconciled_counts(invalid, "fixture", ledger) is None
        invalid = deepcopy(trace)
        invalid["calls"][1]["outcome"] = "unclassified"
        assert reconciled_counts(invalid, "fixture", ledger) is None
        (ledger / "b.intent.json").write_text('{"model":"alias"}')
        assert reconciled_counts(trace, "fixture", ledger) is None
        (ledger / "b.json").write_text(
            json.dumps({**receipt, "provider_call_id": "extra"})
        )
        assert reconciled_counts(trace, "fixture", ledger) is None
    sys.stdout.write(
        "Only exact completed calls count; unmatched relay activity stays unresolved.\n"
    )


if __name__ == "__main__":
    check()
