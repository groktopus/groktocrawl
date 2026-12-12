"""Meter public-document search windows against one sealed benchmark launch."""

import argparse
import asyncio
import os
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from scripts.m13_exa_public_discovery import ExaDiscovery, ResponseLimitError
from scripts.m13_search_budget import SearchBudget

from scripts.run_m13_deep_pair import write_receipt


class ExaBudget(SearchBudget):
    serving_pairs = 44
    total_limit = 314


def create_app(
    upstream: httpx.AsyncClient, ledger: Path, budget: ExaBudget, *, window: str
) -> FastAPI:
    budget.check_window(window)
    relay = ExaDiscovery(upstream)
    dispatch = asyncio.Lock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.discovery = relay

    @app.get("/search")
    async def search(request: Request):
        params = request.query_params
        allowed = {"q", "format", "engines", "language", "pageno"}
        if (
            len(request.scope["query_string"]) > 4096
            or set(params) - allowed
            or any(len(params.getlist(field)) != 1 for field in params)
            or params.get("format") != "json"
            or params.get("engines") not in (None, "exa")
            or params.get("language") not in (None, "en")
            or params.get("pageno") not in (None, "1")
            or not (query := params.get("q", "")).strip()
            or len(query) > 300
            or not query.isprintable()
        ):
            return JSONResponse({"error": "Invalid alternate search request"}, 400)
        async with dispatch:
            receipt = uuid4().hex
            if not budget.reserve(window, receipt):
                return JSONResponse(
                    {"error": "Alternate search unavailable or exhausted"}, 429
                )
            write_receipt(
                ledger / f"{receipt}.intent.json", {"endpoint": "exa-mcp-lite"}
            )
            fd = os.open(ledger, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            status, results, failure = None, None, None
            try:
                async with asyncio.timeout(12):
                    status, results = await relay.search(query)
                if results is None:
                    failure = "provider_unavailable"
            except ResponseLimitError:
                failure = "response_limit"
            except (TimeoutError, httpx.TimeoutException):
                failure = "deadline"
            except httpx.HTTPError:
                failure = "transport"
            except (ValueError, TypeError, AttributeError):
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
            budget.finish(window, receipt, delivered=delivered)
            if not delivered:
                return JSONResponse(
                    {"error": "Alternate search unavailable"},
                    429 if status == 429 else 502,
                )
            return {
                "results": results,
                "engines": [{"name": "exa", "results": len(results)}],
            }

    return app


async def serve_window(ledger: Path, path: Path, launch: str, window: str) -> None:
    if not ledger.is_dir() or any(ledger.iterdir()):
        raise ValueError("An alternate search window requires fresh receipt storage")
    budget = ExaBudget(path, launch)
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=10
    ) as upstream:
        app = create_app(upstream, ledger, budget, window=window)
        server = uvicorn.Server(
            uvicorn.Config(app, host="0.0.0.0", port=8080, access_log=False)
        )
        try:
            await server.serve()
        finally:
            await app.state.discovery.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--budget", required=True, type=Path)
    parser.add_argument("--launch", required=True)
    parser.add_argument("--window", required=True)
    args = parser.parse_args()
    asyncio.run(serve_window(args.ledger, args.budget, args.launch, args.window))


if __name__ == "__main__":
    main()
