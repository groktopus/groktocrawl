"""Exercise isolated rendering and challenge refusal through the Docker stack.

Run inside scraper-svc with CI's exact fixture-host allowlist and fixture
gateway. The standalone embedded widget tests cover the legacy solver.
"""

import asyncio
import json
import os
from uuid import uuid4

import httpx
from scraper import app as scraper_app
from scraper.cache import _get_cache_client, _scrape_cache_key
from scraper.exceptions import BarrierDetectedError

CHALLENGE_PATHS = ("/captcha-hcaptcha-grid", "/captcha-unresolved")
CHALLENGE_ARTICLE = "Fixture CAPTCHA Grid Article"
DYNAMIC_CONTENT = "Dynamic Content Loaded"


def assert_challenge_details(details: dict) -> None:
    barrier = details["barrier"]
    assert barrier["detected"] is True
    assert barrier["type"] == "captcha"
    assert barrier["provider"] == "hcaptcha"
    assert details["recovery"]["exhausted"] is True
    assert CHALLENGE_ARTICLE not in json.dumps(details)


async def main() -> None:
    fixture = os.getenv("TIER3_FIXTURE_BASE_URL", "http://tier3-fixture:8000").rstrip(
        "/"
    )
    api = os.getenv("AGENT_BASE_URL", "http://agent-svc:8080").rstrip("/")
    nonce = uuid4().hex

    # Each service exercises the fixture with a fresh cache key.
    scraper_urls = [
        f"{fixture}{path}?probe={nonce}-scraper" for path in CHALLENGE_PATHS
    ]
    agent_urls = [f"{fixture}{path}?probe={nonce}-agent" for path in CHALLENGE_PATHS]
    challenge_keys = [_scrape_cache_key(url) for url in (*scraper_urls, *agent_urls)]
    cache = await _get_cache_client()
    assert cache is not None, "the runtime probe requires the scrape cache"
    for key in challenge_keys:
        assert await cache.get(key) is None

    rendered = await scraper_app.scrape(
        scraper_app.ScrapeRequest(
            url=f"{fixture}/dynamic?probe={nonce}-scraper", force_browser=True
        )
    )
    assert rendered.success and rendered.data, rendered
    assert rendered.data["source"] == "browser-svc"
    assert DYNAMIC_CONTENT in rendered.data["markdown"]

    for url in scraper_urls:
        try:
            await scraper_app.scrape(
                scraper_app.ScrapeRequest(url=url, force_browser=True)
            )
        except BarrierDetectedError as exc:
            assert exc.error_code == "BARRIER_DETECTED"
            assert_challenge_details(exc.details or {})
        else:
            raise AssertionError("isolated scraper accepted a challenge page")

    # Exercise the public API's default acquisition path without forcing Tier 3.
    headers = {"X-API-Key": os.environ["API_KEY"]} if os.getenv("API_KEY") else {}
    async with httpx.AsyncClient(
        timeout=120, headers=headers, trust_env=False
    ) as client:
        public_render = await client.post(
            f"{api}/v2/scrape", json={"url": f"{fixture}/dynamic?probe={nonce}-agent"}
        )
        assert public_render.status_code == 200, public_render.text
        body = public_render.json()
        assert body["success"] is True
        assert DYNAMIC_CONTENT in body["data"]["markdown"], (
            "the public scrape returned before rendering the dynamic fixture"
        )

        for url in agent_urls:
            refused = await client.post(f"{api}/v2/scrape", json={"url": url})
            assert refused.status_code == 502, refused.text
            body = refused.json()
            assert body["success"] is False
            assert body["error_code"] == "BARRIER_DETECTED", refused.text
            assert body.get("data") is None
            assert_challenge_details(body["details"])

    for key in challenge_keys:
        assert await cache.get(key) is None, "challenge page entered the cache"
    print(
        "CAPTCHA runtime probe: scraper and public API render the dynamic fixture "
        "and refuse both challenges without caching them"
    )


if __name__ == "__main__":
    asyncio.run(main())
