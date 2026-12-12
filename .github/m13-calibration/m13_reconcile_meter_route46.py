#!/usr/bin/env python3
"""Reconcile sealed disposable meter ledgers to exact paired HTTP receipts."""

import argparse
import json
import re
import sys
from pathlib import Path

from m13_bing_cost import summarize_bing
from m13_blind_review import optional, private_directory, read, sha, write
from m13_brave_meter import summarize as summarize_search
from m13_capped_search_policy import validate_search_plan
from m13_model_quote import estimate as estimate_model

from scripts.run_m13_provider_meter import summarize as summarize_model

TRIAL_ID = re.compile(r"m13-[0-9a-f]{12}-[0-9]{2}")


def neutral_cost(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("a reconciled charge must be a nonnegative integer or unknown")
    return value


def seal(ledger, expected):
    """Check each meter receipt and intent against the terminal window seal."""
    private_directory(ledger)
    files = {}
    for path in ledger.iterdir():
        if re.fullmatch(r"[0-9a-f]{32}(?:\.intent)?\.json", path.name) is None:
            raise ValueError("meter window contains an unrecognized artifact")
        _, checksum = read(path)
        files[path.name] = checksum
    if files != expected:
        raise ValueError("meter window differs from its accepted terminal seal")
    intents = {
        name.removesuffix(".intent.json")
        for name in files
        if name.endswith(".intent.json")
    }
    results = {
        name.removesuffix(".json")
        for name in files
        if not name.endswith(".intent.json")
    }
    if not results.issubset(intents):
        raise ValueError("meter receipt has no dispatch intent")
    return sha(json.dumps(files, sort_keys=True, separators=(",", ":")).encode())


def summarize_exa(ledger, unit_microusd):
    intents = list(ledger.glob("*.intent.json"))
    if len(intents) > 2:
        raise ValueError("Exa serving window exceeds its two-attempt ceiling")
    unresolved = 0
    for intent in intents:
        if json.loads(intent.read_bytes()) != {"endpoint": "exa-mcp-lite"}:
            raise ValueError("Exa serving ledger differs from its frozen route")
        receipt = intent.with_name(intent.name.removesuffix(".intent.json") + ".json")
        if not receipt.is_file():
            unresolved += 1
            continue
        data = json.loads(receipt.read_bytes())
        if not isinstance(data, dict) or set(data) != {
            "upstream_status",
            "delivered",
            "results",
            "failure_kind",
        }:
            raise ValueError("Malformed Exa receipt")
        status = data["upstream_status"]
        delivered = data["delivered"]
        results = data["results"]
        failure = data["failure_kind"]
        if (
            (
                status is not None
                and (type(status) is not int or not 100 <= status <= 599)
            )
            or type(delivered) is not bool
            or type(results) is not int
            or not 0 <= results <= 8
            or (delivered and (status != 200 or failure is not None))
            or (
                not delivered
                and (
                    results != 0
                    or failure
                    not in (
                        "response_limit",
                        "deadline",
                        "transport",
                        "invalid_response",
                        "provider_unavailable",
                    )
                )
            )
        ):
            raise ValueError("Malformed Exa receipt")
        if status is None:
            unresolved += 1
    return {
        "attempted": len(intents),
        "unresolved": unresolved,
        "search_cost_microusd": (
            len(intents) * unit_microusd
            if not unresolved and unit_microusd is not None
            else None
        ),
    }


def reconcile(launch_root, launch, launch_sha, meter_root, config):
    sealed_launch, sealed_sha = read(launch_root / "launch.json")
    if launch != sealed_launch or launch_sha != sealed_sha:
        raise ValueError("Billing manifest differs from the sealed launch")
    overlay = launch["qualification_route_overlay"]
    alternate_engine = overlay["alternate_serving_engine"]
    if alternate_engine == "exa-mcp-lite":
        validate_search_plan(
            launch_root,
            launch_sha,
            {"control": 2, "treatment": 2, "components": 3},
            481,
            split_discovery=True,
            paired_route=True,
            frozen_components=True,
            separate_components=True,
            followup_split=True,
        )
    else:
        validate_search_plan(
            launch_root,
            launch_sha,
            {"control": 2, "treatment": 2, "components": 2},
            345,
            require_reuse=True,
            split_discovery=True,
            paired_route=True,
        )
    alternate_paths = set(overlay["alternate_allocation_paths"])
    rate = neutral_cost(config["search_unit_microusd"])
    alternate_rate = neutral_cost(config.get("alternate_search_unit_microusd"))
    if alternate_rate is not None and not config.get("alternate_search_price_basis"):
        raise ValueError(
            "Alternate search price requires an explicit frozen cost basis"
        )
    if rate is not None and not config.get("search_price_basis"):
        raise ValueError("search unit price requires reconciled account evidence")
    assigned = {
        f"{row['case_id']}-{row['repetition']:02d}": row for row in launch["trials"]
    }
    seen = set()
    receipts = launch_root / "receipts"
    private_directory(receipts)
    rows = []
    for window in config["windows"]:
        trial, arm = window["trial_id"], window["arm"]
        if (
            TRIAL_ID.fullmatch(trial) is None
            or trial not in assigned
            or arm not in ("control", "treatment")
            or (trial, arm) in seen
        ):
            raise ValueError("billing window has an unallocated or duplicate trial arm")
        seen.add((trial, arm))
        pair = receipts / f"deep-{trial}"
        private_directory(pair)
        assignment, _ = read(pair / "assignment.json")
        binding = {
            "trial_id": trial,
            "launch_sha256": launch_sha,
            "allocation_sha256": assigned[trial]["allocation_sha256"],
            "baseline_revision": launch["baseline_revision"],
            "candidate_revision": launch["candidate_revision"],
        }
        if any(assignment.get(key) != value for key, value in binding.items()):
            raise ValueError("billing window belongs to a different HTTP assignment")
        verified, _ = optional(pair / "verified.json")
        if verified != {"endpoint_revisions_verified": True}:
            raise ValueError("billing window requires the checked HTTP pair revisions")
        terminal, terminal_sha = read(pair / f"{arm}.json")
        if window["receipt_sha256"] != terminal_sha:
            raise ValueError("billing window does not match the terminal job receipt")
        if terminal["status"] not in ("completed", "failed", "cancelled"):
            # Pending or ambiguous dispatch may incur later charges. It cannot
            # establish a final serving cost even with a closed local window.
            continue
        window_dir = meter_root / trial / arm
        private_directory(window_dir.parent)
        private_directory(window_dir)
        model_path, search_path = window_dir / "model", window_dir / "search"
        model_sha = seal(model_path, window["model_seal"])
        search_sha = seal(search_path, window["search_seal"])
        model = summarize_model(model_path)
        estimate = estimate_model(model_path, config.get("model_gateway_quotes"))
        # A consistent frozen quote supports paired comparison; keep actual
        # provider charges separate when they are also available.
        model_cost = estimate
        model_cost_basis = "gateway_quote_estimate" if estimate is not None else None
        if (
            model_cost is None
            and not config.get("model_gateway_quotes")
            and model["provider_cost_microusd"] is not None
        ):
            model_cost = model["provider_cost_microusd"]
            model_cost_basis = "provider_reported"
        alternate = assigned[trial]["allocation_path"] in alternate_paths
        if not alternate:
            intents = list(search_path.glob("*.intent.json"))
            if len(intents) > 2 or any(
                json.loads(intent.read_bytes()) != {"endpoint": "brave-web"}
                for intent in intents
            ):
                raise ValueError("Brave serving ledger differs from its frozen route")
        if not alternate:
            search = summarize_search(search_path, rate)
        elif alternate_engine == "exa-mcp-lite":
            search = summarize_exa(search_path, alternate_rate)
        else:
            search = summarize_bing(search_path, alternate_rate)
        # Recheck after aggregation so a late write cannot silently change totals.
        seal(model_path, window["model_seal"])
        seal(search_path, window["search_seal"])
        acquisition = neutral_cost(window.get("acquisition_cost_microusd"))
        if acquisition is not None and not window.get("acquisition_price_basis"):
            raise ValueError(
                "acquisition cost requires proof even when the charge is zero"
            )
        rows.append(
            {
                "trial_id": trial,
                "arm": arm,
                "receipt_sha256": terminal_sha,
                "cost_microusd_by_service": {
                    "model": model_cost,
                    "search": search["search_cost_microusd"],
                    "acquisition": acquisition,
                },
                "model_cost_basis": model_cost_basis,
                "model_gateway_estimate_microusd": estimate,
                "model_provider_cost_microusd": model["provider_cost_microusd"],
                "model_ledger_sha256": model_sha,
                "search_ledger_sha256": search_sha,
                "model_attempts": model["attempted_calls"],
                "model_reconciled": model["reconciled_calls"],
                "search_engine": alternate_engine if alternate else "brave",
                "search_attempts": search["attempted"],
                "search_unresolved": search["unresolved"],
            }
        )
    return {
        "schema_version": "m13-meter-reconciliation/1",
        "launch_sha256": launch_sha,
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for item in ("launch-dir", "meter-root", "window-manifest", "output"):
        parser.add_argument(f"--{item}", type=Path, required=True)
    for item in ("launch-sha256", "window-sha256"):
        parser.add_argument(f"--{item}", required=True)
    args = parser.parse_args()
    for folder in (args.launch_dir, args.meter_root, args.output.parent):
        private_directory(folder)
    launch, launch_sha = read(args.launch_dir / "launch.json")
    config, config_sha = read(args.window_manifest)
    if (
        launch_sha != args.launch_sha256
        or config_sha != args.window_sha256
        or config["launch_sha256"] != launch_sha
        or config["schema_version"] != "m13-meter-windows/1"
        or launch["schema_version"] != "m13-materialized-shadow-launch/1"
    ):
        raise ValueError(
            "meter reconciliation must be bound to the approved immutable inputs"
        )
    result = reconcile(args.launch_dir, launch, launch_sha, args.meter_root, config)
    result["window_manifest_sha256"] = config_sha
    checksum = write(args.output, result)
    sys.stdout.write(
        json.dumps({"metered_slots": len(result["rows"]), "receipt_sha256": checksum})
        + "\n"
    )


if __name__ == "__main__":
    main()
