"""Defensive destination fixtures use an injected resolver and no external I/O."""

import json
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from scraper import app as application
from scraper import cache, fetch, fetch_tiers, public_source

from common.capture_destination import DestinationDeniedError, resolve_and_validate


@pytest.fixture
def isolated_source(monkeypatch):
    connections = []
    routes = {}
    bodies = {}
    answers = {}
    resolutions = []

    async def resolve(host, port):
        resolutions.append((host, port))
        return answers.get(host, ["93.184.215.14"])

    async def vet(authority, **kwargs):
        return await resolve_and_validate(authority, resolver=resolve, **kwargs)

    async def gateway(host):
        try:
            await vet(f"{host}:443")
        except DestinationDeniedError:
            return False
        return True

    class CurlSession:
        def __init__(self, **_options):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def get(self, url, **kwargs):
            return await self.send("GET", url, **kwargs)

        async def head(self, url, **kwargs):
            return await self.send("HEAD", url, **kwargs)

        async def send(self, method, url, **kwargs):
            assert kwargs["allow_redirects"] is False
            connections.append((method, url))
            status, headers = routes.get((method, url), (200, {}))
            markdown = bodies.get(
                (method, url),
                "# Fixture article\n\n## Public fixture\n\n- "
                + ("Allowed fixture content. " * 30),
            )
            return SimpleNamespace(
                url=url,
                status_code=status,
                headers=headers,
                text=markdown,
            )

    monkeypatch.delenv("SCRAPER_CAPTURE_EGRESS_PROXY_URL", raising=False)
    monkeypatch.delenv("SCRAPER_PROXY_URL", raising=False)
    monkeypatch.setattr(public_source.requests, "AsyncSession", CurlSession)
    monkeypatch.setattr(public_source, "resolve_and_validate", vet)
    monkeypatch.setattr(public_source, "capture_gateway_hostname_is_public", gateway)
    monkeypatch.setattr(fetch._settings, "scraper_private_url_allowlist", "")
    monkeypatch.setattr(fetch, "get_registry", lambda: SimpleNamespace(_entries=[]))
    monkeypatch.setattr(
        fetch, "_politeness_check_and_delay", AsyncMock(return_value=(True, None))
    )
    return SimpleNamespace(
        routes=routes,
        bodies=bodies,
        answers=answers,
        connections=connections,
        resolutions=resolutions,
    )


@pytest.fixture
def fixture_source(isolated_source, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "test-site"))
    site = import_module("test_site.app")
    monkeypatch.setattr(site, "ENABLE_DYNAMIC", True)

    async def configure(path):
        url = f"https://origin.example{path}"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=site.app)
        ) as client:
            for method in ("HEAD", "GET"):
                response = await client.request(method, url)
                isolated_source.routes[method, url] = (
                    response.status_code,
                    dict(response.headers),
                )
                isolated_source.bodies[method, url] = response.text
        assert isolated_source.routes["HEAD", url][0] == 405
        return url

    return configure


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "SCRAPE_FALLBACK_FAILED",
        "PRIVATE_URL_BLOCKED",
        "SOURCE_DESTINATION_VALIDATION_UNAVAILABLE",
    ],
)
async def test_force_browser_recovers_from_rendering_miss_only(
    isolated_source, monkeypatch, code
):
    url = "https://origin.example/article"
    failed_render = {
        "error": "Fixture rendering unavailable",
        "error_code": code,
        "failure_outcome": "unavailable",
        "markdown": "",
        "source": "browser-svc",
        "url": url,
    }
    recovered = {
        "markdown": (
            "# Fixture article\n\nThis rendered content includes supporting details. "
            * 12
        ),
        "source": "flaresolverr",
        "url": url,
    }
    browser = AsyncMock(return_value=failed_render)
    flare = AsyncMock(return_value=recovered)
    monkeypatch.setattr(fetch, "fetch_via_playwright", browser)
    monkeypatch.setattr(fetch, "fetch_via_flaresolverr", flare)

    result = await fetch.smart_scrape(url, force_browser=True)

    browser.assert_awaited_once_with(url)
    if code == "SCRAPE_FALLBACK_FAILED":
        flare.assert_awaited_once_with(url)
        assert result["markdown"] == recovered["markdown"]
        assert result["recovery"]["outcome"] == "recovered"
        assert result["recovery"]["attempts"][-1] == {
            "strategy": "flaresolverr",
            "outcome": "success",
        }
    else:
        flare.assert_not_awaited()
        assert result == failed_render
    assert isolated_source.connections == []


