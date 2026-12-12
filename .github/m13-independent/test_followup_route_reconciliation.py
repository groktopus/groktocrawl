"""Reconcile both follow-up serving routes with synthetic HTTP and meter receipts."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_capped_search_policy import FREE_WEB_BACKEND_IMAGE, FREE_WEB_ENGINE
from m13_reconcile_meter_route46 import reconcile
from m13_route_strata import sealed_routes
from test_search_policy import order

from scripts.prepare_m13_work_order import materialize


def write(path, value):
    raw = json.dumps(value, sort_keys=True).encode()
    path.write_bytes(raw)
    path.chmod(0o600)
    return hashlib.sha256(raw).hexdigest()


def test_followup_serving_costs(*, free_web=False):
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
        alternate_engine = "exa-mcp-lite"
        if free_web:
            alternate_engine = FREE_WEB_ENGINE
            manifest["qualification_route_overlay"] = {
                "schema_version": "m13-single-route-overlay/1",
                "serving_engine": FREE_WEB_ENGINE,
                "component_engine": FREE_WEB_ENGINE,
                "backend_image": FREE_WEB_BACKEND_IMAGE,
            }
        digest = write(launch / "launch.json", manifest)
        assignments = sealed_routes(launch, digest, manifest["candidate_revision"])
        expected_engines = (
            [FREE_WEB_ENGINE] * 46
            if free_web
            else ["exa-mcp-lite"] * 44 + ["brave"] * 2
        )
        assert [
            assignments[trial["case_id"], trial["repetition"]]
            for trial in manifest["trials"]
        ] == expected_engines
        meters = root / "meters"
        meters.mkdir(mode=0o700)
        config = {
            "search_unit_microusd": 5000,
            "search_price_basis": "synthetic Brave quote",
            "alternate_search_unit_microusd": 0,
            "alternate_search_price_basis": "synthetic Exa quote",
            "windows": [],
        }

        if free_web:
            config = {"windows": []}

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
        alternate_receipt, seal = allocate_window(
            manifest["trials"][0], alternate_engine, success
        )
        if free_web:
            allocate_window(manifest["trials"][44], alternate_engine, success)
        else:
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
        assert [row["search_engine"] for row in observed] == [
            expected_engines[0],
            expected_engines[44],
        ]
        assert [row["cost_microusd_by_service"]["search"] for row in observed] == [
            0,
            0 if free_web else 5000,
        ]
        if free_web:
            config["search_unit_microusd"] = 5000
            reject()
            config.pop("search_unit_microusd")
        # Both serving routes use the same admitted model tariff even when the
        # gateway successfully falls back to another reported model.
        config["model_gateway_quotes"] = {
            "fixture": {
                "resolved_model": "primary-model",
                "input_usd_per_token": "0.0000001",
                "output_usd_per_token": "0.0000005",
                "basis": "synthetic route tariff",
            }
        }
        window = config["windows"][0]
        model = meters / window["trial_id"] / window["arm"] / "model"
        intent = "b" * 32 + ".intent.json"
        result = "b" * 32 + ".json"
        completion = {
            "requested_model": "fixture",
            "reported_model": "fallback-model",
            "upstream_status": 200,
            "delivered": True,
            "input_tokens": 1000,
            "output_tokens": 500,
            "provider_call_id": "fixture-charged-call",
            "provider_reported_cost_usd": "0.01",
        }
        window["model_seal"] = {
            intent: write(model / intent, {"model": "fixture"}),
            result: write(model / result, completion),
        }
        billed = rows()[0]
        assert billed["model_cost_basis"] == "gateway_route_quote_estimate"
        assert billed["cost_microusd_by_service"]["model"] == 350
        assert billed["model_provider_cost_microusd"] == 10000
        completion["output_tokens"] = None
        window["model_seal"][result] = write(model / result, completion)
        missing_usage = rows()[0]
        assert missing_usage["cost_microusd_by_service"]["model"] is None
        assert missing_usage["model_provider_cost_microusd"] == 10000

        if not free_web:
            config.pop("alternate_search_unit_microusd")
            assert rows()[0]["cost_microusd_by_service"]["search"] is None
            config["alternate_search_unit_microusd"] = 0
        write(alternate_receipt, {**success, "results": 3})
        reject()
        seal[alternate_receipt.name] = write(
            alternate_receipt,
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
        alternate_receipt.unlink()
        seal.pop(alternate_receipt.name)
        assert rows()[0]["search_unresolved"] == 1
        seal[alternate_receipt.name] = write(
            alternate_receipt, {**success, "failure_kind": "deadline"}
        )
        reject()
        seal[alternate_receipt.name] = write(alternate_receipt, success)
        intent = alternate_receipt.with_name(alternate_receipt.stem + ".intent.json")
        seal[intent.name] = write(intent, {"endpoint": "brave-web"})
        reject()
