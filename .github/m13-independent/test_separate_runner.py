"""Rehearse runner admission and the per-pair route without Docker or provider access."""

import hashlib
import json
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import m13_execute_live_trial as live
import m13_execute_work_order as work
from test_search_policy import order

from scripts.prepare_m13_work_order import materialize


def check(*, resume=False, bounded_split=False, fail_early=False, followup_split=False):
    assert not (resume and bounded_split)
    assert not fail_early or bounded_split or followup_split
    alternate_count = 44 if followup_split else 34 if bounded_split else 23
    prior = 481 if followup_split else 438 if bounded_split else 399
    engine = "exa-mcp-lite" if followup_split else "bing-rss"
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
            "alternate_serving_engine": engine,
            "alternate_allocation_paths": [
                trial["allocation_path"]
                for trial in manifest["trials"][:alternate_count]
            ],
        }
        body = json.dumps(manifest, sort_keys=True).encode()
        (launch / "launch.json").write_bytes(body)
        digest = hashlib.sha256(body).hexdigest()
        policy = {
            "search_max": {"control": 2, "treatment": 2, "components": 3},
            "frozen_components": True,
            "discovery_engine": engine,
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
        if bounded_split or followup_split:
            policy.update(
                bounded_split_previous_sha256="f" * 64,
                planner_response_format="json_schema",
                verifier_response_format="json_schema_passage_roles",
                verifier_contract_sha256="9b0a09f0eff1e835bc0b4f77c2126e1657f0b1fc33a7ede9d33cdf790561d180",
            )
        if followup_split:
            policy["followup_split_previous_sha256"] = "f" * 64
        if resume:
            policy["retained_prefix"] = {
                "launch_sha256": digest,
                "archive_sha256": "9" * 64,
                "completed": 10,
                "ungradable": {"combined_job": 2},
            }
        events = []
        phase = (
            "followup-split46"
            if followup_split
            else "bounded-split46"
            if bounded_split
            else "separate-preparation46-resume"
            if resume
            else "separate-preparation46"
        )

        def ledger(action, **kwargs):
            if action == "status":
                return {
                    "phase_allocations": {},
                    "retained_reservations": prior,
                    "attempted_requests": prior,
                }
            assert action == "admit"
            assert kwargs["phase"] == phase
            assert kwargs["projected"] == (
                8 if followup_split else 48 if bounded_split else 92
            )
            assert kwargs["decision_retry"] == (
                {"archive_sha256": "9" * 64} if resume else {"previous": "f" * 64}
            )
            assert kwargs["launch_sha"] == digest
            events.append(("admitted", action))

        def serving(options, allocation, _root):
            assert options["split_discovery"] is True
            assert options["separate_components"] is True
            assert options["decision_retry_manifest"] == digest
            assert options["bounded_split"] is bounded_split
            if followup_split:
                assert options["alternate_budget_volume"] == "m13-exa-budget-123"
            if bounded_split or followup_split:
                settings = live.shadow_settings(
                    options,
                    SimpleNamespace(model_key="fixture"),
                    {
                        "LLM_BASE_URL": "https://fixture.test",
                        "SEARXNG_URL": "http://search",
                        "SCRAPER_URL": "http://scraper",
                    },
                )
                assert (
                    settings["GROKTOCRAWL_SHADOW_PLANNER_RESPONSE_FORMAT"]
                    == "json_schema"
                )
                assert (
                    settings["GROKTOCRAWL_SHADOW_VERIFIER_RESPONSE_FORMAT"]
                    == "json_schema_passage_roles"
                )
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
            assert options["discovery_engine"] == engine
            events.append(("components", options["discovery_engine"]))

        cleanup = []

        @contextmanager
        def mock_alternate_campaign(actual_manifest, launch_sha):
            assert followup_split
            assert launch_sha == digest and actual_manifest == manifest
            assert not events
            try:
                yield "m13-exa-budget-123"
            finally:
                cleanup.append("closed")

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
                patch.object(work, "alternate_campaign", mock_alternate_campaign)
            )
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
                "ungradable_comparisons": {"combined_job"} if fail_early else set(),
                "combined_accounting_available": True,
                "estimate_model": 1,
                "combined_completion_counts_available": True,
            }.items():
                patcher.enter_context(patch.object(work, name, return_value=result))
            counts, stop = work.execute_batch(output, launch, digest, policy)
            assert stop == ("pair_reliability_unreachable" if fail_early else None)
            assert counts == {
                "receipt_collected": 5 if fail_early else 36 if resume else 46
            }
        assert cleanup == (["closed"] if followup_split else [])
        serving_engines = [provider for action, provider in events if action == "serve"]
        if fail_early:
            assert serving_engines == [engine] * 5
        else:
            assert serving_engines == (
                [engine] * (alternate_count - (10 if resume else 0))
                + ["brave"] * (46 - alternate_count)
            )
        assert events.count(("components", engine)) == len(serving_engines)
        assert events.count(("admitted", "admit")) == 1
    sys.stdout.write(
        "Offline runner admitted once per fixture and kept all separate preparations on Bing RSS. The resume did not dispatch the retained ten."
        + "\n"
    )


if __name__ == "__main__":
    check()
    check(resume=True)
    check(bounded_split=True)
    check(bounded_split=True, fail_early=True)
    check(followup_split=True)
    check(followup_split=True, fail_early=True)
    sys.stdout.write(
        "Bounded split reserved 48 Brave attempts and the follow-up reserved eight; both stop before paid pairs on early failure.\n"
    )
