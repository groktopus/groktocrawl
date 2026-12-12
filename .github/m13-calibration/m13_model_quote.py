"""Estimate model costs from explicitly frozen gateway quotes and sealed receipts."""

import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def validate_quotes(quotes, required):
    if not isinstance(quotes, dict) or set(quotes) != set(required) or len(quotes) != 2:
        raise ValueError("Gateway quote does not bind both model routes")
    for alias, quote in quotes.items():
        if (
            not isinstance(alias, str)
            or not alias
            or not isinstance(quote, dict)
            or not {
                "resolved_model",
                "input_usd_per_token",
                "output_usd_per_token",
                "basis",
            }
            <= set(quote)
            or set(quote)
            - {
                "resolved_model",
                "input_usd_per_token",
                "output_usd_per_token",
                "basis",
                "accepted_reported_models",
            }
            or not all(
                isinstance(quote[k], str) and quote[k]
                for k in (
                    "resolved_model",
                    "input_usd_per_token",
                    "output_usd_per_token",
                    "basis",
                )
            )
            or not isinstance(quote.get("accepted_reported_models", []), list)
            or any(
                not isinstance(x, str) or not x
                for x in quote.get("accepted_reported_models", [])
            )
        ):
            raise ValueError("Malformed gateway quote")
        try:
            rates = [
                Decimal(quote[k])
                for k in ("input_usd_per_token", "output_usd_per_token")
            ]
        except InvalidOperation as exc:
            raise ValueError("Malformed gateway rate") from exc
        if any(not x.is_finite() or x < 0 for x in rates):
            raise ValueError("Malformed gateway rate")


def estimate(ledger, quotes, *, route_estimate=False):
    """Apply the quoted route tariff to observed tokens when explicitly selected.

    Route estimates do not establish the realized charge for fallback models.
    """
    if not isinstance(quotes, dict) or not quotes:
        return None
    amounts = []
    for intent in ledger.glob("*.intent.json"):
        target = intent.with_name(intent.name.removesuffix(".intent.json") + ".json")
        if not target.is_file():
            return None
        request = json.loads(intent.read_bytes())
        receipt = json.loads(target.read_bytes())
        alias = request.get("model")
        quote = quotes.get(alias)
        if not isinstance(quote, dict) or not {
            "resolved_model",
            "input_usd_per_token",
            "output_usd_per_token",
            "basis",
        } <= set(quote):
            return None
        if (
            not quote["basis"]
            or receipt.get("requested_model") != alias
            or not isinstance(receipt.get("reported_model"), str)
            or not receipt["reported_model"]
            or (
                not route_estimate
                and receipt["reported_model"]
                not in {
                    quote["resolved_model"],
                    *quote.get("accepted_reported_models", []),
                }
            )
            or receipt.get("delivered") is not True
            or receipt.get("upstream_status") != 200
        ):
            return None
        inputs, outputs = receipt.get("input_tokens"), receipt.get("output_tokens")
        if (
            type(inputs) is not int
            or type(outputs) is not int
            or inputs < 0
            or outputs < 0
        ):
            return None
        try:
            ir, out = (
                Decimal(quote["input_usd_per_token"]),
                Decimal(quote["output_usd_per_token"]),
            )
            if not ir.is_finite() or not out.is_finite() or ir < 0 or out < 0:
                return None
            amounts.append((inputs * ir + outputs * out) * 1_000_000)
        except (InvalidOperation, TypeError, ValueError):
            return None
    return int(sum(amounts, Decimal(0)).to_integral_value(rounding=ROUND_HALF_UP))
