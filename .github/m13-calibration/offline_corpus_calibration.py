"""Exercise the real search client on frozen public documents, with no egress."""
import argparse
import asyncio
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path

import httpx

from agent.searxng_client import SearXNGClient

LOCAL_HOST = "m13-frozen-index.invalid"


def refuse_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("External network disabled for corpus calibration")


def read_verified(root, relative, expected):
    original = root / relative
    path = original.resolve(strict=True)
    if not path.is_relative_to(root) or original.is_symlink():
        raise ValueError("Snapshot escaped the frozen corpus")
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("Frozen source digest mismatch")
    return payload


def build_index(database, root):
    inventory = json.loads((root / "source-snapshot-inventory.private.json").read_bytes())
    database.execute(
        "CREATE VIRTUAL TABLE documents USING fts5(url UNINDEXED, title, body)"
    )
    urls_and_hashes = []
    for source in sorted(inventory["sources"], key=lambda entry: entry["resolved_url"]):
        if source["status"] != "retained":
            raise ValueError("Missing frozen source")
        url = source["resolved_url"]
        digest = source["normalized_sha256"]
        body = read_verified(root, source["normalized_path"], digest).decode()
        title = next(line.strip().lstrip("# ") for line in body.splitlines() if line.strip())
        database.execute("INSERT INTO documents VALUES (?, ?, ?)", (url, title, body))
        urls_and_hashes.append((url, digest))
    if len({url for url, _ in urls_and_hashes}) != len(urls_and_hashes):
        raise ValueError("Duplicate frozen source")
    return urls_and_hashes


async def calibrate(database, cases):
    observed = []

    def respond(request):
        if request.url.host != LOCAL_HOST or request.url.path != "/search":
            raise RuntimeError("Unexpected route in offline calibration")
        query = request.url.params["q"]
        terms = re.findall(r"[^\W_]+", query.casefold())[:32]
        if query == "m13-outage-probe":
            raise httpx.ConnectError("Synthetic unavailable route", request=request)
        match = " OR ".join(f'"{term}"' for term in terms)
        rows = database.execute(
            "SELECT url, title, snippet(documents, 2, '', '', ' … ', 18)"
            " FROM documents WHERE documents MATCH ? ORDER BY rank, url LIMIT 5",
            (match,),
        ).fetchall() if match else []
        observed.append(len(rows))
        return httpx.Response(200, json={
            "results": [
                {"url": url, "title": title, "content": excerpt, "engines": ["frozen"]}
                for url, title, excerpt in rows
            ],
            "unresponsive_engines": [],
        })

    async def exercise(transport):
        client = SearXNGClient(f"http://{LOCAL_HOST}", max_searches=len(cases) + 2)
        await client.close()
        async with httpx.AsyncClient(transport=transport, trust_env=False) as mock:
            client._client = mock
            ranks = []
            for case in cases:
                rows, _ = await client.search(case["question"], limit=5)
                ranks.append(tuple(row["url"] for row in rows))
            empty, empty_health = await client.search("unmatchablea1b2c3d4")
            unavailable, unavailable_health = await client.search("m13-outage-probe")
            if empty or unavailable or empty_health.detail == unavailable_health.detail:
                raise RuntimeError("Empty results and unavailable search were not distinguished")
            if unavailable_health.detail != "SearXNG search failed":
                raise RuntimeError("Expected synthetic unavailability")
            return ranks

    transport = httpx.MockTransport(respond)
    first = await exercise(transport)
    second = await exercise(transport)
    if first != second or len(observed) != 2 * (len(cases) + 1):
        raise RuntimeError("Paired fixture routing diverged")
    return {
        "questions": len(cases),
        "paired_searches": len(cases),
        "fixture_queries_with_results": sum(bool(results) for results in first),
        "identical_rank_order_on_repeat": True,
        "empty_fixture_response_verified": True,
        "unavailable_fixture_response_verified": True,
        "live_provider_calls": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    args = parser.parse_args()
    root = args.corpus.resolve(strict=True)
    sys.addaudithook(refuse_network)
    questions = json.loads((root / "frozen-questions.json").read_bytes())["cases"]
    if any(set(case) != {"case_id", "question"} for case in questions):
        raise ValueError("Expected question-only inputs")
    with sqlite3.connect(":memory:") as database:
        sources = build_index(database, root)
        result = asyncio.run(calibrate(database, questions))
    result["verified_frozen_sources"] = len(sources)
    result["corpus_sha256"] = hashlib.sha256(
        json.dumps(sources, separators=(",", ":")).encode()
    ).hexdigest()
    result["paid_brave_microusd"] = 0
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
