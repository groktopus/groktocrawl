#!/usr/bin/env python3
"""Record provider-reported completion costs for one disposable benchmark arm."""

import argparse
import hmac
import json
import os
import stat
import sys
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from scripts.run_m13_deep_pair import write_receipt

_MAX_REQUEST_BYTES = 24_576
_MAX_OUTPUT_TOKENS = 4_096
_RECEIPT_LIMIT_USD = Decimal("0.005")
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024


def _cost(value: str | None) -> Decimal | None:
    if not value or len(value) > 64:
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _private(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise PermissionError("meter ledger must be an owner-private directory")


def summarize(ledger: Path) -> dict:
    """Return no cost when any upstream call is missing reconcilable evidence."""
    _private(ledger)
    intents = sorted(ledger.glob("*.intent.json"))
    identifiers: set[str] = set()
    total = Decimal(0)
    reconciled = 0
    for intent in intents:
        receipt = intent.with_name(intent.name.removesuffix(".intent.json") + ".json")
        if not receipt.is_file():
            continue
        row = json.loads(receipt.read_bytes())
        call_id = row.get("provider_call_id")
        cost = _cost(row.get("provider_reported_cost_usd"))
        if not call_id or cost is None or call_id in identifiers:
            continue
        identifiers.add(call_id)
        total += cost
        reconciled += 1
    token_estimates: list[Decimal] = []
    for intent in intents:
        receipt = intent.with_name(intent.name.removesuffix(".intent.json") + ".json")
        if not receipt.is_file():
            continue
        row = json.loads(receipt.read_bytes())
        prompts = _count(row.get("input_tokens"))
        completions = _count(row.get("output_tokens"))
        # The original verifier's zero gateway quote has no usable rate.
        if row.get("requested_model") == "local":
            continue
        if prompts is not None and completions is not None:
            token_estimates.append(
                Decimal(prompts) * Decimal("0.10")
                + Decimal(completions) * Decimal("0.50")
            )
    quote = sum(token_estimates, Decimal(0))
    quoted_count = len(token_estimates)
    return {
        "estimated_cost_microusd": int(quote.to_integral_value(rounding=ROUND_HALF_UP))
        if intents and len(token_estimates) == len(intents)
        else None,
        "known_quote_subtotal_microusd": int(
            quote.to_integral_value(rounding=ROUND_HALF_UP)
        )
        if quoted_count
        else None,
        "calls_without_usable_rate_or_usage": len(intents) - quoted_count,
        "attempted_calls": len(intents),
        "reconciled_calls": reconciled,
        "provider_cost_microusd": int(
            (total * 1_000_000).to_integral_value(rounding=ROUND_HALF_UP)
        )
        if intents and len(intents) == reconciled
        else None,
    }


def create_meter(
    upstream: httpx.AsyncClient,
    ledger: Path,
    token: str,
    models: frozenset[str],
    max_calls: int,
    *,
    public_verifier_alternate: bool = False,
) -> FastAPI:
    _private(ledger)
    if not token or not models or max_calls < 1:
        raise ValueError(
            "meter needs authentication, admitted models and a call ceiling"
        )
    verifier_only = max_calls in (2, 6, 8, 9, 12, 14) and models == frozenset({"local"})
    priced_calibration = max_calls == 3 and len(models) == 2 and "local" in models
    planner_only = max_calls == 2 and models == frozenset({"general"})
    regular_calibration = verifier_only or priced_calibration or planner_only
    public_alternate = max_calls == 2 and models == frozenset({"cron"})
    if not (public_alternate if public_verifier_alternate else regular_calibration):
        raise ValueError("Meter requires an admitted model calibration configuration")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/v1/chat/completions")
    async def complete(request: Request) -> Response:
        caller_token = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(caller_token, f"Bearer {token}".encode()):
            return JSONResponse(
                {"error": "Meter authentication failed"}, status_code=401
            )

        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > _MAX_REQUEST_BYTES:
                return JSONResponse(
                    {"error": "Completion input limit"}, status_code=413
                )
        try:
            payload = json.loads(body)
        except ValueError:
            return JSONResponse({"error": "Invalid completion input"}, status_code=400)
        if not isinstance(payload, dict) or not isinstance(payload.get("model"), str):
            return JSONResponse({"error": "Missing admitted model"}, status_code=400)
        model = payload["model"]
        if model not in models or payload.get("stream", False) is not False:
            return JSONResponse({"error": "Unallocated model route"}, status_code=422)

        if (
            set(payload)
            - {"model", "messages", "max_tokens", "temperature", "response_format"}
            or type(payload.get("max_tokens")) is not int
            or not 1 <= payload["max_tokens"] <= _MAX_OUTPUT_TOKENS
            or not isinstance(payload.get("messages"), list)
            or any(
                not isinstance(message, dict)
                or set(message) != {"role", "content"}
                or message.get("role") not in {"system", "user"}
                or not isinstance(message.get("content"), str)
                for message in payload["messages"]
            )
        ):
            return JSONResponse(
                {"error": "Priced calibration envelope exceeded"}, status_code=422
            )
        previous = {
            path: json.loads(path.read_bytes())["model"]
            for path in ledger.glob("*.intent.json")
        }
        if priced_calibration:
            (earlier_planner,) = [
                path for path, route in previous.items() if route != "local"
            ] or [None]
            if model == "local":
                if (
                    earlier_planner is None
                    or list(previous.values()).count("local") >= 2
                ):
                    return JSONResponse(
                        {"error": "Verifier call outside fixture allowance"},
                        status_code=429,
                    )
                path = earlier_planner.with_name(
                    earlier_planner.name.removesuffix(".intent.json") + ".json"
                )
                if not path.is_file():
                    return JSONResponse(
                        {"error": "Planner has no terminal receipt"}, status_code=429
                    )
            elif previous:
                return JSONResponse(
                    {"error": "Duplicate planner attempt"}, status_code=429
                )

        for intent in previous:
            path = intent.with_name(intent.name.removesuffix(".intent.json") + ".json")
            if not path.is_file():
                continue
            prior = json.loads(path.read_bytes())
            amount = _cost(prior.get("provider_reported_cost_usd"))
            if amount is not None and amount > _RECEIPT_LIMIT_USD:
                return JSONResponse(
                    {"error": "Earlier model charge exceeds the limit"}, status_code=429
                )

        # This service uses one worker. No awaits separate the ceiling check
        # from the durable reservation, so concurrent calls share the ceiling.
        if sum(1 for _ in ledger.glob("*.intent.json")) >= max_calls:
            return JSONResponse(
                {"error": "Trial call ceiling reached"}, status_code=429
            )
        attempt = uuid4().hex
        write_receipt(ledger / f"{attempt}.intent.json", {"model": model})
        fd = os.open(ledger, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

        started = time.monotonic()
        result = None
        provider_call_id = None
        amount = None
        usage: dict = {}
        reported_model = None
        status = None
        headers: dict[str, str] = {}
        try:
            async with upstream.stream(
                "POST",
                "chat/completions",
                content=bytes(body),
                headers={
                    "Content-Type": "application/json",
                    "Accept-Encoding": "identity",
                },
            ) as response:
                status = response.status_code
                provider_call_id = (
                    response.headers.get("x-litellm-call-id", "")[:256] or None
                )
                amount = _cost(response.headers.get("x-litellm-response-cost"))
                for key in ("content-type", "retry-after"):
                    if value := response.headers.get(key):
                        headers[key] = value
                data = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    data.extend(chunk)
                    if len(data) > _MAX_RESPONSE_BYTES:
                        raise ValueError("provider response limit")
                result = bytes(data)
                try:
                    decoded = json.loads(result)
                except ValueError:
                    decoded = None
                if isinstance(decoded, dict):
                    if isinstance(decoded.get("usage"), dict):
                        usage = decoded["usage"]
                    if isinstance(decoded.get("model"), str):
                        reported_model = decoded["model"][:256]
        except (httpx.HTTPError, ValueError):
            # An unavailable response can still be billed. Its reservation
            # remains in the denominator and must not be dispatched again here.
            result = None

        write_receipt(
            ledger / f"{attempt}.json",
            {
                "provider_call_id": provider_call_id,
                "requested_model": model,
                "reported_model": reported_model,
                "upstream_status": status,
                "delivered": result is not None,
                "input_tokens": _count(usage.get("prompt_tokens")),
                "output_tokens": _count(usage.get("completion_tokens")),
                "provider_reported_cost_usd": str(amount)
                if amount is not None
                else None,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
            },
        )
        if result is None or status is None:
            return JSONResponse(
                {"error": "Completion response unavailable"}, status_code=502
            )
        return Response(result, status_code=status, headers=headers)

    return app


async def _serve(args: argparse.Namespace) -> None:
    route = os.environ.get("GROKTOCRAWL_M13_PROVIDER_URL", "").rstrip("/") + "/"
    gateway_key = os.environ.get("GROKTOCRAWL_M13_PROVIDER_KEY", "")
    meter_key = os.environ.get("GROKTOCRAWL_M13_METER_KEY", "")
    parsed = urlsplit(route)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not gateway_key
        or not meter_key
        or gateway_key == meter_key
    ):
        raise ValueError(
            "meter requires a fixed HTTPS provider and distinct credentials"
        )
    async with httpx.AsyncClient(
        base_url=route,
        headers={"Authorization": f"Bearer {gateway_key}"},
        trust_env=False,
        follow_redirects=False,
        timeout=120,
    ) as upstream:
        app = create_meter(
            upstream,
            args.ledger,
            meter_key,
            frozenset(args.model),
            args.max_calls,
            public_verifier_alternate=args.public_verifier_alternate,
        )
        config = uvicorn.Config(
            app, host=args.bind_host, port=args.port, access_log=False
        )
        await uvicorn.Server(config).serve()


def main() -> int:
    import asyncio

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    summary = sub.add_parser("summarize")
    summary.add_argument("--ledger", type=Path, required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--ledger", type=Path, required=True)
    serve.add_argument("--port", type=int, required=True)
    serve.add_argument(
        "--bind-host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1"
    )
    serve.add_argument("--max-calls", type=int, required=True)
    serve.add_argument("--model", action="append", required=True)
    serve.add_argument("--public-verifier-alternate", action="store_true")
    args = parser.parse_args()
    if args.command == "summarize":
        sys.stdout.write(json.dumps(summarize(args.ledger), sort_keys=True) + "\n")
    else:
        if not 1 <= args.port <= 65535:
            serve.error("the meter requires a valid port")
        asyncio.run(_serve(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
