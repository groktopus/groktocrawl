"""Serve the same versioned public source bytes to both benchmark arms offline."""

import argparse
import asyncio
import hashlib
import json
import re
import socket
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from agent.scraper_client import ScraperClient
from agent.searxng_client import SearXNGClient
from offline_corpus_calibration import build_index, refuse_network


def verify_package(root, expected_sha256):
    inventory = json.loads(
        (root / "source-snapshot-inventory.private.json").read_bytes()
    )
    expected_paths = {"frozen-questions.json", "source-snapshot-inventory.private.json"}
    for row in inventory["sources"]:
        if set(row) != {
            "status",
            "resolved_url",
            "normalized_path",
            "normalized_sha256",
        }:
            raise ValueError("Expected a label-free source manifest")
        relative = row["normalized_path"]
        if not re.fullmatch(r"snapshots/[0-9]{2}\.text", relative):
            raise ValueError("Unexpected frozen source path")
        if relative in expected_paths:
            raise ValueError("Duplicate frozen source path")
        expected_paths.add(relative)
    files = {}
    for path in root.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Unexpected file in offline package")
        if path.is_file():
            files[str(path.relative_to(root))] = path
        elif path != root / "snapshots":
            raise ValueError("Unexpected directory in offline package")
    if set(files) != expected_paths:
        raise ValueError("Unexpected files in offline package")
    seal = hashlib.sha256()
    for relative, path in sorted(files.items()):
        seal.update(relative.encode() + b"\0")
        seal.update(hashlib.sha256(path.read_bytes()).digest())
    if seal.hexdigest() != expected_sha256:
        raise ValueError("Frozen acquisition package digest mismatch")


def make_fixture(database):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/search")
    async def search(q: str):
        terms = re.findall(r"[^\W_]+", q.casefold())[:32]
        match = " OR ".join(f'"{term}"' for term in terms)
        results = (
            database.execute(
                "SELECT url, title, snippet(documents, 2, '', '', ' … ', 18)"
                " FROM documents WHERE documents MATCH ? ORDER BY rank, url LIMIT 5",
                (match,),
            ).fetchall()
            if terms
            else []
        )
        return {
            "results": [
                {"url": url, "title": title, "content": excerpt, "engines": ["frozen"]}
                for url, title, excerpt in results
            ],
            "unresponsive_engines": [],
        }

    @app.post("/scrape")
    async def scrape(request: Request):
        body = await request.json()
        url = body.get("url")
        if not isinstance(url, str) or body.get("force_browser"):
            return JSONResponse(
                {"success": False, "error": "Unsupported fixture request"}, 400
            )
        row = database.execute(
            "SELECT title, body FROM documents WHERE url = ?", (url,)
        ).fetchone()
        if row is None:
            return JSONResponse(
                {"success": False, "error": "Source not in frozen corpus"}, 404
            )
        title, markdown = row
        return {
            "success": True,
            "data": {
                "markdown": markdown,
                "source": "frozen-fixture",
                "metadata": {"title": title, "sourceURL": url},
            },
        }

    return app


async def snapshot_arm(app, questions, source_digests, endpoint):
    search = SearXNGClient(endpoint, max_searches=len(questions))
    scraper = ScraperClient(endpoint)
    await search.close()
    await scraper.close()
    observed = []
    transport = httpx.ASGITransport(app) if app is not None else None
    async with httpx.AsyncClient(
        transport=transport,
        trust_env=False,
        base_url=endpoint,
    ) as client:
        search._client = client
        scraper._client = client
        for case in questions:
            hits, _ = await search.search(case["question"], limit=3)
            captures = []
            for hit in hits:
                source_url = hit["url"]
                response = await scraper.scrape(source_url, lightweight_only=True)
                assert response["success"]
                payload = response["data"]["markdown"].encode()
                assert response["data"]["metadata"]["sourceURL"] == source_url
                digest = hashlib.sha256(payload).hexdigest()
                assert digest == source_digests[source_url]
                captures.append((source_url, digest))
            observed.append((case["case_id"], captures))
        unknown = await scraper.scrape(
            "https://outside-corpus.invalid/no-fallback", lightweight_only=True
        )
        assert unknown == {"success": False, "error": "Source not in frozen corpus"}
        assert search.search_attempts == len(questions)
    return observed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--input-sha256", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve-port", type=int)
    mode.add_argument("--check-endpoint")
    args = parser.parse_args()
    root = args.corpus.resolve(strict=True)
    verify_package(root, args.input_sha256)
    questions = json.loads((root / "frozen-questions.json").read_bytes())["cases"]
    if any(set(case) != {"case_id", "question"} for case in questions):
        raise ValueError("Expected label-free question inputs")
    with closing(sqlite3.connect(":memory:")) as database:
        sources = dict(build_index(database, root))
        assert all(urlsplit(url).scheme == "https" for url in sources)
        database.execute("PRAGMA query_only = ON")
        if args.serve_port is not None:
            sys.addaudithook(refuse_network)
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", args.serve_port))
                listener.listen()
                port = listener.getsockname()[1]
                print(json.dumps({"bound_port": port}), flush=True)
                config = uvicorn.Config(
                    make_fixture(database),
                    access_log=False,
                    log_level="warning",
                    proxy_headers=False,
                )
                uvicorn.Server(config).run(sockets=[listener])
            return

    endpoint = urlsplit(args.check_endpoint)
    if (
        endpoint.scheme != "http"
        or endpoint.hostname != "127.0.0.1"
        or endpoint.port is None
        or endpoint.username
        or endpoint.password
        or endpoint.path
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("Fixture validation requires a loopback HTTP endpoint")
    first = asyncio.run(snapshot_arm(None, questions, sources, args.check_endpoint))
    second = asyncio.run(snapshot_arm(None, questions, sources, args.check_endpoint))
    assert first == second and len(first) == len(questions)
    print(
        json.dumps(
            {
                "paired_question_count": len(first),
                "verified_first_pass_fetches_per_arm": sum(
                    len(rows) for _, rows in first
                ),
                "shared_order_and_exact_bytes": True,
                "out_of_corpus_fetch_refused_in_each_arm": True,
                "live_provider_calls": 0,
                "first_pass_bundle_sha256": hashlib.sha256(
                    json.dumps(first, separators=(",", ":")).encode()
                ).hexdigest(),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
