"""Meter the pinned benchmark's Brave Web Search calls without logging queries."""

import argparse
import asyncio
import hmac
import json
import os
import stat
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from scripts.m13_brave_budget import BraveBudget

from scripts.run_m13_deep_pair import write_receipt

PATH = "/res/v1/web/search"


def check_ledger(ledger):
    meta = ledger.lstat()
    if (
        not stat.S_ISDIR(meta.st_mode)
        or meta.st_uid != os.getuid()
        or stat.S_IMODE(meta.st_mode) & 0o077
    ):
        raise PermissionError("search meter requires an owner-private ledger")


def summarize(ledger, unit_microusd):
    check_ledger(ledger)
    requests = list(ledger.glob("*.intent.json"))
    successful = failed = 0
    for intent in requests:
        receipt = intent.with_name(intent.name.removesuffix(".intent.json") + ".json")
        if not receipt.is_file():
            continue
        status = json.loads(receipt.read_bytes()).get("upstream_status")
        if type(status) is not int:
            continue
        if 200 <= status < 300:
            successful += 1
        else:
            failed += 1
    unresolved = len(requests) - successful - failed
    return {
        "attempted": len(requests),
        "billable_successes": successful,
        "known_failed": failed,
        "unresolved": unresolved,
        "search_cost_microusd": (
            successful * unit_microusd
            if not unresolved and unit_microusd is not None
            else None
        ),
    }


def create_app(
    upstream,
    ledger,
    meter_key,
    max_calls,
    *,
    milestone_budget=None,
    result_limit=None,
    decision_retry=None,
):
    if result_limit is not None and (
        type(result_limit) is not int or not 1 <= result_limit <= 5
    ):
        raise ValueError("A capped campaign permits at most five results per search")
    check_ledger(ledger)
    if decision_retry is not None and milestone_budget is None:
        raise ValueError("Decision retry requires the persistent milestone ledger")
    if not meter_key or max_calls < 1:
        raise ValueError("meter credential and positive call ceiling required")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get(PATH)
    async def search(request: Request):
        supplied = request.headers.get("X-Subscription-Token", "").encode()
        if not hmac.compare_digest(supplied, meter_key.encode()):
            return JSONResponse({"error": "Invalid disposable search credential"}, 401)
        if (
            not request.query_params.get("q")
            or len(request.scope["query_string"]) > 32768
        ):
            return JSONResponse({"error": "Invalid search input"}, 400)
        if sum(1 for _ in ledger.glob("*.intent.json")) >= max_calls:
            return JSONResponse({"error": "Trial search ceiling reached"}, 429)
        identity = uuid4().hex
        if milestone_budget is not None and not milestone_budget.reserve(
            identity, decision_retry=decision_retry
        ):
            return JSONResponse({"error": "Milestone Brave ceiling reached"}, 429)
        write_receipt(ledger / f"{identity}.intent.json", {"endpoint": "brave-web"})
        fd = os.open(ledger, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        status = None
        result = None
        response_headers = {}
        parameters = request.query_params.multi_items()
        if result_limit is not None:
            requested = request.query_params.get("count", "")
            count = (
                min(int(requested), result_limit)
                if requested.isascii()
                and requested.isdigit()
                and len(requested) <= 3
                and int(requested) > 0
                else result_limit
            )
            parameters = [
                (name, value)
                for name, value in parameters
                if name not in {"count", "result_filter"}
            ]
            parameters.extend((("count", str(count)), ("result_filter", "web")))
        try:
            async with upstream.stream(
                "GET",
                PATH,
                params=parameters,
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            ) as reply:
                status = reply.status_code
                for name in (
                    "content-type",
                    "retry-after",
                    "x-ratelimit-limit",
                    "x-ratelimit-reset",
                    "x-ratelimit-remaining",
                ):
                    if value := reply.headers.get(name):
                        response_headers[name] = value
                data = bytearray()
                async for part in reply.aiter_bytes(chunk_size=65536):
                    data.extend(part)
                    if len(data) > 16 * 1024 * 1024:
                        raise ValueError("search response limit exceeded")
                if result_limit is not None and 200 <= status < 300:
                    payload = json.loads(data)
                    if not isinstance(payload, dict):
                        raise ValueError("Unexpected search payload")
                    web = payload.get("web", {})
                    if not isinstance(web, dict):
                        raise ValueError("Unexpected web result block")
                    results = web.get("results", [])
                    if not isinstance(results, list) or len(results) > count:
                        raise ValueError(
                            "Search violated its frozen source-result limit"
                        )
                result = bytes(data)
        except (ValueError, httpx.HTTPError):
            result = None
        write_receipt(
            ledger / f"{identity}.json",
            {
                "upstream_status": status,
                "delivered": result is not None,
            },
        )
        if (
            milestone_budget is not None
            and status is not None
            and not 200 <= status < 300
        ):
            milestone_budget.release_nonbillable(identity)
        if result is None or status is None:
            return JSONResponse({"error": "Search response unavailable"}, 502)
        return Response(result, status_code=status, headers=response_headers)

    return app


async def serve(args):
    gateway_key = os.environ.get("GROKTOCRAWL_M13_BRAVE_KEY", "")
    meter_key = os.environ.get("GROKTOCRAWL_M13_BRAVE_METER_KEY", "")
    if not gateway_key or not meter_key or gateway_key == meter_key:
        raise ValueError("search meter needs distinct provider and disposable keys")
    async with httpx.AsyncClient(
        base_url="https://api.search.brave.com",
        headers={"X-Subscription-Token": gateway_key},
        trust_env=False,
        follow_redirects=False,
        timeout=20,
    ) as upstream:
        app = create_app(
            upstream,
            args.ledger,
            meter_key,
            args.max_calls,
            milestone_budget=BraveBudget(args.milestone_budget),
            result_limit=5,
            decision_retry=args.decision_retry,
        )
        config = uvicorn.Config(
            app, host=args.bind_host, port=args.port, access_log=False
        )
        await uvicorn.Server(config).serve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    daemon = sub.add_parser("serve")
    daemon.add_argument("--ledger", type=Path, required=True)
    daemon.add_argument("--port", type=int, required=True)
    daemon.add_argument(
        "--bind-host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1"
    )
    daemon.add_argument("--max-calls", type=int, required=True)
    daemon.add_argument("--milestone-budget", type=Path, required=True)
    daemon.add_argument("--decision-retry")
    summary = sub.add_parser("summarize")
    summary.add_argument("--ledger", type=Path, required=True)
    summary.add_argument("--unit-microusd", type=int)
    args = parser.parse_args()
    if args.mode == "serve":
        if not 1 <= args.port <= 65535:
            daemon.error("valid port required")
        asyncio.run(serve(args))
    else:
        if args.unit_microusd is not None and args.unit_microusd < 0:
            summary.error("unit price must be nonnegative")
        print(json.dumps(summarize(args.ledger, args.unit_microusd), sort_keys=True))


if __name__ == "__main__":
    main()
