"""Rehearse runner admission and the per-pair route without Docker or provider access."""

import hashlib
import json
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import m13_execute_live_trial as live
import m13_execute_work_order as work
from test_search_policy import order

from scripts.prepare_m13_work_order import materialize


def check(*, resume=False):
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
            "alternate_serving_engine": "bing-rss",
            "alternate_allocation_paths": [
                trial["allocation_path"] for trial in manifest["trials"][:23]
            ],
        }
        body = json.dumps(manifest, sort_keys=True).encode()
        (launch / "launch.json").write_bytes(body)
        digest = hashlib.sha256(body).hexdigest()
        policy = {
            "search_max": {"control": 2, "treatment": 2, "components": 3},
            "frozen_components": True,
            "discovery_engine": "bing-rss",
            "live_isolation_receipt_sha256": "c" * 64,
            "brave_price_sha256": "e" * 64,
            "separate_preparation_previous_sha256": "f" * 64,
            "verifier_response_format": "json_schema",
            "verifier_contract_sha256": "e7902e9b8adb87a8787c2848d2e991ed79fc0918b195df251e1a33df635236ca",
            "verifier_confidence_scale_sha256": "88b888c4be805a21b45beee0482323d86774e05b069a2621f636766fce2ebf79",
            "model_gateway_quotes": {
                name: {
                    "resolved_model": name,
                    "input_usd_per_token": "0.1",
                    "output_usd_per_token": "0.2",
                    "basis": "fixture",
                }
                for name in ("incumbent", "verifier")
            },
        }
        if resume:
            policy["retained_prefix"] = {
                "launch_sha256": digest,
                "archive_sha256": "9" * 64,
                "completed": 10,
                "ungradable": {"combined_job": 2},
            }
        events = []
        phase = "separate-preparation46-resume" if resume else "separate-preparation46"

        def ledger(action, **kwargs):
            if action == "status":
                return {
                    "phase_allocations": {},
                    "retained_reservations": 399,
                    "attempted_requests": 399,
                }
            assert action == "admit"
            assert kwargs["phase"] == phase
            assert kwargs["projected"] == 92
            assert kwargs["decision_retry"] == (
                {"archive_sha256": "9" * 64} if resume else {"previous": "f" * 64}
            )
            assert kwargs["launch_sha"] == digest
            events.append(("admitted", action))

        def serving(options, allocation, _root):
            assert options["split_discovery"] is True
            assert options["separate_components"] is True
            assert options["decision_retry_manifest"] == digest
            assert not options["reuse_combined_first_pass"]
            assert events[0] == ("admitted", "admit")
            if resume:
                retained = {
                    f"{row['case_id']}-{row['repetition']:02d}"
                    for row in manifest["trials"][:10]
                }
                assert options["trial_id"] not in retained
            events.append(("serve", options["serving_engine"]))

        def component(options, allocation, _root, _trial, *, retained_preparation):
            assert retained_preparation is None
            assert options["search_max"]["components"] == 3
            assert options["discovery_engine"] == "bing-rss"
            events.append(("components", options["discovery_engine"]))

        environment = {
            "M13_ADMITTED_PHASE": phase,
            "M13_SEARCH_CONFIG": "/fixture",
            "M13_MODEL_ALIAS": "incumbent",
            "M13_VERIFIER_ALIAS": "verifier",
        }
        for key in (
            "GITHUB_RUN_ID",
            "M13_CANDIDATE_IMAGE",
            "BASE_IMAGE",
            "M13_METER_IMAGE",
            "M13_MODEL_BASE",
            "M13_MODEL_KEY",
            "M13_VERIFIER_RESOLVED",
            "M13_BRAVE_KEY",
        ):
            environment[key] = "fixture"
        output = root / "run"
        output.mkdir()
        with ExitStack() as patcher:
            patcher.enter_context(patch.dict(work.os.environ, environment))
            patcher.enter_context(
                patch.object(work, "campaign_ledger", side_effect=ledger)
            )
            patcher.enter_context(
                patch.object(live, "run_combined", side_effect=serving)
            )
            patcher.enter_context(
                patch.object(live, "run_components", side_effect=component)
            )
            for name, result in {
                "alternate_route_unavailable": False,
                "alternate_serving_unavailable": False,
                "has_component_receipts": True,
                "ungradable_comparisons": set(),
                "combined_accounting_available": True,
                "estimate_model": 1,
                "combined_completion_counts_available": True,
            }.items():
                patcher.enter_context(patch.object(work, name, return_value=result))
            counts, stop = work.execute_batch(output, launch, digest, policy)
            assert stop is None
            assert counts == {"receipt_collected": 36 if resume else 46}
        assert events.count(("serve", "brave")) == 23
        assert events.count(("serve", "bing-rss")) == (13 if resume else 23)
        assert events.count(("components", "bing-rss")) == (36 if resume else 46)
        assert events.count(("admitted", "admit")) == 1
    sys.stdout.write(
        "Offline runner admitted once per fixture and kept all separate preparations on Bing RSS. The resume did not dispatch the retained ten."
        + "\n"
    )


if __name__ == "__main__":
    check()
    check(resume=True)
