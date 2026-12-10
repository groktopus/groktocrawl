"""Serve the same versioned public source bytes to both benchmark arms offline."""

import argparse
import asyncio
import hashlib
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from agent.scraper_client import ScraperClient
from agent.searxng_client import SearXNGClient
from offline_corpus_calibration import build_index, refuse_network


def make_fixture(database):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/search")
    async def search(q: str):
        terms = re.findall(r"[^\W_]+", q.casefold())[:32]
        match = " OR ".join(f'"{term}"' for term in terms)
        results = database.execute(
            "SELECT url, title, snippet(documents, 2, '', '', ' … ', 18)"
            " FROM documents WHERE documents MATCH ? ORDER BY rank, url LIMIT 5",
            (match,),
        ).fetchall() if terms else []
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
            return JSONResponse({"success": False, "error": "Unsupported fixture request"}, 400)
        row = database.execute(
            "SELECT title, body FROM documents WHERE url = ?", (url,)
        ).fetchone()
        if row is None:
            return JSONResponse({"success": False, "error": "Source not in frozen corpus"}, 404)
        title, markdown = row
        return {"success": True, "data": {
            "markdown": markdown,
            "source": "frozen-fixture",
            "metadata": {"title": title, "sourceURL": url},
        }}

    return app


async def snapshot_arm(app, questions, source_digests, endpoint):
    search = SearXNGClient(endpoint, max_searches=len(questions))
    scraper = ScraperClient(endpoint)
    await search.close()
    await scraper.close()
    observed = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), trust_env=False, base_url=endpoint,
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
        unknown = await scraper.scrape("https://outside-corpus.invalid/no-fallback", lightweight_only=True)
        assert unknown == {"success": False, "error": "Source not in frozen corpus"}
        assert search.search_attempts == len(questions)
    return observed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    args = parser.parse_args()
    root = args.corpus.resolve(strict=True)
    questions = json.loads((root / "frozen-questions.json").read_bytes())["cases"]
    if any(set(case) != {"case_id", "question"} for case in questions):
        raise ValueError("Expected label-free question inputs")
    sys.addaudithook(refuse_network)
    with closing(sqlite3.connect(":memory:")) as database:
        sources = dict(build_index(database, root))
        assert all(urlsplit(url).scheme == "https" for url in sources)
        database.execute("PRAGMA query_only = ON")
        first = asyncio.run(snapshot_arm(make_fixture(database), questions, sources, "http://control.invalid"))
        second = asyncio.run(snapshot_arm(make_fixture(database), questions, sources, "http://treatment.invalid"))
    assert first == second and len(first) == len(questions)
    receipt = {
        "paired_question_count": len(first),
        "nonempty_first_passes_per_arm": sum(bool(rows) for _, rows in first),
        "verified_first_pass_fetches_per_arm": sum(len(rows) for _, rows in first),
        "shared_order_and_exact_bytes": True,
        "out_of_corpus_fetch_refused_in_each_arm": True,
        "live_provider_calls": 0,
        "first_pass_bundle_sha256": hashlib.sha256(
            json.dumps(first, separators=(",", ":")).encode()
        ).hexdigest(),
    }
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
