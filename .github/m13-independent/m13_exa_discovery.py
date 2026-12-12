"""Meter public-document search windows against one sealed benchmark launch."""

import argparse
import asyncio
import os
import re
import sqlite3
import stat
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from scripts.m13_exa_public_discovery import ExaDiscovery, ResponseLimitError

from scripts.run_m13_deep_pair import write_receipt


class ExaBudget:
    """Reserve once before dispatch. An unsettled request stops later work."""

    def __init__(self, path: Path, launch: str):
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise PermissionError("The search ledger must be an owner-private file")
        self.path = path.absolute()
        with closing(self.connect()) as db:
            if db.execute(
                "SELECT launch FROM campaign WHERE singleton=1"
            ).fetchone() != (launch,):
                raise ValueError("The search ledger belongs to a different launch")

    @classmethod
    def initialize(cls, path: Path, launch: str, windows: dict[str, int]):
        if not isinstance(launch, str) or re.fullmatch(r"[0-9a-f]{64}", launch) is None:
            raise ValueError("A sealed launch digest is required")
        by_pair = defaultdict(set)
        serving_pairs = 0
        for name, limit in windows.items():
            matched = re.fullmatch(
                r"(m13-[a-f0-9]{12}-0[12]):(control|treatment|components)", name
            )
            if matched is None or type(limit) is not int:
                raise ValueError("Unknown search window")
            pair, arm = matched.groups()
            if limit != (3 if arm == "components" else 2):
                raise ValueError("Wrong allowance for the search window")
            by_pair[pair].add(arm)
        for arms in by_pair.values():
            if arms == {"control", "treatment", "components"}:
                serving_pairs += 1
            elif arms != {"components"}:
                raise ValueError("Both serving arms must share the alternate provider")
        if (len(by_pair), serving_pairs, sum(windows.values())) != (46, 44, 314):
            raise ValueError("The launch must seal 46 component and 44 serving pairs")
        parent = path.parent.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or parent.st_mode & 0o077
        ):
            raise PermissionError("The search ledger directory must be owner-private")
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(
                """
                CREATE TABLE campaign (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    launch TEXT NOT NULL
                );
                CREATE TABLE windows (
                    name TEXT PRIMARY KEY,
                    allowance INTEGER NOT NULL CHECK(allowance IN (2, 3))
                );
                CREATE TABLE dispatches (
                    receipt TEXT PRIMARY KEY,
                    window TEXT NOT NULL REFERENCES windows(name),
                    delivered INTEGER CHECK(delivered IN (0, 1))
                );
                """
            )
            db.execute("INSERT INTO campaign VALUES (1,?)", (launch,))
            db.executemany("INSERT INTO windows VALUES (?,?)", windows.items())
        return cls(path, launch)

    def connect(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def check_window(self, window: str) -> None:
        with closing(self.connect()) as db:
            if not db.execute(
                "SELECT 1 FROM windows WHERE name=?", (window,)
            ).fetchone():
                raise ValueError("Unallocated search window")

    def reserve(self, window: str, receipt: str) -> bool:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            allowed = db.execute(
                """
                SELECT w.allowance,
                       (SELECT COUNT(*) FROM dispatches WHERE window=w.name),
                       (SELECT COUNT(*) FROM dispatches),
                       EXISTS(SELECT 1 FROM dispatches WHERE delivered IS NOT 1)
                FROM windows w WHERE w.name=?
                """,
                (window,),
            ).fetchone()
            if allowed is None:
                return False
            allowance, used, total, unavailable = allowed
            if used >= allowance or total >= 314 or unavailable:
                return False
            db.execute("INSERT INTO dispatches VALUES (?,?,NULL)", (receipt, window))
            return True

    def finish(self, window: str, receipt: str, *, delivered: bool) -> None:
        with closing(self.connect()) as db, db:
            updated = db.execute(
                "UPDATE dispatches SET delivered=? "
                "WHERE receipt=? AND window=? AND delivered IS NULL",
                (int(delivered), receipt, window),
            ).rowcount
            if updated != 1:
                raise ValueError("Search receipt is absent or already settled")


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
