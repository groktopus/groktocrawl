"""Test that the free-search plan preserves paired acquisition limits."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_capped_search_policy import (
    FREE_WEB_BACKEND_IMAGE,
    FREE_WEB_ENGINE,
    validate_search_plan,
)
from test_search_policy import order

from scripts.prepare_m13_work_order import materialize


def test_all_pairs_use_the_pinned_free_route():
    with TemporaryDirectory() as directory:
        root = Path(directory) / "launch"
        manifest = materialize(
            json.dumps(
                {
                    **order,
                    "reuse_combined_first_pass": False,
                    "preparation_search_limit": 1,
                }
            ).encode(),
            root,
        )
        overlay = {
            "schema_version": "m13-single-route-overlay/1",
            "serving_engine": FREE_WEB_ENGINE,
            "component_engine": FREE_WEB_ENGINE,
            "backend_image": FREE_WEB_BACKEND_IMAGE,
        }
        manifest["qualification_route_overlay"] = overlay
        limits = {"control": 2, "treatment": 2, "components": 3}
        flags = {
            "free_web": True,
            "split_discovery": True,
            "paired_route": True,
            "frozen_components": True,
            "separate_components": True,
        }

        def validate(*, prior=0, caps=limits, options=flags):
            raw = json.dumps(manifest, sort_keys=True).encode()
            (root / "launch.json").write_bytes(raw)
            return validate_search_plan(
                root, hashlib.sha256(raw).hexdigest(), caps, prior, **options
            )

        def reject(**kwargs):
            try:
                validate(**kwargs)
            except ValueError:
                return
            raise AssertionError("An invalid all-free search envelope was admitted")

        assert validate() == 0
        reject(prior=1)
        reject(caps={**limits, "treatment": 3})
        reject(options={**flags, "followup_split": True})
        reject(options={**flags, "frozen_components": False})
        for key, value in (
            ("serving_engine", "brave"),
            ("component_engine", "exa-mcp-lite"),
            ("backend_image", "searxng:latest"),
        ):
            manifest["qualification_route_overlay"] = {**overlay, key: value}
            reject()
        manifest["qualification_route_overlay"] = overlay
        reference = root / manifest["trials"][-1]["component_proposal_path"]
        reference.write_bytes(reference.read_bytes() + b" ")
        reject()
