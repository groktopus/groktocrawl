"""Cross-check worker stage completions against a sealed terminal model window."""

import json
from collections import Counter

PLANNER_STAGES = {"plan", "claim_challenge_planner"}
VERIFIER_STAGE = "claim_challenge_verifier"


def reconciled_counts(trace, research_id, ledger):
    """A report failure can still have a complete, delivery-verified call trace."""
    if trace.get("research_id") != research_id or trace.get("outcome") not in (
        "complete",
        "failed",
        "unverified_no_claim",
    ):
        return None
    calls = trace.get("calls")
    if not isinstance(calls, list) or not calls:
        return None
    identities = set()
    relay = Counter()
    worker = Counter()
    intents = {
        path.name.removesuffix(".intent.json"): path
        for path in ledger.glob("*.intent.json")
    }
    receipts = {
        path.name.removesuffix(".json"): path
        for path in ledger.glob("*.json")
        if not path.name.endswith(".intent.json")
    }
    if not intents or intents.keys() != receipts.keys():
        return None
    for identity, path in intents.items():
        try:
            intent = json.loads(path.read_bytes())
            receipt = json.loads(receipts[identity].read_bytes())
            status = receipt["upstream_status"]
            call_id = receipt["provider_call_id"]
            if (
                receipt["delivered"] is not True
                or type(status) is not int
                or not 200 <= status < 300
                or not isinstance(call_id, str)
                or not call_id
                or call_id in identities
                or receipt["requested_model"] != intent["model"]
            ):
                return None
            identities.add(call_id)
            model_use = (
                receipt["requested_model"],
                receipt["reported_model"],
                receipt["input_tokens"],
                receipt["output_tokens"],
            )
            if any(
                not isinstance(value, str) or not value for value in model_use[:2]
            ) or any(type(value) is not int or value < 0 for value in model_use[2:]):
                return None
            relay[model_use] += 1
        except (OSError, ValueError, TypeError, KeyError):
            return None
    for call in calls:
        try:
            if not isinstance(call["stage"], str):
                return None
            if call["outcome"] != "success":
                if (
                    trace["outcome"] != "failed"
                    or call["outcome"] not in {"provider_error", "cancelled"}
                    or any(
                        call.get(field) is not None
                        for field in ("resolved_model", "input_tokens", "output_tokens")
                    )
                ):
                    return None
                # These events have no delivered completion. The exact comparison below
                # still rejects any provider completion that the worker did not attribute.
                continue
            worker[
                call["requested_model"],
                call["resolved_model"],
                call["input_tokens"],
                call["output_tokens"],
            ] += 1
        except (TypeError, KeyError):
            return None
    if worker != relay:
        return None
    return {
        "planner_completions": sum(
            call["stage"] in PLANNER_STAGES and call["outcome"] == "success"
            for call in calls
        ),
        "verifier_completions": sum(
            call["stage"] == VERIFIER_STAGE and call["outcome"] == "success"
            for call in calls
        ),
    }
