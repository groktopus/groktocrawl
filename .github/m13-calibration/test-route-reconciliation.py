import hashlib
import json
import os
import tempfile
from pathlib import Path

from m13_reconcile_meter_route46 import reconcile
from scripts.prepare_m13_work_order import materialize


def sha(b):
    return hashlib.sha256(b).hexdigest()


os.umask(0o077)
cases = [
    {
        "case_id": f"m13-{i:012x}",
        "question": f"synthetic {i}?",
        "repetitions": 2 if i < 10 else 1,
    }
    for i in range(36)
]
order = {
    "schema_version": "m13-shadow-work-order/1",
    "purpose": "decision",
    "scope_id": "fixture",
    "policy_version": "fixture",
    "source_cutoff": "2026-01-01T00:00:00Z",
    "baseline_revision": "a" * 40,
    "candidate_revision": "b" * 40,
    "isolation_receipt_digest": "a" * 64,
    "reference_freeze_digest": "b" * 64,
    "total_searches": 2,
    "total_credits": 10,
    "deadline_ms": 120000,
    "reuse_combined_first_pass": True,
    "reuse_combined_claim_plan": True,
    "followup": {
        "search_queries": 1,
        "fetch_attempts": 3,
        "scrape_credits": 3,
        "model_attempts": 3,
        "elapsed_ms": 45000,
    },
    "cases": cases,
}
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    launch = root / "launch"
    plan = materialize(json.dumps(order).encode(), launch)
    plan["qualification_route_overlay"] = {
        "schema_version": "m13-paired-route-overlay/1",
        "default_serving_engine": "brave",
        "alternate_serving_engine": "bing-rss",
        "alternate_allocation_paths": [
            x["allocation_path"] for x in plan["trials"][:7]
        ],
    }
    raw = json.dumps(plan, sort_keys=True).encode()
    (launch / "launch.json").write_bytes(raw)
    digest = sha(raw)
    receipts = launch / "receipts"
    meter = root / "meters"
    meter.mkdir(mode=0o700)
    windows = []
    for index in (0, 7):
        row = plan["trials"][index]
        trial = f"{row['case_id']}-{row['repetition']:02}"
        pair = receipts / f"deep-{trial}"
        pair.mkdir(mode=0o700)
        assignment = {
            "trial_id": trial,
            "launch_sha256": digest,
            "allocation_sha256": row["allocation_sha256"],
            "baseline_revision": "a" * 40,
            "candidate_revision": "b" * 40,
        }
        (pair / "assignment.json").write_text(json.dumps(assignment))
        (pair / "verified.json").write_text(
            json.dumps({"endpoint_revisions_verified": True})
        )
        terminal = json.dumps({"status": "completed"}).encode()
        (pair / "control.json").write_bytes(terminal)
        wd = meter / trial / "control"
        (wd / "model").mkdir(parents=True, mode=0o700)
        (wd / "search").mkdir(mode=0o700)
        ident = "a" * 32
        for name, value in [
            ("model/" + ident + ".intent.json", {"model": "fixture"}),
            (
                "model/" + ident + ".json",
                {
                    "provider_call_id": f"call-{index}",
                    "provider_reported_cost_usd": "0.01",
                },
            ),
            (
                "search/" + ident + ".intent.json",
                {"endpoint": "bing-rss"} if index == 0 else {"endpoint": "brave-web"},
            ),
            (
                "search/" + ident + ".json",
                {"upstream_status": 200, "delivered": True, "results": 2}
                if index == 0
                else {"upstream_status": 200, "delivered": True},
            ),
        ]:
            (wd / name).write_text(json.dumps(value))
        seals = {
            kind: {p.name: sha(p.read_bytes()) for p in (wd / kind).iterdir()}
            for kind in ("model", "search")
        }
        windows.append(
            {
                "trial_id": trial,
                "arm": "control",
                "receipt_sha256": sha(terminal),
                "model_seal": seals["model"],
                "search_seal": seals["search"],
                "acquisition_cost_microusd": 0,
                "acquisition_price_basis": "fixture",
            }
        )
    config = {
        "search_unit_microusd": 5000,
        "search_price_basis": "fixture",
        "alternate_search_unit_microusd": 0,
        "alternate_search_price_basis": "fixture",
        "windows": windows,
    }
    result = reconcile(launch, plan, digest, meter, config)
    assert [x["search_engine"] for x in result["rows"]] == ["bing-rss", "brave"]
    assert [x["cost_microusd_by_service"]["search"] for x in result["rows"]] == [
        0,
        5000,
    ]
    assert all(x["cost_microusd_by_service"]["model"] == 10000 for x in result["rows"])
    # Unknown provider charge can use an explicitly labeled frozen gateway quote.
    model_file = meter / windows[0]["trial_id"] / "control" / "model" / ("a" * 32 + ".json")
    model_file.write_text(json.dumps({"provider_call_id": None, "provider_reported_cost_usd": None,
        "requested_model": "fixture", "reported_model": "fixture-resolved", "delivered": True,
        "upstream_status": 200, "input_tokens": 1000, "output_tokens": 500}))
    model_dir = model_file.parent
    windows[0]["model_seal"] = {p.name: sha(p.read_bytes()) for p in model_dir.iterdir()}
    config["model_gateway_quotes"] = {"fixture": {"resolved_model": "fixture-resolved",
        "input_usd_per_token": "0.0000001", "output_usd_per_token": "0.0000005", "basis": "fixture quote"}}
    estimated = reconcile(launch, plan, digest, meter, config)["rows"][0]
    assert estimated["cost_microusd_by_service"]["model"] == 350
    assert estimated["model_cost_basis"] == "gateway_quote_estimate"
    assert estimated["model_provider_cost_microusd"] is None
    recorded = json.loads(model_file.read_text())
    recorded.update(provider_call_id="charge-id", provider_reported_cost_usd="0.01")
    model_file.write_text(json.dumps(recorded))
    windows[0]["model_seal"] = {p.name: sha(p.read_bytes()) for p in model_dir.iterdir()}
    both = reconcile(launch, plan, digest, meter, config)["rows"][0]
    assert both["cost_microusd_by_service"]["model"] == 350
    assert both["model_provider_cost_microusd"] == 10000
    recorded.update(provider_call_id=None, provider_reported_cost_usd=None)
    model_file.write_text(json.dumps(recorded))
    windows[0]["model_seal"] = {p.name: sha(p.read_bytes()) for p in model_dir.iterdir()}
    config["model_gateway_quotes"]["fixture"]["resolved_model"] = "wrong-model"
    assert reconcile(launch, plan, digest, meter, config)["rows"][0]["cost_microusd_by_service"]["model"] is None
    config.pop("model_gateway_quotes")
    config.pop("alternate_search_unit_microusd")
    assert (
        reconcile(launch, plan, digest, meter, config)["rows"][0][
            "cost_microusd_by_service"
        ]["search"]
        is None
    )
    brave_dir = meter / windows[1]["trial_id"] / "control" / "search"
    brave_intent = brave_dir / ("a" * 32 + ".intent.json")
    brave_intent.write_text(json.dumps({"endpoint": "bing-rss"}))
    windows[1]["search_seal"] = {
        p.name: sha(p.read_bytes()) for p in brave_dir.iterdir()
    }
    try:
        reconcile(launch, plan, digest, meter, config)
    except ValueError:
        pass
    else:
        raise AssertionError("re-sealed wrong engine accepted")
    brave_intent.write_text(json.dumps({"endpoint": "brave-web"}))
    windows[1]["search_seal"] = {
        p.name: sha(p.read_bytes()) for p in brave_dir.iterdir()
    }
    p = meter / windows[0]["trial_id"] / "control" / "search" / ("a" * 32 + ".json")
    p.write_text(json.dumps({"upstream_status": 200, "delivered": True, "results": 3}))
    try:
        reconcile(launch, plan, digest, meter, config)
    except ValueError:
        pass
    else:
        raise AssertionError("altered receipt accepted")
print(  # noqa: T201
    "Offline end-to-end reconciliation distinguishes Bing and Brave, preserves unknown cost, and rejects changed receipts. No provider calls."
)
