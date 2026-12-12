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
from m13_capped_search_policy import FREE_WEB_BACKEND_IMAGE, FREE_WEB_ENGINE
from test_search_policy import order

from scripts.prepare_m13_work_order import materialize


def check(
    *,
    resume=False,
    bounded_split=False,
    fail_early=False,
    followup_split=False,
    free_web=False,
    contract_mismatch=False,
):
    assert not (resume and bounded_split)
    assert not contract_mismatch or free_web
    assert not fail_early or bounded_split or followup_split or free_web
    alternate_count = (
        46 if free_web else 44 if followup_split else 34 if bounded_split else 23
    )
    prior = 481 if followup_split else 438 if bounded_split else 399
    engine = (
        FREE_WEB_ENGINE
        if free_web
        else "exa-mcp-lite"
        if followup_split
        else "bing-rss"
    )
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
        if free_web:
            manifest["qualification_route_overlay"] = {
                "schema_version": "m13-single-route-overlay/1",
                "serving_engine": FREE_WEB_ENGINE,
                "component_engine": FREE_WEB_ENGINE,
                "backend_image": FREE_WEB_BACKEND_IMAGE,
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
        if bounded_split or followup_split or free_web:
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
            "free-web46"
            if free_web
            else "followup-split46"
            if followup_split
            else "bounded-split46"
            if bounded_split
            else "separate-preparation46-resume"
            if resume
            else "separate-preparation46"
        )

        def ledger(action, **kwargs):
            assert not free_web, "The free runner touched the Brave campaign"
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
            if bounded_split or followup_split or free_web:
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
            if free_web:
                assert "brave_key" not in options
                assert options["alternate_budget_volume"] == "m13-yahoo-budget-123"
            else:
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
        def mock_alternate_campaign(actual_manifest, launch_sha, **profile):
            assert followup_split or free_web
            assert profile == ({"free_web": True} if free_web else {})
            assert launch_sha == digest and actual_manifest == manifest
            assert not events
            try:
                yield "m13-yahoo-budget-123" if free_web else "m13-exa-budget-123"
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
        if free_web:
            for key in ("M13_SEARCH_CONFIG", "M13_BRAVE_KEY"):
                environment.pop(key)
            policy.pop("brave_price_sha256")
            environment["M13_CANDIDATE_VERIFIER_SHA256"] = "b" * 64
            policy["verifier_contract_sha256"] = (
                "a" * 64 if contract_mismatch else "b" * 64
            )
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
            if contract_mismatch:
                try:
                    work.execute_batch(output, launch, digest, policy)
                except ValueError as error:
                    assert "verified strict response format" in str(error)
                    assert not events and not cleanup
                    return
                raise AssertionError("A mismatched verifier must stop before dispatch")
            counts, stop = work.execute_batch(output, launch, digest, policy)
            assert stop == ("pair_reliability_unreachable" if fail_early else None)
            assert counts == {
                "receipt_collected": 5 if fail_early else 36 if resume else 46
            }
        assert cleanup == (["closed"] if followup_split or free_web else [])
        serving_engines = [provider for action, provider in events if action == "serve"]
        if fail_early:
            assert serving_engines == [engine] * 5
        else:
            assert serving_engines == (
                [engine] * (alternate_count - (10 if resume else 0))
                + ["brave"] * (46 - alternate_count)
            )
        assert events.count(("components", engine)) == len(serving_engines)
        assert events.count(("admitted", "admit")) == (0 if free_web else 1)
    sys.stdout.write(
        f"Offline runner admitted once and kept the separate preparations on the selected route ({engine})."
        + "\n"
    )


def check_alternate_campaign_custody():
    rows = [
        {
            "case_id": f"m13-{i:012x}",
            "repetition": 1,
            "allocation_path": f"cases/m13-{i:012x}-01.json",
        }
        for i in range(46)
    ]
    manifest = {
        "trials": rows,
        "qualification_route_overlay": {
            "alternate_allocation_paths": [row["allocation_path"] for row in rows[:44]]
        },
    }
    launch = "f" * 64
    name = "m13-exa-budget-123"
    for failure in (None, "initializer", "existing", "dispatch"):
        events = []

        def docker(*args, stdin=None, events=events, failure=failure):
            events.append(args[:2])
            if args[:2] == ("volume", "ls"):
                return f"{name}\n".encode() if failure == "existing" else b""
            if args[0] == "run":
                assert args[args.index("--network") + 1] == "none"
                assert (
                    args[args.index("--mount") + 1]
                    == f"type=volume,source={name},target=/alternate-budget"
                )
                payload = json.loads(stdin)
                assert (
                    set(payload) == {"launch", "windows"}
                    and payload["launch"] == launch
                )
                windows = payload["windows"]
                assert len(windows) == 134 and sum(windows.values()) == 314
                assert sum(window.endswith(":components") for window in windows) == 46
                assert windows[f"{rows[-1]['case_id']}-01:components"] == 3
                assert f"{rows[-1]['case_id']}-01:control" not in windows
                if failure == "initializer":
                    raise RuntimeError("Synthetic initializer failure")
            return b""

        with (
            patch.dict(
                work.os.environ, {"GITHUB_RUN_ID": "123", "M13_METER_IMAGE": "fixture"}
            ),
            patch.object(work, "docker", side_effect=docker),
        ):
            try:
                with work.alternate_campaign(manifest, launch) as volume:
                    assert volume == name
                    if failure == "dispatch":
                        raise RuntimeError("Synthetic dispatch failure")
            except (RuntimeError, ValueError):
                assert failure is not None
            else:
                assert failure is None
        if failure == "existing":
            assert events == [("volume", "ls")]
        else:
            assert events[:2] == [("volume", "ls"), ("volume", "create")]
            assert events[2][0] == "run" and events[-1] == ("volume", "rm")


def check_exa_receipt_stops():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        search = root / "component-meter" / "search"
        search.mkdir(parents=True)
        intent = search / "test.intent.json"
        receipt = search / "test.json"
        intent.write_text('{"endpoint":"exa-mcp-lite"}')
        assert work.alternate_route_unavailable(root, engine="exa-mcp-lite")
        receipt.write_text(
            '{"delivered":false,"upstream_status":429,"results":0,"failure_kind":"provider_unavailable"}'
        )
        assert work.alternate_route_unavailable(root, engine="exa-mcp-lite")
        receipt.write_text(
            '{"delivered":true,"upstream_status":200,"results":1,"failure_kind":null}'
        )
        assert not work.alternate_route_unavailable(root, engine="exa-mcp-lite")
        try:
            work.alternate_route_unavailable(root)
        except work.IsolationFailure:
            pass
        else:
            raise AssertionError(
                "Alternate receipts were accepted under the wrong route"
            )


if __name__ == "__main__":
    check()
    check(resume=True)
    check(bounded_split=True)
    check(bounded_split=True, fail_early=True)
    check(followup_split=True)
    check(followup_split=True, fail_early=True)
    check_alternate_campaign_custody()
    check_exa_receipt_stops()
    sys.stdout.write(
        "Bounded split reserved 48 Brave attempts and the follow-up reserved eight; both stop before paid pairs on early failure.\n"
    )