@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.parametrize("method", ["HEAD", "GET"])
def test_denied_hop_terminates_http_cache_and_browser_routes(
    isolated_source,
    monkeypatch,
    scraper_service_headers,
    protected,
    method,
):
    if protected:
        monkeypatch.setenv(
            "SCRAPER_CAPTURE_EGRESS_PROXY_URL", "http://172.31.254.2:8080"
        )
    start = "https://origin.example/article"
    denied = "https://denied.example/fixture"
    isolated_source.routes[method, start] = (302, {"location": denied})
    isolated_source.answers["denied.example"] = ["93.184.215.15", "fd00::10"]
    lookup = AsyncMock(return_value=None)
    write = AsyncMock(side_effect=AssertionError("unexpected cache write"))
    browser = AsyncMock(side_effect=AssertionError("unexpected browser fallback"))
    monkeypatch.setattr(fetch, "_check_cache", lookup)
    monkeypatch.setattr(fetch, "_set_cache", write)
    monkeypatch.setattr(fetch, "fetch_via_playwright", browser)

    response = TestClient(application.app).post(
        "/scrape", headers=scraper_service_headers, json={"url": start}
    )

    assert response.status_code == 400, response.text
    assert response.json()["details"] == {"error_code": "PRIVATE_URL_BLOCKED"}
    assert isolated_source.connections == [("HEAD", start)] + (
        [("GET", start)] if method == "GET" else []
    )
    assert [call.args for call in lookup.await_args_list] == [(start,)]
    write.assert_not_awaited()
    browser.assert_not_awaited()


@pytest.mark.parametrize("status", [405, 501])
@pytest.mark.asyncio
async def test_unavailable_head_uses_guarded_lightweight_get(
    isolated_source, monkeypatch, status
):
    url = "https://origin.example/article"
    isolated_source.routes["HEAD", url] = (
        status,
        {"content-type": "application/octet-stream"},
    )
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    monkeypatch.setattr(fetch, "_set_cache", AsyncMock())
    browser = AsyncMock(side_effect=AssertionError("unexpected browser fallback"))
    monkeypatch.setattr(fetch, "fetch_via_playwright", browser)

    result = await fetch.smart_scrape(url, lightweight_only=True)

    assert result["source"] == "content-negotiation"
    assert "Allowed fixture content" in result["markdown"]
    assert isolated_source.connections == [("HEAD", url), ("GET", url)]
    assert ("origin.example", 443) in isolated_source.resolutions
    browser.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_only_dynamic_fixture_renders_in_browser(
    isolated_source, fixture_source, monkeypatch
):
    url = await fixture_source("/dynamic")
    markdown = (
        "# Dynamic Page\n\nDynamic Content Loaded\n\n"
        "Secondary dynamic content is also rendered."
    )
    render = AsyncMock(
        return_value={"markdown": markdown, "url": url, "source": "browser-svc"}
    )
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    monkeypatch.setattr(fetch, "_set_cache", AsyncMock())
    monkeypatch.setattr(fetch, "fetch_via_playwright", render)

    result = await fetch.smart_scrape(url)

    assert result["source"] == "browser-svc"
    assert result["markdown"] == markdown
    assert isolated_source.connections == [("HEAD", url), ("GET", url)]
    render.assert_awaited_once_with(url)


@pytest.mark.asyncio
async def test_get_only_article_with_a_loading_widget_keeps_static_content(
    isolated_source, fixture_source, monkeypatch
):
    url = await fixture_source("/dynamic")
    key = ("GET", url)
    article = (
        "This page already provides a complete explanation of how the fixture works. "
        "The optional widget loads separately from the rest of the article."
    )
    isolated_source.bodies[key] = isolated_source.bodies[key].replace(
        "<body>", f"<body><article><p>{article}</p></article>"
    )
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    monkeypatch.setattr(fetch, "_set_cache", AsyncMock())
    render = AsyncMock()
    monkeypatch.setattr(fetch, "fetch_via_playwright", render)

    result = await fetch.smart_scrape(url)

    assert result["source"] == "content-negotiation"
    assert article in result["markdown"]
    render.assert_not_awaited()


@pytest.mark.parametrize("path", ["/captcha-hcaptcha-grid", "/captcha-unresolved"])
@pytest.mark.parametrize("lightweight_only", [False, True])
@pytest.mark.asyncio
async def test_get_only_challenge_fixture_is_refused(
    isolated_source, fixture_source, monkeypatch, path, lightweight_only
):
    url = await fixture_source(path)
    html = isolated_source.bodies["GET", url]
    barrier = fetch._classify_barrier("", url, "", html)
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    write = AsyncMock()
    monkeypatch.setattr(fetch, "_set_cache", write)
    render = AsyncMock(
        side_effect=lambda url: fetch_tiers._barrier_result(url, "browser-svc", barrier)
    )
    monkeypatch.setattr(fetch, "fetch_via_playwright", render)
    monkeypatch.setattr(fetch, "_fetch_via_browser_svc", render)

    result = await fetch.smart_scrape(url, lightweight_only=lightweight_only)

    assert result["error"]
    assert result["markdown"] == ""
    assert isolated_source.connections == [("HEAD", url), ("GET", url)]
    if lightweight_only:
        render.assert_not_awaited()
    else:
        render.assert_awaited()
        assert result["error_code"] == "BARRIER_DETECTED"
        assert result["barrier"]["provider"] == "hcaptcha"
    write.assert_not_awaited()


