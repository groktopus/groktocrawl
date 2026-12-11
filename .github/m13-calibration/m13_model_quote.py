"""Estimate model costs from explicitly frozen gateway quotes and sealed receipts."""
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def estimate(ledger, quotes):
    if not isinstance(quotes, dict) or not quotes:
        return None
    amounts = []
    for intent in ledger.glob('*.intent.json'):
        target = intent.with_name(intent.name.removesuffix('.intent.json') + '.json')
        if not target.is_file():
            return None
        request = json.loads(intent.read_bytes())
        receipt = json.loads(target.read_bytes())
        alias = request.get('model')
        quote = quotes.get(alias)
        if not isinstance(quote, dict) or set(quote) != {'resolved_model','input_usd_per_token','output_usd_per_token','basis'}:
            return None
        if (not quote['basis'] or receipt.get('requested_model') != alias
            or receipt.get('reported_model') != quote['resolved_model']
            or receipt.get('delivered') is not True or receipt.get('upstream_status') != 200):
            return None
        inputs, outputs = receipt.get('input_tokens'), receipt.get('output_tokens')
        if type(inputs) is not int or type(outputs) is not int or inputs < 0 or outputs < 0:
            return None
        try:
            ir, out = Decimal(quote['input_usd_per_token']), Decimal(quote['output_usd_per_token'])
            if not ir.is_finite() or not out.is_finite() or ir < 0 or out < 0:
                return None
            amounts.append((inputs * ir + outputs * out) * 1_000_000)
        except (InvalidOperation, TypeError, ValueError):
            return None
    return int(sum(amounts, Decimal(0)).to_integral_value(rounding=ROUND_HALF_UP))
