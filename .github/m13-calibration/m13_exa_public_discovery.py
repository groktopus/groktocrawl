"""Meter the public-only Exa discovery rehearsal inside the benchmark network."""

import argparse
import asyncio
import json
import os
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from scripts.run_m13_deep_pair import write_receipt

_ENDPOINT = "https://mcp.exa.ai/mcp?tools=web_search_advanced_exa"
_TOOL = "web_search_advanced_exa"
_PROTOCOL = "2025-03-26"
_MAX_RESPONSE_BYTES = 1_000_000
_MAX_RESULTS = 8
_MAX_SNIPPET_CHARS = 768
PUBLIC_LOOKUPS = (
    (
        "sqlite-foreign-keys",
        "ordinary",
        "How does SQLite validate foreign key constraints?",
        ("sqlite.org", "/foreignkeys.html"),
    ),
    (
        "sqlite-foreign-keys",
        "targeted",
        "SQLite foreign key enforcement defaults PRAGMA per database connection official manual",
        ("sqlite.org", "/foreignkeys.html"),
    ),
    (
        "git-shallow-clone",
        "targeted",
        "git clone shallow depth single branch default remote tracking official manual",
        ("git-scm.com", "/docs/git-clone"),
    ),
    (
        "git-shallow-clone",
        "ordinary",
        "How does Git clone save disk space on a large repository?",
        ("git-scm.com", "/docs/git-clone"),
    ),
)
CADENCE_QUERIES = (
    "USGS historical earthquake magnitude catalog documentation",
    "National Weather Service cloud types educational guide",
    "ESA Gaia mission star catalogue public overview",
    "Library of Congress National Jukebox collection overview",
    "NOAA tide predictions reference datum explanation",
    "CERN Large Hadron Collider public overview dimensions",
    "Wikimedia Commons public astronomical image licensing help",
    "British Library public maps collection overview",
    "National Park Service Olympic National Park visitor center directory",
    "US National Archives founding documents education collection",
    "NASA Voyager mission gold record public overview",
    "NOAA coral bleaching public science explanation",
    "United States Antarctic Program station overview",
    "USDA public plant hardiness map zone description",
)
PUBLIC_SUITES = {
    "ranking": PUBLIC_LOOKUPS,
    "cadence": tuple(
        (f"public-{index:02d}", "cadence", query, None)
        for index, query in enumerate(CADENCE_QUERIES, start=1)
    ),
}


class ResponseLimitError(ValueError):
    """The upstream response exceeded the relay's byte allowance."""


class ExaDiscovery:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.headers = {"Accept": "application/json, text/event-stream"}
        self.initialized = False
        self.blocked_status: int | None = None
        self.sequence = 0
        self.lock = asyncio.Lock()

    async def _message(self, response: httpx.Response, request_id: int) -> dict:
        kind = response.headers.get("content-type", "").partition(";")[0]
        pending = bytearray()
        event: list[bytes] = []
        received = 0
        async for chunk in response.aiter_bytes(chunk_size=8192):
            received += len(chunk)
            if received > _MAX_RESPONSE_BYTES:
                raise ResponseLimitError("MCP response exceeds byte limit")
            pending.extend(chunk)
            if kind == "text/event-stream":
                while (end := pending.find(b"\n")) >= 0:
                    line = bytes(pending[:end]).rstrip(b"\r")
                    del pending[: end + 1]
                    if line.startswith(b"data:"):
                        event.append(line[5:].lstrip(b" "))
                    elif not line and event:
                        row = json.loads(b"\n".join(event))
                        event.clear()
                        if isinstance(row, dict) and row.get("id") == request_id:
                            return row
        if kind == "application/json":
            row = json.loads(pending)
            if isinstance(row, dict) and row.get("id") == request_id:
                return row
        raise ValueError("MCP response did not answer the request")

    async def _post(self, method: str, params: dict, *, notification: bool = False):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            self.sequence += 1
            message["id"] = self.sequence
        async with self.client.stream(
            "POST",
            _ENDPOINT,
            json=message,
            headers=self.headers,
            follow_redirects=False,
        ) as response:
            status = response.status_code
            if status in (401, 403, 429):
                self.blocked_status = status
            if notification or status != 200:
                return status, None
            row = await self._message(response, self.sequence)
            if method == "initialize" and (
                session := response.headers.get("Mcp-Session-Id")
            ):
                self.headers["Mcp-Session-Id"] = session
            return status, row

    async def search(self, query: str):
        async with self.lock:
            if self.blocked_status is not None:
                return self.blocked_status, None
            if not self.initialized:
                status, row = await self._post(
                    "initialize",
                    {
                        "protocolVersion": _PROTOCOL,
                        "capabilities": {},
                        "clientInfo": {
                            "name": "groktocrawl-public-rehearsal",
                            "version": "1",
                        },
                    },
                )
                if (
                    row is None
                    or (row.get("result") or {}).get("protocolVersion") != _PROTOCOL
                ):
                    return status, None
                self.headers["MCP-Protocol-Version"] = _PROTOCOL
                status, _ = await self._post(
                    "notifications/initialized", {}, notification=True
                )
                if status not in (200, 202, 204):
                    return status, None
                self.initialized = True
            status, row = await self._post(
                "tools/call",
                {
                    "name": _TOOL,
                    "arguments": {
                        "query": query,
                        "numResults": _MAX_RESULTS,
                        "type": "lite",
                        "textMaxCharacters": _MAX_SNIPPET_CHARS,
                    },
                },
            )
            if (
                row is None
                or not isinstance((result := row.get("result")), dict)
                or result.get("isError")
            ):
                return status, None
            documents = result.get("structuredContent")
            if documents is None:
                content = result.get("content")
                if (
                    not isinstance(content, list)
                    or len(content) != 1
                    or not isinstance(content[0], dict)
                ):
                    return status, None
                documents = json.loads(content[0].get("text", ""))
            if not isinstance(documents, dict) or not isinstance(
                documents.get("results"), list
            ):
                return status, None
            results = []
            for row in documents["results"][:_MAX_RESULTS]:
                if not isinstance(row, dict) or not isinstance(row.get("url"), str):
                    continue
                url = row["url"]
                try:
                    parsed = urlsplit(url)
                    if (
                        parsed.scheme not in {"http", "https"}
                        or not parsed.hostname
                        or parsed.username is not None
                    ):
                        continue
                except ValueError:
                    continue
                title = row.get("title")
                text = row.get("text")
                results.append(
                    {
                        "url": url,
                        "title": title[:300] if isinstance(title, str) else "",
                        "content": text[:_MAX_SNIPPET_CHARS]
                        if isinstance(text, str)
                        else "",
                        "engine": "exa",
                    }
                )
            return status, results

    async def close(self) -> None:
        if "Mcp-Session-Id" in self.headers:
            with suppress(httpx.HTTPError):
                await self.client.delete(
                    _ENDPOINT, headers=self.headers, timeout=3, follow_redirects=False
                )


