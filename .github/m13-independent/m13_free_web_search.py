"""Meter Yahoo via a private, credential-free SearXNG backend."""

import argparse
import asyncio
import ipaddress
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from scripts.m13_search_budget import SearchBudget

from scripts.run_m13_deep_pair import write_receipt

ENGINE = "searxng-yahoo"
MAX_RESPONSE_BYTES = 1024 * 1024


class FreeWebBudget(SearchBudget):
    serving_pairs = 46
    total_limit = 322


async def search_yahoo(upstream, url, query):
    async with upstream.stream(
        "GET", url, params={"engines": "yahoo", "format": "json", "q": query}
    ) as reply:
        status = reply.status_code
        if status != 200:
            return status, None, "provider_unavailable"
        data = bytearray()
        async for chunk in reply.aiter_bytes():
            if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                return status, None, "response_limit"
            data.extend(chunk)
    result = json.loads(data)
    if result.get("unresponsive_engines"):
        return status, None, "provider_unavailable"
    rows = result["results"]
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or row.get("engines") != ["yahoo"] for row in rows
    ):
        return status, None, "invalid_response"
    return status, rows[:8], None


def create_app(upstream, ledger: Path, budget: FreeWebBudget, *, backend, window):
    address = ipaddress.IPv4Address(backend)
    if not address.is_private or address.is_loopback or address.is_link_local:
        raise ValueError("Yahoo search requires a private SearXNG service")
    url = f"http://{address}:8080/search"
    budget.check_window(window)
    dispatch = asyncio.Lock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/search")
    async def search(request: Request):
        params = request.query_params
        if (
            len(request.scope["query_string"]) > 4096
            or set(params) - {"q", "format", "engines", "language", "pageno"}
            or any(len(params.getlist(field)) != 1 for field in params)
            or params.get("format") != "json"
            or params.get("engines") not in (None, "yahoo")
            or params.get("language") not in (None, "en")
            or params.get("pageno") not in (None, "1")
            or not (query := params.get("q", "")).strip()
            or len(query) > 300
            or not query.isprintable()
        ):
            return JSONResponse({"error": "Invalid free search request"}, 400)
        async with dispatch:
            receipt = uuid4().hex
            if not budget.reserve(window, receipt):
                return JSONResponse(
                    {"error": "Free search unavailable or exhausted"}, 429
                )
            write_receipt(ledger / f"{receipt}.intent.json", {"endpoint": ENGINE})
            fd = os.open(ledger, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            status, results, failure = None, None, None
            try:
                async with asyncio.timeout(12):
                    status, results, failure = await search_yahoo(upstream, url, query)
            except (TimeoutError, httpx.TimeoutException):
                failure = "deadline"
            except httpx.HTTPError:
                failure = "transport"
            except (ValueError, TypeError, AttributeError, KeyError):
                failure = "invalid_response"
            delivered = results is not None
            write_receipt(
                ledger / f"{receipt}.json",
                {
                    "upstream_status": status,
                    "delivered": delivered,
                    "results": len(results) if delivered else 0,
                    "failure_kind": failure,
                },
            )
            budget.finish(
                window,
                receipt,
                delivered=delivered,
                close_unavailable_window=status == 200
                and failure == "provider_unavailable",
            )
            if not delivered:
                return JSONResponse(
                    {"error": "Free search unavailable"}, 429 if status == 429 else 502
                )
            return {
                "results": results,
                "engines": [{"name": "yahoo", "results": len(results)}],
            }

    return app


async def serve_window(args):
    if not args.ledger.is_dir() or any(args.ledger.iterdir()):
        raise ValueError("A free search window requires fresh receipt storage")
    budget = FreeWebBudget(args.budget, args.launch)
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=10
    ) as upstream:
        app = create_app(
            upstream, args.ledger, budget, backend=args.backend, window=args.window
        )
        await uvicorn.Server(
            uvicorn.Config(app, host="0.0.0.0", port=8080, access_log=False)
        ).serve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--budget", required=True, type=Path)
    parser.add_argument("--launch", required=True)
    parser.add_argument("--window", required=True)
    parser.add_argument("--backend", required=True)
    asyncio.run(serve_window(parser.parse_args()))


if __name__ == "__main__":
    main()
