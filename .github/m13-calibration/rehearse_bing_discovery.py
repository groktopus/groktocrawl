"""Prove alternate search resolves the same client request without Brave."""

import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from agent.searxng_client import SearXNGClient
from m13_bing_discovery import UPSTREAM, create_app, parse_feed

FEED = b"""<rss><channel>
<item><title>Ordinary docs</title><link>https://docs.example/ordinary</link><description>A public note</description></item>
<item><title>No</title><link>https://nobody@example.invalid/private</link></item>
<item><title>No</title><link>file:///etc/hosts</link></item>
</channel></rss>"""


async def replay(directory: Path, max_calls: int) -> None:
    requests = []

    async def provider(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET"
        assert str(request.url.copy_with(query=None)) == UPSTREAM
        assert "authorization" not in request.headers
        assert "x-subscription-token" not in request.headers
        assert request.url.params["format"] == "rss"
        assert request.url.params["mkt"] == "en-US"
        if len(requests) in (1, 3):
            return httpx.Response(
                200, content=FEED, headers={"content-type": "text/xml; charset=utf-8"}
            )
        return httpx.Response(
            302, headers={"Location": "https://api.search.brave.com/"}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(provider), follow_redirects=True, trust_env=False
    ) as upstream:
        app = create_app(upstream, directory, max_calls=max_calls)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://fixture"
        ) as probe:
            refused = await probe.get(
                "/search", params={"q": "fixture", "format": "json", "engines": "brave"}
            )
            assert refused.status_code == 400 and not requests
            client = SearXNGClient("http://fixture")
            await client._client.aclose()
            client._client = httpx.AsyncClient(transport=transport)
            try:
                rows, health = await client.search("normal fixture query")
                assert [row["url"] for row in rows] == ["https://docs.example/ordinary"]
                assert health.engines_responding == 1
            finally:
                await client.close()
            interrupted = await probe.get(
                "/search", params={"q": "other fixture query", "format": "json"}
            )
            assert interrupted.status_code == 502
            assert "location" not in interrupted.headers
            if max_calls == 3:
                followup = await probe.get(
                    "/search",
                    params={"q": "second follow-up fixture query", "format": "json"},
                )
                assert followup.status_code == 200
            exhausted = await probe.get(
                "/search", params={"q": "extra", "format": "json"}
            )
            assert exhausted.status_code == 429
    assert len(requests) == max_calls
    receipts = [json.loads(path.read_bytes()) for path in directory.glob("*.json")]
    assert receipts.count({"endpoint": "bing-rss"}) == max_calls
    assert {"upstream_status": 200, "delivered": True, "results": 1} in receipts
    assert {"upstream_status": 302, "delivered": False, "results": 0} in receipts
    assert not any(
        b"fixture query" in path.read_bytes() for path in directory.glob("*.json")
    )


def main() -> None:
    for invalid in (
        b"<!DOCTYPE rss><rss><channel/></rss>",
        "<!DOCTYPE rss><rss><channel/></rss>".encode("utf-16"),
    ):
        try:
            parse_feed(invalid)
        except ValueError:
            continue
        raise AssertionError("Unsafe RSS declaration was accepted")
    for max_calls in (2, 3):
        with TemporaryDirectory(dir=sys.argv[1]) as directory:
            asyncio.run(replay(Path(directory), max_calls))
    sys.stdout.write(
        "Verified real search-client compatibility, the two- and three-attempt caps, redacted receipts, and blocked redirects to Brave.\n"
    )


if __name__ == "__main__":
    main()