def create_app(
    upstream: httpx.AsyncClient, ledger: Path, *, max_calls: int, suite: str = "ranking"
) -> FastAPI:
    allowed = frozenset(lookup[2] for lookup in PUBLIC_SUITES[suite])
    if type(max_calls) is not int or not 1 <= max_calls <= len(allowed):
        raise ValueError("Exa rehearsal allowance exceeds its public query set")
    route = ExaDiscovery(upstream)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.discovery = route

    @app.get("/search")
    async def search(request: Request):
        queries = request.query_params.getlist("q")
        if (
            len(request.scope["query_string"]) > 4096
            or len(queries) != 1
            or queries[0] not in allowed
            or request.query_params.get("format") != "json"
            or request.query_params.get("engines") not in (None, "exa")
        ):
            return JSONResponse(
                {"error": "Only fixed public rehearsal lookups are admitted"}, 400
            )
        if len(list(ledger.glob("*.intent.json"))) >= max_calls:
            return JSONResponse({"error": "Exa rehearsal ceiling reached"}, 429)
        if route.blocked_status is not None:
            return JSONResponse(
                {"error": "Exa route unavailable"},
                429 if route.blocked_status == 429 else 502,
            )
        receipt = uuid4().hex
        write_receipt(ledger / f"{receipt}.intent.json", {"endpoint": "exa-mcp-lite"})
        fd = os.open(ledger, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        status, rows, failure_kind = None, None, None
        try:
            async with asyncio.timeout(12):
                status, rows = await route.search(queries[0])
            if rows is None:
                failure_kind = "provider_unavailable"
        except ResponseLimitError:
            failure_kind = "response_limit"
        except (httpx.TimeoutException, TimeoutError):
            failure_kind = "deadline"
        except httpx.HTTPError:
            failure_kind = "transport"
        except (ValueError, TypeError, AttributeError):
            failure_kind = "invalid_response"
        write_receipt(
            ledger / f"{receipt}.json",
            {
                "upstream_status": status,
                "delivered": rows is not None,
                "results": len(rows) if rows is not None else 0,
                "failure_kind": failure_kind,
            },
        )
        if rows is None:
            return JSONResponse(
                {"error": "Exa route unavailable"}, 429 if status == 429 else 502
            )
        return {"results": rows, "engines": [{"name": "exa", "results": len(rows)}]}

    return app


async def serve(ledger: Path, max_calls: int, suite: str) -> None:
    async with httpx.AsyncClient(
        timeout=10, trust_env=False, follow_redirects=False
    ) as upstream:
        app = create_app(upstream, ledger, max_calls=max_calls, suite=suite)
        server = uvicorn.Server(
            uvicorn.Config(
                app, host="0.0.0.0", port=8080, access_log=False, log_level="warning"
            )
        )
        try:
            await server.serve()
        finally:
            await app.state.discovery.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--suite", choices=PUBLIC_SUITES, default="ranking")
    parser.add_argument("--max-calls", type=int, required=True)
    args = parser.parse_args()
    if not args.ledger.is_dir() or any(args.ledger.iterdir()):
        raise ValueError("Exa rehearsal requires an empty ledger")
    if not 1 <= args.max_calls <= len(PUBLIC_SUITES[args.suite]):
        parser.error("Call allowance exceeds the selected public suite")
    asyncio.run(serve(args.ledger, args.max_calls, args.suite))


if __name__ == "__main__":
    main()
