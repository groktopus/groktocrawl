import json, tempfile
from pathlib import Path
from m13_bing_cost import summarize_bing

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    one = "a" * 32
    two = "b" * 32
    three = "c" * 32
    (root / (one + ".intent.json")).write_text(json.dumps({"endpoint": "bing-rss"}))
    (root / (one + ".json")).write_text(
        json.dumps({"upstream_status": 200, "delivered": True, "results": 3})
    )
    (root / (two + ".intent.json")).write_text(json.dumps({"endpoint": "bing-rss"}))
    (root / (two + ".json")).write_text(
        json.dumps({"upstream_status": 429, "delivered": False, "results": 0})
    )
    result = summarize_bing(root, 0)
    assert result == {
        "attempted": 2,
        "delivered": 1,
        "failed": 1,
        "unresolved": 0,
        "search_cost_microusd": 0,
    }
    assert summarize_bing(root, None)["search_cost_microusd"] is None
    (root / (two + ".json")).unlink()
    assert summarize_bing(root, 0)["search_cost_microusd"] is None
    (root / (two + ".json")).write_text(
        json.dumps({"upstream_status": 429, "delivered": False, "results": 0})
    )
    (root / (two + ".json")).write_text(
        json.dumps({"upstream_status": 429, "delivered": True, "results": 3})
    )
    try:
        summarize_bing(root, 0)
    except ValueError:
        pass
    else:
        raise AssertionError("Contradictory response accepted")
    (root / (two + ".intent.json")).write_text(json.dumps({"endpoint": "brave"}))
    try:
        summarize_bing(root, 0)
    except ValueError:
        pass
    else:
        raise AssertionError("Brave intent misclassified as Bing")
print(
    "Offline route-cost fixture preserves unknown and incomplete charges and rejects mismatched engines; no provider calls."
)
