"""Exercise the 46-pair split policy with a public synthetic launch."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_capped_search_policy import validate_search_plan
from scripts.prepare_m13_work_order import materialize
from test_search_policy import order


def test_followup_split_binds_44_alternate_pairs_and_eight_brave_attempts():
    with TemporaryDirectory() as directory:
        root = Path(directory) / "launch"
        prepared = {**order, "reuse_combined_first_pass": False, "preparation_search_limit": 1}
        manifest = materialize(json.dumps(prepared).encode(), root)
        assert len(manifest["trials"]) == 46
        paths = [trial["allocation_path"] for trial in manifest["trials"]]
        overlay = {
            "schema_version": "m13-paired-route-overlay/1",
            "default_serving_engine": "brave",
            "alternate_serving_engine": "exa-mcp-lite",
            "alternate_allocation_paths": paths[:44],
        }
        manifest["qualification_route_overlay"] = overlay
        limits = {"control": 2, "treatment": 2, "components": 3}
        flags = {
            "split_discovery": True,
            "paired_route": True,
            "frozen_components": True,
            "separate_components": True,
            "followup_split": True,
        }

        def seal():
            raw = json.dumps(manifest, sort_keys=True).encode()
            (root / "launch.json").write_bytes(raw)
            return hashlib.sha256(raw).hexdigest()

        def reject(digest, used=481, *, use_limits=limits, options=flags):
            try:
                validate_search_plan(root, digest, use_limits, used, **options)
            except ValueError:
                return
            raise AssertionError("An invalid follow-up envelope passed preflight")

        admitted = seal()
        assert validate_search_plan(root, admitted, limits, 481, **flags) == 8
        reject(admitted, used=482)
        reject(admitted, use_limits={**limits, "treatment": 3})
        reject(admitted, options={**flags, "frozen_components": False})
        reject(admitted, options={**flags, "bounded_split": True})
        for invalid in (paths[:43], [*paths[:43], paths[0]], [*paths[:43], paths[-1]]):
            overlay["alternate_allocation_paths"] = invalid
            reject(seal())
        overlay["alternate_allocation_paths"] = paths[:44]
        overlay["alternate_serving_engine"] = "bing-rss"
        reject(seal())
        overlay["alternate_serving_engine"] = "exa-mcp-lite"
        admitted = seal()
        reference = root / manifest["trials"][-1]["component_proposal_path"]
        reference.write_bytes(reference.read_bytes() + b" ")
        reject(admitted)
