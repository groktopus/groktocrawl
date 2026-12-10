"""Verify durable phase admission across separate no-network containers."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

from scripts.m13_brave_budget import BraveBudget

CALIBRATION = "c" * 64


def refused(operation):
    try:
        operation()
    except ValueError:
        return
    raise RuntimeError("Unallocated campaign phase was admitted")


def prepare(path):
    budget = BraveBudget.initialize(path)
    refused(lambda: budget.admit_launch("decision", "e" * 64, 315))
    budget.admit_launch("calibration", CALIBRATION, 14)
    if not budget.reserve("synthetic-attempt"):
        raise RuntimeError("New fixture ledger was exhausted")
    refused(lambda: budget.admit_launch("decision", "e" * 64, 315))
    budget.mark_calibration_qualified(CALIBRATION)


def verify(path):
    budget = BraveBudget(path)
    refused(lambda: budget.admit_launch("calibration", "d" * 64, 14))

    def attempt(identity):
        try:
            BraveBudget(path).admit_launch("decision", identity * 64, 315)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        admitted = sum(pool.map(attempt, "1234"))
    status = budget.status()
    if (
        admitted != 1
        or status["phase_allocations"]
        != {
            "calibration": {"ceiling": 14, "qualified": True},
            "decision": {"ceiling": 315, "qualified": False},
        }
        or status["retained_reservations"] != 1
        or status["request_limit"] != 332
    ):
        raise RuntimeError("Fixture did not retain exact reservations")
    print(
        json.dumps(
            {
                "schema_version": "m13-campaign-admission/1",
                "calibration_budget": 14,
                "held_out_budget": 315,
                "campaign_limit": 332,
                "competing_decision_launches_admitted": admitted,
                "quota_retained_across_containers": True,
                "provider_calls": 0,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    (phase,) = sys.argv[1:]
    path = Path("/milestone-budget/campaign-fixture.sqlite3")
    if phase == "prepare":
        prepare(path)
    elif phase == "verify":
        verify(path)
    else:
        raise ValueError("Unexpected rehearsal phase")
