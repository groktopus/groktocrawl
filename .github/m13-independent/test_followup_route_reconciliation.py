"""Reconcile both follow-up serving routes with synthetic HTTP and meter receipts."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_reconcile_meter_route46 import reconcile
from m13_route_strata import sealed_routes
from test_search_policy import order

from scripts.prepare_m13_work_order import materialize


def write(path, value):
    raw = json.dumps(value, sort_keys=True).encode()
    path.write_bytes(raw)
    path.chmod(0o600)
    return hashlib.sha256(raw).hexdigest()


def test_followup_serving_costs():
    prepared = {
        **order,
        "reuse_combined_first_pass": False,
        "preparation_search_limit": 1,
    }
    with TemporaryDirectory() as directory:
        root = Path(directory)
        launch = root / "launch"
        manifest = materialize(json.dumps(prepared).encode(), launch)
        manifest["qualification_route_overlay"] = {
            "schema_version": "m13-paired-route-overlay/1",
            "default_serving_engine": "brave",
            "alternate_serving_engine": "exa-mcp-lite",
            "alternate_allocation_paths": [
                trial["allocation_path"] for trial in manifest["trials"][:44]
            ],
        }
        digest = write(launch / "launch.json", manifest)
        assignments = sealed_routes(launch, digest, manifest["candidate_revision"])
        assert [
            assignments[trial["case_id"], trial["repetition"]]
            for trial in manifest["trials"]
        ] == ["exa-mcp-lite"] * 44 + ["brave"] * 2
        meters = root / "meters"
        meters.mkdir(mode=0o700)
        config = {
            "search_unit_microusd": 5000,
            "search_price_basis": "synthetic Brave quote",
            "alternate_search_unit_microusd": 0,
            "alternate_search_price_basis": "synthetic Exa quote",
            "windows": [],
        }

        def allocate_window(row, endpoint, result):
            trial = f"{row['case_id']}-{row['repetition']:02}"
            pair = launch / "receipts" / f"deep-{trial}"
            pair.mkdir(mode=0o700)
            write(
                pair / "assignment.json",
                {
                    "trial_id": trial,
                    "launch_sha256": digest,
                    "allocation_sha256": row["allocation_sha256"],
                    "baseline_revision": manifest["baseline_revision"],
                    "candidate_revision": manifest["candidate_revision"],
                },
            )
            write(pair / "verified.json", {"endpoint_revisions_verified": True})
            receipt_sha = write(pair / "treatment.json", {"status": "completed"})
            trial_dir = meters / trial
            window_dir = trial_dir / "treatment"
            for folder in (
                trial_dir,
                window_dir,
                window_dir / "search",
                window_dir / "model",
            ):
                folder.mkdir(mode=0o700)
            intent_name = "a" * 32 + ".intent.json"
            result_name = "a" * 32 + ".json"
            search = window_dir / "search"
            intent = write(search / intent_name, {"endpoint": endpoint})
            terminal = write(search / result_name, result)
            window = {
                "trial_id": trial,
                "arm": "treatment",
                "receipt_sha256": receipt_sha,
                "search_seal": {intent_name: intent, result_name: terminal},
                "model_seal": {},
            }
            config["windows"].append(window)
            return search / result_name, window["search_seal"]

        success = {
            "upstream_status": 200,
            "delivered": True,
            "results": 2,
            "failure_kind": None,
        }
        exa, seal = allocate_window(manifest["trials"][0], "exa-mcp-lite", success)
        allocate_window(
            manifest["trials"][44],
            "brave-web",
            {
                "upstream_status": 200,
                "delivered": True,
            },
        )

        def rows():
            return reconcile(launch, manifest, digest, meters, config)["rows"]

        def reject():
            try:
                rows()
            except ValueError:
                return
            raise AssertionError("Invalid split billing input was accepted")

        observed = rows()
        assert [row["search_engine"] for row in observed] == ["exa-mcp-lite", "brave"]
        assert [row["cost_microusd_by_service"]["search"] for row in observed] == [
            0,
            5000,
        ]
        config.pop("alternate_search_unit_microusd")
        assert rows()[0]["cost_microusd_by_service"]["search"] is None
        config["alternate_search_unit_microusd"] = 0
        write(exa, {**success, "results": 3})
        reject()
        seal[exa.name] = write(
            exa,
            {
                "upstream_status": None,
                "delivered": False,
                "results": 0,
                "failure_kind": "deadline",
            },
        )
        unknown = rows()[0]
        assert unknown["search_attempts"] == unknown["search_unresolved"] == 1
        assert unknown["cost_microusd_by_service"]["search"] is None
        exa.unlink()
        seal.pop(exa.name)
        assert rows()[0]["search_unresolved"] == 1
        seal[exa.name] = write(exa, {**success, "failure_kind": "deadline"})
        reject()
        seal[exa.name] = write(exa, success)
        intent = exa.with_name(exa.stem + ".intent.json")
        seal[intent.name] = write(intent, {"endpoint": "brave-web"})
        reject()