@pytest.mark.parametrize("lightweight_only", [False, True])
@pytest.mark.parametrize(
    "optional_markup",
    [
        '<script src="https://www.google.com/recaptcha/api.js" async></script>',
        '<form><label>Your comment <textarea name="comment"></textarea></label>'
        '<div class="h-captcha"><textarea name="h-captcha-response"></textarea></div>'
        "<button>Post comment</button></form>",
        '<form><label>Email <input type="email" name="email"></label>'
        '<div class="cf-turnstile"></div><button>Send message</button></form>',
    ],
    ids=["provider-asset", "comment-widget", "contact-widget"],
)
@pytest.mark.asyncio
async def test_static_article_remains_available_with_incidental_captcha(
    isolated_source, monkeypatch, lightweight_only, optional_markup
):
    url = "https://origin.example/article"
    article = (
        "This article explains how to maintain and inspect a garden irrigation "
        "system. Check the emitter and check that the upstream valve opens fully."
    )
    isolated_source.routes["GET", url] = (200, {"content-type": "text/html"})
    isolated_source.bodies["GET", url] = (
        f"<html><body><article><h1>Irrigation maintenance</h1><p>{article}</p>"
        f"{optional_markup}</article></body></html>"
    )
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    monkeypatch.setattr(fetch, "_set_cache", AsyncMock())
    render = AsyncMock()
    monkeypatch.setattr(fetch, "fetch_via_playwright", render)

    result = await fetch.smart_scrape(url, lightweight_only=lightweight_only)

    assert result["source"] == "content-negotiation"
    assert article in result["markdown"]
    assert isolated_source.connections == [("HEAD", url), ("GET", url)]
    render.assert_not_awaited()


@pytest.mark.parametrize("lightweight_only", [False, True])
@pytest.mark.parametrize(
    "email",
    ['<input type="email" id="contact-email">', '<input type="email">'],
    ids=["id-only", "unlabeled"],
)
@pytest.mark.asyncio
async def test_static_article_with_contact_form_in_aside(
    isolated_source, monkeypatch, lightweight_only, email
):
    url = "https://origin.example/article"
    article = (
        "Check sprinkler nozzles for grit at the start of each season. "
        "Remove the screen and rinse it before reinstalling the nozzle."
    )
    isolated_source.routes["GET", url] = (200, {"content-type": "text/html"})
    isolated_source.bodies["GET", url] = (
        f"<html><body><article><h1>Sprinkler maintenance</h1><p>{article}</p></article>"
        f'<aside><form>{email}<div class="h-captcha">'
        '<textarea id="h-captcha-response" name="response"></textarea></div>'
        "<button>Send message</button></form></aside></body></html>"
    )
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    monkeypatch.setattr(fetch, "_set_cache", AsyncMock())
    render = AsyncMock()
    monkeypatch.setattr(fetch, "fetch_via_playwright", render)

    result = await fetch.smart_scrape(url, lightweight_only=lightweight_only)

    assert result["source"] == "content-negotiation"
    assert article in result["markdown"]
    render.assert_not_awaited()


@pytest.mark.parametrize(
    "widget",
    [
        '<textarea id="h-captcha-response" name="response"></textarea>',
        '<textarea id="response" name="h-captcha-response"></textarea>',
    ],
    ids=["challenge-id", "challenge-name"],
)
@pytest.mark.asyncio
async def test_challenge_field_is_not_evidence_of_a_contact_form(
    isolated_source, monkeypatch, widget
):
    url = "https://origin.example/article"
    isolated_source.routes["GET", url] = (200, {"content-type": "text/html"})
    isolated_source.bodies["GET", url] = (
        "<html><body><article><h1>Sprinkler maintenance</h1><p>Check sprinkler "
        "nozzles for grit at the start of each season. Remove the screen and "
        "rinse it before reinstalling the nozzle.</p></article>"
        f'<form>{widget}<input type="submit" id="continue"></form></body></html>'
    )
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    write = AsyncMock()
    monkeypatch.setattr(fetch, "_set_cache", write)

    result = await fetch.smart_scrape(url, lightweight_only=True)

    assert result["error"]
    assert result["markdown"] == ""
    write.assert_not_awaited()


