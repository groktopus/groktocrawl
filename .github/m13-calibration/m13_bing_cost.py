"""Summarize bounded Bing receipts without treating them as Brave charges."""

import json


def summarize_bing(ledger, unit_microusd):
    intents = list(ledger.glob("*.intent.json"))
    if len(intents) > 2:
        raise ValueError("Alternate search window exceeds its two-attempt ceiling")
    delivered = failed = unresolved = 0
    for intent in intents:
        if json.loads(intent.read_bytes()) != {"endpoint": "bing-rss"}:
            raise ValueError("Alternate route ledger contains an unexpected engine")
        receipt = intent.with_name(intent.name.removesuffix(".intent.json") + ".json")
        if not receipt.is_file():
            unresolved += 1
            continue
        data = json.loads(receipt.read_bytes())
        if (
            not isinstance(data, dict)
            or set(data) != {"upstream_status", "delivered", "results"}
            or type(data.get("results")) is not int
            or not 0 <= data["results"] <= 8
            or (data.get("delivered") is True and data.get("upstream_status") != 200)
            or (data.get("delivered") is False and data["results"] != 0)
        ):
            raise ValueError("Malformed alternate route receipt")
        if (
            type(data.get("upstream_status")) is not int
            or type(data.get("delivered")) is not bool
        ):
            unresolved += 1
        elif data["delivered"]:
            delivered += 1
        else:
            failed += 1
    return {
        "attempted": len(intents),
        "delivered": delivered,
        "failed": failed,
        "unresolved": unresolved,
        "search_cost_microusd": len(intents) * unit_microusd
        if not unresolved and unit_microusd is not None
        else None,
    }
