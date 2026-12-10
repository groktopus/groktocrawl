"""Exercise the terminal receipt stop with synthetic offline inputs."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_execute_work_order import has_component_receipts


def write(path, value):
    path.write_text(json.dumps(value))


with TemporaryDirectory() as temp:
    receipts = Path(temp)
    case, research_id = "rehearsal", "offline-fixture"
    fixed_dir = receipts / f"fixed-control-{case}"
    fixed_dir.mkdir()
    write(fixed_dir / "control.json", {"packet_set_digest": "f" * 64})

    def bundle(name, arm, **result):
        path = receipts / f"{name}.json"
        write(path, {
            "schema_version": "claim-shadow-bundle/1",
            "job": {"research_id": research_id},
            "result": {
                "arm": arm, "prepared_packets": [], "assessments": [],
                "followup": None, **result,
            },
        })
        return path

    bundle("prepare", "fixed_packet", prepared_packets=[{}])
    fixed = bundle("assess", "fixed_packet", assessments=[{}])
    budget = {"queries_started": 1, "fetch_attempts": 0}
    bundle("ordinary", "ordinary_followup", followup=budget)
    targeted = bundle("targeted", "targeted_followup", followup=budget)
    assert has_component_receipts(receipts, case, research_id)
    assert not has_component_receipts(receipts, case, "unrelated-research")
    targeted.unlink()
    bundle("targeted", "targeted_followup")
    assert not has_component_receipts(receipts, case, research_id)
    bundle("targeted", "targeted_followup", followup=budget)
    fixed.unlink()
    bundle("assess", "fixed_packet", assessments=[{}, {}])
    assert not has_component_receipts(receipts, case, research_id)

print("Missing or unmatched component input receipts stop the split before the next dispatch.")