@pytest.mark.asyncio
async def test_captcha_in_primary_form_keeps_page_challenge(
    isolated_source, monkeypatch
):
    url = "https://origin.example/article"
    isolated_source.routes["GET", url] = (200, {"content-type": "text/html"})
    isolated_source.bodies["GET", url] = (
        "<html><body><form><h1>Continue to the page</h1>"
        "<p>Enter the email address associated with your account. If you have "
        "more than one account, use the address linked to this request.</p>"
        '<input type="email" name="email"><div class="h-captcha"></div>'
        "<button>Continue</button></form></body></html>"
    )
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    write = AsyncMock()
    monkeypatch.setattr(fetch, "_set_cache", write)

    result = await fetch.smart_scrape(url, lightweight_only=True)

    assert result["error"]
    assert result["markdown"] == ""
    write.assert_not_awaited()


@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.asyncio
async def test_public_head_redirect_remains_available(
    isolated_source, monkeypatch, protected
):
    if protected:
        monkeypatch.setenv(
            "SCRAPER_CAPTURE_EGRESS_PROXY_URL", "http://172.31.254.2:8080"
        )
    start = "https://origin.example/article"
    final = "https://public.example/article"
    isolated_source.routes["HEAD", start] = (302, {"location": final})
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    monkeypatch.setattr(fetch, "_set_cache", AsyncMock())
    monkeypatch.setattr(
        fetch, "_maybe_degrade", AsyncMock(side_effect=lambda result, *_: result)
    )
    result = await fetch.smart_scrape(start, lightweight_only=True)
    assert result["source"] == "content-negotiation"
    assert isolated_source.connections == [
        ("HEAD", start),
        ("HEAD", final),
        ("GET", final),
    ]


@pytest.mark.asyncio
async def test_gateway_dial_denial_after_successful_preflight_is_terminal(
    isolated_source, monkeypatch
):
    monkeypatch.setenv("SCRAPER_CAPTURE_EGRESS_PROXY_URL", "http://172.31.254.2:8080")
    start = "http://origin.example/resource"
    isolated_source.routes["HEAD", start] = (403, {"Capture-Egress-Error": "403"})
    monkeypatch.setattr(fetch, "_check_cache", AsyncMock(return_value=None))
    browser = AsyncMock(side_effect=AssertionError("unexpected fallback"))
    monkeypatch.setattr(fetch, "fetch_via_playwright", browser)
    result = await fetch.smart_scrape(start)
    assert result["error_code"] == "PRIVATE_URL_BLOCKED"
    assert isolated_source.connections == [("HEAD", start)]
    browser.assert_not_awaited()


@pytest.mark.asyncio
async def test_warm_cache_vets_retained_source_before_reuse(
    isolated_source, monkeypatch
):
    start = "https://origin.example/article"
    final = "https://changed.example/article"
    isolated_source.answers["changed.example"] = ["10.20.30.40"]
    prior = {"markdown": "retained fixture", "_source_destination": final}
    valkey = SimpleNamespace(get=AsyncMock(return_value=json.dumps(prior)))
    monkeypatch.setattr(cache, "_get_cache_client", AsyncMock(return_value=valkey))
    result = await fetch.smart_scrape(start)
    assert result["error_code"] == "PRIVATE_URL_BLOCKED"
    assert result["markdown"] == ""
    assert isolated_source.connections == []


@pytest.mark.asyncio
async def test_private_grant_cannot_follow_another_hop_on_the_same_origin(
    isolated_source, monkeypatch
):
    monkeypatch.setattr(
        fetch._settings, "scraper_private_url_allowlist", "fixture.example"
    )
    start = "http://fixture.example:8000/source"
    isolated_source.answers["fixture.example"] = ["172.22.0.2"]
    isolated_source.routes["GET", start] = (302, {"location": "/other"})
    with pytest.raises(DestinationDeniedError):
        await public_source.source_client_for(start).get(start)
    assert isolated_source.connections == [("GET", start)]


@pytest.mark.parametrize("protected", [False, True])
def test_metadata_redirect_is_denied_before_contact(
    isolated_source, monkeypatch, scraper_service_headers, protected
):
    if protected:
        monkeypatch.setenv(
            "SCRAPER_CAPTURE_EGRESS_PROXY_URL", "http://172.31.254.2:8080"
        )
    start = "https://origin.example/article"
    denied = "https://denied.example/title"
    isolated_source.answers["denied.example"] = ["10.20.30.40"]
    isolated_source.routes["GET", start] = (302, {"location": denied})
    response = TestClient(application.app).post(
        "/scrape/meta", headers=scraper_service_headers, json={"url": start}
    )
    assert response.status_code == 400
    assert response.json()["details"] == {"error_code": "PRIVATE_URL_BLOCKED"}
    assert isolated_source.connections == [("GET", start)]
