"""Image format boundaries with isolated browser, store and network doubles."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from scraper.extract import extract_images

from tests.service.test_scrape_passthrough import _build_app

URL = "https://example.test/item"
HTML = '<html><body><img src="a.png" srcset="b.png 2x"></body></html>'
OBSERVED = [
    {"src": "a.png", "set": "b.png 2x", "current": "https://example.test/b.png"}
]


@pytest.mark.asyncio
@pytest.mark.parametrize("capture", ["ok", "malformed", "failed"])
async def test_rendered_selection(monkeypatch, capture):
    from scraper import fetch
    from scraper import fetch_tiers as tiers
    from scraper.app import ScrapeRequest, scrape

    from tests.unit.test_lightweight_only import _patch_common

    _patch_common(monkeypatch, shielded=False)
    monkeypatch.setattr(
        fetch, "_private_destination_error", AsyncMock(return_value=None)
    )
    requests = []
    client = MagicMock()
    client.__aenter__.return_value = client
    client.delete = AsyncMock()

    async def post(url, json):
        requests.append(json)
        action = json.get("action")
        result = {"html_length": len(HTML), "http_status": 200, "url": URL}
        if action == "executeScript":
            script = json["script"]
            if script == tiers._IMAGE_SNAPSHOT:
                if capture == "failed":
                    return SimpleNamespace(json=lambda: {"success": False})
                content = {
                    "html": HTML,
                    "images": OBSERVED if capture == "ok" else None,
                }
            elif script == "document.documentElement.outerHTML":
                content = HTML
            else:
                content = "Useful article about growing plants. " * 30
            result["script_result"] = content
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"id": "session", "success": True, "result": result},
        )

    client.post = AsyncMock(side_effect=post)
    monkeypatch.setattr(tiers, "trusted_control_httpx_client", lambda **kwargs: client)
    result = await scrape(
        ScrapeRequest(
            url=URL,
            force_browser=True,
            scrape_options={"formats": ["markdown", "images"]},
            contents={"extras": {"imageLinks": 1}},
        )
    )
    assert sum(event.get("action") == "navigate" for event in requests) == 1
    assert sum(
        event.get("script") == "document.documentElement.outerHTML"
        for event in requests
    ) == int(capture == "failed")
    assert not tiers.capture_images.get()
    data = result.data
    assert data["markdown"].startswith("Useful article")
    assert data["extras"]["imageLinks"] == ["https://example.test/a.png"]
    image = data["images"][0]
    assert image.get("currentSrc") == (
        OBSERVED[0]["current"] if capture == "ok" else None
    )
    assert image["url"].endswith("/a.png")
    assert image["variants"] == [{"url": "https://example.test/b.png", "density": 2}]


@pytest.mark.asyncio
async def test_isolated_renderer(monkeypatch):
    from scraper import fetch_tiers as tiers

    client = MagicMock()
    client.__aenter__.return_value = client
    client.delete = AsyncMock()

    async def post(url, json):
        action = json.get("action")
        result = {"html_length": len(HTML), "http_status": 200}
        if action == "executeScript":
            result["script_result"] = (
                {"html": HTML, "images": OBSERVED}
                if json["script"] == tiers._IMAGE_SNAPSHOT
                else "An article. " * 50
            )
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"id": "session", "success": True, "result": result},
        )

    client.post = AsyncMock(side_effect=post)
    monkeypatch.setattr(tiers, "trusted_control_httpx_client", lambda **kwargs: client)
    token = tiers.capture_images.set(True)
    try:
        result = await tiers.fetch_via_playwright(URL)
    finally:
        tiers.capture_images.reset(token)
    assert result["_observed_images"] == OBSERVED
    assert result["_image_html"] == HTML
    client.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_renderer_preserves_structured_markdown_and_full_html(monkeypatch):
    from scraper import fetch_tiers as tiers

    html = (
        "<html><body><!--"
        + " " * 50_100
        + "--><article><h1>Rendering Guide</h1>"
        + "<p>Fixture article with useful details about rendering web pages. "
        + '<a href="https://example.test/reference">See the reference</a>.</p>'
        + "</article></body></html>"
    )
    client = MagicMock()
    client.__aenter__.return_value = client
    client.delete = AsyncMock()

    async def post(url, json):
        result = {"url": URL, "http_status": 200, "html_length": len(html)}
        if json.get("action") == "executeScript":
            result["script_result"] = (
                html
                if json["script"] == "document.documentElement.outerHTML"
                else "Flat article text. " * 30
            )
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"id": "session", "success": True, "result": result},
        )

    client.post = AsyncMock(side_effect=post)
    monkeypatch.setattr(tiers, "trusted_control_httpx_client", lambda **kwargs: client)
    result = await tiers.fetch_via_playwright(URL)

    assert result["source"] == "browser-svc"
    assert "# Rendering Guide" in result["markdown"]
    assert "[See the reference](https://example.test/reference)" in result["markdown"]
    assert result["raw_html_start"] == html
    scripts = [
        call.kwargs["json"]["script"]
        for call in client.post.await_args_list
        if call.kwargs["json"].get("action") == "executeScript"
    ]
    assert scripts == ["document.documentElement.outerHTML"]
    client.delete.assert_awaited_once()


def test_public_scrape_and_schema():
    images = extract_images(HTML + '<img src="plain.jpg">', URL)
    app = _build_app(
        {"success": True, "data": {"images": images, "extras": {"imageLinks": ["a"]}}}
    )
    response = TestClient(app).post(
        "/v2/scrape",
        json={
            "url": URL,
            "formats": ["images"],
            "removeBase64Images": True,
            "contents": {"extras": {"imageLinks": 1}},
        },
    )
    data = response.json()["data"]
    assert data["images"] == images
    assert data["extras"] == {"imageLinks": ["a"]}
    assert app.state.scraper_client.scrape.await_args.kwargs["scrape_options"][
        "remove_base64_images"
    ]
    assert (
        "variants" in app.openapi()["components"]["schemas"]["ImageData"]["properties"]
    )


@pytest.mark.asyncio
async def test_cache_isolation_and_replay(monkeypatch):
    from agent.crawl_cache import CrawlCache
    from agent.crawler import CrawlEngine, CrawlOptions
    from agent.models import ScrapeOptions
    from agent.routes.crawl import stream_crawl

    monkeypatch.setattr("agent.crawler.validate_cached_source", AsyncMock())
    cache = CrawlCache()
    entries = {}
    cache.redis = MagicMock()
    cache.redis.get.side_effect = entries.get
    cache.redis.set.side_effect = lambda key, value, **kw: entries.update({key: value})
    images = extract_images(HTML, URL)
    scraper = MagicMock()
    scraper.scrape = AsyncMock(
        return_value={"success": True, "data": {"markdown": "hello", "images": images}}
    )

    async def run(formats, *, by_alias=True, **kwargs):
        opts = ScrapeOptions(formats=formats, **kwargs).model_dump(by_alias=by_alias)
        engine = CrawlEngine(
            scraper,
            options=CrawlOptions(max_depth=0, scrape_options=opts),
            crawl_cache=cache,
        )
        engine._get_html = AsyncMock(return_value=None)
        await engine._scrape_url(URL, 0, False, "example.test", None, None, None)
        return engine

    assert "images" not in (await run(["markdown"], maxAge=60000))._pages[0]
    assert (await run(["images"], minAge=1))._errors[0]["error_code"] == "CACHE_MISS"
    await run(["images"], maxAge=60000, by_alias=False)
    assert (await run(["images"], minAge=1, removeBase64Images=True))._errors
    assert (await run(["markdown", "images"], minAge=1))._errors
    pages = (await run(["images"], minAge=1))._pages
    assert pages[0]["images"] == images
    assert scraper.scrape.await_count == 2
    request = MagicMock()
    request.app.state.job_store.get_job.return_value = {
        "status": "completed",
        "data": {"pages": pages},
    }
    stream = await stream_crawl(request, "demo")
    event = await anext(stream.body_iterator)
    assert json.loads(event.split("data: ")[1])["images"] == images

    # Reuse the same cache entry through the live stream.
    from agent import crawl_stream

    monkeypatch.setattr("agent.crawl_cache.CrawlCache", lambda _: cache)
    monkeypatch.setattr(
        crawl_stream.CrawlEngine, "_get_html", AsyncMock(return_value=None)
    )
    scraper = AsyncMock()
    monkeypatch.setattr(crawl_stream, "ScraperClient", lambda _: scraper)
    monkeypatch.setattr(crawl_stream, "_HEARTBEAT_INTERVAL", 0.02)
    store = MagicMock()
    store.get_job.return_value = {"status": "processing"}
    events = [
        json.loads(event.split("data: ")[1])
        async for event in crawl_stream.crawl_event_stream(
            job_id="demo",
            url=URL,
            max_pages=1,
            max_depth=0,
            scraper_url="http://unused",
            store=store,
            sitemap_mode="skip",
            scrape_options={"formats": ["images"], "minAge": 1},
        )
        if "data: " in event
    ]
    assert [e.get("images") for e in events if e["type"] == "page"] == [images], events
    assert events[-1]["pages"][0]["images"] == images
    scraper.scrape.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other",
    ["markdown", "html", "rawHtml", "links", "screenshot", "screenshot@fullPage"],
)
async def test_format_independence(monkeypatch, other):
    from scraper import app, responsive_images

    fetch = AsyncMock(
        return_value={
            "raw_html_start": HTML,
            "markdown": "Body",
            "source": "playwright",
            "url": URL,
        }
    )
    monkeypatch.setattr(app, "smart_scrape", fetch)
    discover = MagicMock(wraps=responsive_images.discover_images)
    monkeypatch.setattr(responsive_images, "discover_images", discover)

    async def project(formats):
        response = await app.scrape(
            app.ScrapeRequest(url=URL, scrape_options={"formats": formats})
        )
        return response.data

    baseline = await project([other])
    discover.assert_not_called()
    assert not fetch.await_args.kwargs["force_browser"]
    combined = await project([other, "images"])
    assert combined.pop("images") == extract_images(HTML, URL)
    assert combined == baseline
    discover.assert_called_once()


@pytest.mark.asyncio
async def test_lightweight_filter(monkeypatch):
    from scraper import app

    html = '<img src="data:image/png;base64,AAAA" srcset="data:image/png;base64,BBBB 1x, safe.png 2x">'
    fetch = AsyncMock(
        return_value={
            "raw_html_start": html,
            "markdown": "Body",
            "source": "static",
            "url": URL,
        }
    )
    monkeypatch.setattr(app, "smart_scrape", fetch)
    response = await app.scrape(
        app.ScrapeRequest(
            url=URL,
            lightweight_only=True,
            scrape_options={"formats": ["images"], "removeBase64Images": True},
        )
    )
    assert not fetch.await_args.kwargs["force_browser"]
    images = response.data["images"]
    assert images[0]["url"].endswith("/safe.png")
    assert "data:" not in json.dumps(images)


def test_invalid_observations():
    from scraper.fetch_tiers import _image_hints

    for value in (None, {"html": HTML, "images": [{}]}, {"html": HTML, "images": None}):
        assert _image_hints(value, HTML) == {}
