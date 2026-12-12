"""Check provider selection and shared-budget isolation without starting brokers."""

import contextlib
from pathlib import Path
from unittest.mock import patch

import m13_execute_live_trial as trial


def test_alternate_route_wiring():
    identity = "m13-000000000000-01"
    digest = "b" * 64
    options = {
        "prefix": "synthetic",
        "scratch": Path("/private-scratch"),
        "meter": "fixture:image",
        "candidate": "candidate:image",
        "search_config": Path("/fixture/search-config"),
        "provider_url": "https://fixture.invalid",
        "provider_key": "dummy-model",
        "brave_key": "dummy-brave",
        "incumbent": "fixture-model",
        "verifier": "fixture-verifier",
        "total_searches": 2,
        "model_max": {"control": 2, "treatment": 2, "components": 2},
        "search_max": {"control": 2, "treatment": 2, "components": 3},
        "split_discovery": True,
        "serving_engine": "exa-mcp-lite",
        "discovery_engine": "exa-mcp-lite",
        "launch_sha": digest,
        "trial_id": identity,
        "alternate_budget_volume": "m13-exa-budget-123",
    }
    for leaf in ("control", "treatment", "components"):
        with (
            contextlib.ExitStack() as stack,
            patch.object(trial, "Window") as window,
            patch.object(trial, "verify_alternate_relay") as isolation,
            patch.object(trial, "wait_services") as wait,
            patch.object(trial, "seal_meter_windows"),
        ):
            arm = window.return_value.__enter__.return_value
            arm.seed_volume.side_effect = [
                ("models", "model-keeper"),
                ("searches", "search-keeper"),
            ]
            arm.name.side_effect = lambda name: "isolated-" + name
            arm.acquisition.return_value = {}
            _, settings = trial.open_arm(stack, options, leaf, "unused")
            arm.acquisition.assert_called_once_with(options["search_config"], exa=True)
            assert settings["AGENT_MAX_SEARCHES_PER_REQUEST"] == "2"
            assert arm.broker.call_count == 2
            args, kwargs = arm.broker.call_args
            assert args == (
                "exa",
                "fixture:image",
                "scripts.m13_exa_discovery",
                {},
                (
                    "--ledger",
                    "/proof",
                    "--launch",
                    digest,
                    "--window",
                    f"{identity}:{leaf}",
                ),
                "searches",
            )
            assert kwargs == {"alternate_budget": "m13-exa-budget-123"}
            isolation.assert_called_once_with(
                arm, "exa", {"/proof", "/alternate-budget"}
            )
            assert wait.call_args.args[2]["isolated-exa"] == 8080
    with (
        contextlib.ExitStack() as stack,
        patch.object(trial, "Window") as window,
        patch.object(trial, "wait_services"),
        patch.object(trial, "seal_meter_windows"),
    ):
        arm = window.return_value.__enter__.return_value
        arm.seed_volume.side_effect = [
            ("models", "model-keeper"),
            ("searches", "search-keeper"),
        ]
        arm.acquisition.return_value = {}
        trial.open_arm(
            stack, {**options, "serving_engine": "brave"}, "control", "unused"
        )
        assert arm.broker.call_args.args[0:3] == (
            "brave-meter",
            "fixture:image",
            trial.SEARCH_METER,
        )
        assert arm.broker.call_args.kwargs == {}
        arm.acquisition.assert_called_once_with(options["search_config"], bing=False)
