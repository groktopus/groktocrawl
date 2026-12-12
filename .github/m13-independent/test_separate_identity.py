"""Confirm provenance follows component preparation rather than the serving worker."""

import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import check_identity
from test_search_policy import order

from scripts.prepare_m13_work_order import materialize


@dataclass
class Call:
    stage: str
    resolved_model: str
    outcome: str = "success"


def exercise(*, source_model):
    prepared = {
        **order,
        "reuse_combined_first_pass": False,
        "preparation_search_limit": 1,
    }
    with TemporaryDirectory() as temp:
        launch = Path(temp) / "launch"
        manifest = materialize(json.dumps(prepared).encode(), launch)
        first = manifest["trials"][0]
        receipt = launch / "receipts" / "fixture.json"
        receipt.write_text(
            json.dumps(
                {
                    "schema_version": "claim-shadow-bundle/1",
                    "job": {"research_id": first["research_id"]},
                    "result": {
                        "arm": "targeted_followup",
                        "plan": {"fixture": True},
                        "assessments": [
                            {
                                "attempt": {
                                    "resolved_model": "fixture-verifier",
                                    "status": "assessed",
                                }
                            }
                        ],
                    },
                }
            )
        )
        earlier = SimpleNamespace(
            outcome="complete",
            ordinary_job=object(),
            control={"coverage": {"gap_check": {"status": "budget_exhausted"}}},
            provider_calls=(
                Call("plan", source_model),
                Call("synthesis", source_model),
            ),
        )
        plan = SimpleNamespace(model_dump=lambda **_: {"fixture": True})
        with (
            patch.object(
                check_identity, "read_baseline_preparation", return_value=earlier
            ),
            patch.object(
                check_identity,
                "bind_frozen_component_plan",
                new=AsyncMock(return_value=plan),
            ),
        ):
            return asyncio.run(
                check_identity.inspect(launch, launch / "receipts", flat=True)
            )


if __name__ == "__main__":
    assert exercise(source_model="fixture-incumbent") == {"distinct": 1}
    assert exercise(source_model="fixture-verifier") == {"shared": 1}
    sys.stdout.write(
        "Separate preparation provenance accepts different models and detects shared identity without a serving capture."
        + "\n"
    )
