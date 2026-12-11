"""Estimate model costs from explicitly frozen gateway quotes and sealed receipts."""
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def validate_quotes(quotes, required):
    if not isinstance(quotes, dict) or set(quotes) != set(required) or len(quotes) != 2:
        raise ValueError('Gateway quote does not bind both model routes')
    for alias, quote in quotes.items():
        if (not isinstance(alias, str) or not alias or not isinstance(quote, dict)
            or set(quote) != {'resolved_model', 'input_usd_per_token', 'output_usd_per_token', 'basis'}
            or not all(isinstance(quote[k], str) and quote[k] for k in quote)):
            raise ValueError('Malformed gateway quote')
        try:
            rates = [Decimal(quote[k]) for k in ('input_usd_per_token', 'output_usd_per_token')]
        except InvalidOperation as exc:
            raise ValueError('Malformed gateway rate') from exc
        if any(not x.is_finite() or x < 0 for x in rates):
            raise ValueError('Malformed gateway rate')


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
