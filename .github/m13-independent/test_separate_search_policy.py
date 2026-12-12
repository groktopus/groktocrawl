"""Rehearse the fresh allocation with synthetic inputs and no providers."""

import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_capped_search_policy import validate_search_plan
from test_search_policy import order

from scripts.prepare_m13_work_order import materialize


def check():
    prepared = {
        **order,
        "reuse_combined_first_pass": False,
        "preparation_search_limit": 1,
    }
    with TemporaryDirectory() as directory:
        root = Path(directory) / "launch"
        manifest = materialize(json.dumps(prepared).encode(), root)
        overlay = {
            "schema_version": "m13-paired-route-overlay/1",
            "default_serving_engine": "brave",
            "alternate_serving_engine": "bing-rss",
            "alternate_allocation_paths": [
                trial["allocation_path"] for trial in manifest["trials"][:23]
            ],
        }
        manifest["qualification_route_overlay"] = overlay
        routes = overlay["alternate_allocation_paths"].copy()
        limits = {"control": 2, "treatment": 2, "components": 3}
        flags = {
            "split_discovery": True,
            "paired_route": True,
            "frozen_components": True,
            "separate_components": True,
        }

        def digest_manifest():
            body = json.dumps(manifest, sort_keys=True).encode()
            (root / "launch.json").write_bytes(body)
            return hashlib.sha256(body).hexdigest()

        def must_reject(digest, used=399, *, ceilings=limits, options=flags):
            try:
                validate_search_plan(root, digest, ceilings, used, **options)
            except ValueError:
                return
            raise AssertionError(
                "Accepted a changed budget, route, or component binding"
            )

        admitted = digest_manifest()
        assert validate_search_plan(root, admitted, limits, 399, **flags) == 92
        must_reject(admitted, used=400)
        must_reject(admitted, ceilings=limits | {"components": 2})
        must_reject(admitted, options=flags | {"separate_components": False})
        overlay["alternate_allocation_paths"] = routes[:-1]
        must_reject(digest_manifest())
        overlay["alternate_allocation_paths"] = [*routes[:-1], routes[0]]
        must_reject(digest_manifest())
        overlay["alternate_allocation_paths"] = routes
        overlay["alternate_serving_engine"] = "brave"
        must_reject(digest_manifest())
        overlay["alternate_serving_engine"] = "bing-rss"
        admitted = digest_manifest()
        component = root / manifest["trials"][0]["component_proposal_path"]
        component.write_bytes(component.read_bytes() + b" ")
        must_reject(admitted)
    sys.stdout.write(
        "46-pair rehearsal reserved at most 92 Brave attempts. Seven altered allocations or bindings were rejected."
        + "\n"
    )


if __name__ == "__main__":
    check()
