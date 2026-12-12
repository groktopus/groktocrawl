"""Two-call, credential-free Bing RSS relay for matched discovery."""

import argparse
import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from xml.etree import ElementTree

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from scripts.run_m13_deep_pair import write_receipt

UPSTREAM = "https://www.bing.com/search"
MAX_RESPONSE_BYTES = 1_000_000
MAX_RESULTS = 8
XML_TYPES = {"text/xml", "application/rss+xml", "application/xml"}


def parse_feed(raw: bytes) -> list[dict[str, str]]:
    text = raw.decode("utf-8")
    if "\0" in text or "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError("RSS document declarations are disabled")
    root = ElementTree.fromstring(text)
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError("Unexpected Bing response format")
    results = []
    for item in root.findall("./channel/item"):
        link = (item.findtext("link") or "").strip()
        try:
            address = urlsplit(link)
            if address.scheme not in {"http", "https"} or not address.hostname:
                continue
            if address.username is not None or address.password is not None:
                continue
        except ValueError:
            continue
        results.append(
            {
                "url": link,
                "title": item.findtext("title") or "",
                "content": item.findtext("description") or "",
                "engine": "bing",
            }
        )
        if len(results) == MAX_RESULTS:
            break
    return results


def create_app(
    upstream: httpx.AsyncClient, ledger: Path, *, max_calls: int = 2
) -> FastAPI:
    if type(max_calls) is not int or not 1 <= max_calls <= 3:
        raise ValueError(
            "Discovery relay requires a call ceiling between one and three"
        )
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/search")
    async def search(request: Request):
        queries = request.query_params.getlist("q")
        if (
            len(queries) != 1
            or not queries[0].strip()
            or len(queries[0]) > 300
            or request.query_params.get("format") != "json"
            or request.query_params.get("engines") not in (None, "bing")
            or len(request.scope["query_string"]) > 4096
        ):
            return JSONResponse({"error": "Invalid discovery request"}, 400)
        if len(list(ledger.glob("*.intent.json"))) >= max_calls:
            return JSONResponse({"error": "Discovery search ceiling reached"}, 429)
        receipt_id = uuid4().hex
        write_receipt(ledger / f"{receipt_id}.intent.json", {"endpoint": "bing-rss"})
        fd = os.open(ledger, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        status = None
        results = None
        try:
            async with upstream.stream(
                "GET",
                UPSTREAM,
                params={"q": queries[0], "format": "rss", "mkt": "en-US"},
                follow_redirects=False,
            ) as reply:
                status = reply.status_code
                kind = reply.headers.get("content-type", "").split(";", 1)[0].strip()
                if status == 200 and kind in XML_TYPES:
                    raw = bytearray()
                    async for part in reply.aiter_bytes(chunk_size=65536):
                        raw.extend(part)
                        if len(raw) > MAX_RESPONSE_BYTES:
                            raise ValueError("Bing response exceeds the size bound")
                    results = parse_feed(bytes(raw))
        except (httpx.HTTPError, ElementTree.ParseError, ValueError):
            pass
        write_receipt(
            ledger / f"{receipt_id}.json",
            {
                "upstream_status": status,
                "delivered": results is not None,
                "results": len(results) if results is not None else 0,
            },
        )
        if results is None:
            return JSONResponse(
                {"error": "Bing discovery unavailable"}, 429 if status == 429 else 502
            )
        return {
            "results": results,
            "engines": [{"name": "bing", "results": len(results)}],
        }

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--max-calls", type=int, choices=range(1, 4), default=2)
    args = parser.parse_args()
    if not args.ledger.is_dir() or any(args.ledger.iterdir()):
        raise ValueError("Discovery relay requires an empty attempt ledger")
    asyncio.run(serve(args.ledger, args.max_calls))


async def serve(ledger: Path, max_calls: int) -> None:
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=12
    ) as upstream:
        app = create_app(upstream, ledger, max_calls=max_calls)
        server = uvicorn.Server(
            uvicorn.Config(
                app, host="0.0.0.0", port=8080, access_log=False, log_level="warning"
            )
        )
        await server.serve()


if __name__ == "__main__":
    main()
