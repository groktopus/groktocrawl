"""Public seed transport checks every peer before sending a request."""

from ipaddress import ip_address
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from curl_cffi.const import CurlOpt
from fastapi.testclient import TestClient
from pydantic import ValidationError
from scraper import app as application
from scraper import public_source
from scraper.source_http import SourceTransportConfigurationError

from common.capture_destination import DestinationDeniedError, parse_authority


def fixture_transport(monkeypatch, redirects):
    calls = []

    class Session:
        def __init__(self, **options):
            self.options = options

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def get(self, url, **kwargs):
            calls.append((url, self.options, kwargs))
            target = redirects.get(url)
            return SimpleNamespace(
                status_code=302 if target else 200,
                headers={"location": target} if target else {},
            )

    monkeypatch.setattr(public_source.requests, "AsyncSession", Session)
    monkeypatch.delenv("SCRAPER_CAPTURE_EGRESS_PROXY_URL", raising=False)
    monkeypatch.delenv("SCRAPER_PROXY_URL", raising=False)
    return calls


@pytest.mark.asyncio
async def test_public_redirects_use_fresh_pinned_destinations(monkeypatch):
    start, final = "https://seed.example/", "https://final.example/article"
    calls = fixture_transport(monkeypatch, {start: final})
    resolver = AsyncMock(
        side_effect=[
            (parse_authority("seed.example:443"), [ip_address("93.184.215.14")]),
            (parse_authority("final.example:443"), [ip_address("93.184.215.15")]),
        ]
    )
    monkeypatch.setattr(public_source, "resolve_and_validate", resolver)
    assert (await public_source.PublicSourceClient().get(start)).status_code == 200
    assert [call.args for call in resolver.await_args_list] == [
        ("seed.example:443",),
        ("final.example:443",),
    ]
    assert [item[0] for item in calls] == [start, final]
    assert calls[0][1]["curl_options"][CurlOpt.RESOLVE] == [
        "seed.example:443:93.184.215.14"
    ]
    assert calls[1][1]["curl_options"][CurlOpt.RESOLVE] == [
        "final.example:443:93.184.215.15"
    ]
    assert all(
        options["trust_env"] is False and not request["allow_redirects"]
        for _, options, request in calls
    )


@pytest.mark.asyncio
async def test_rejected_redirect_never_reaches_transport(monkeypatch):
    start = "https://seed.example/"
    calls = fixture_transport(monkeypatch, {start: "https://rejected.example/"})
    resolver = AsyncMock(
        side_effect=[
            (parse_authority("seed.example:443"), [ip_address("93.184.215.14")]),
            DestinationDeniedError(),
        ]
    )
    monkeypatch.setattr(public_source, "resolve_and_validate", resolver)
    with pytest.raises(DestinationDeniedError):
        await public_source.PublicSourceClient().get(start)
    assert [url for url, _, _ in calls] == [start]


@pytest.mark.asyncio
async def test_public_seed_keeps_operator_gateway_and_rejects_invalid_proxy(
    monkeypatch,
):
    url = "https://seed.example/"
    calls = fixture_transport(monkeypatch, {})
    monkeypatch.setenv("SCRAPER_PROXY_URL", "file:///unsupported-proxy")
    with pytest.raises(SourceTransportConfigurationError):
        await public_source.PublicSourceClient().get(url)
    assert calls == []
    monkeypatch.setenv("SCRAPER_CAPTURE_EGRESS_PROXY_URL", "http://192.0.2.1:8080")
    oracle = AsyncMock(return_value=True)
    monkeypatch.setattr(public_source, "capture_gateway_hostname_is_public", oracle)
    resolve = AsyncMock()
    monkeypatch.setattr(public_source, "resolve_and_validate", resolve)
    assert (await public_source.PublicSourceClient().get(url)).status_code == 200
    assert calls[0][1]["proxy"] == "http://192.0.2.1:8080"
    resolve.assert_not_awaited()
    oracle.assert_awaited_once_with("seed.example")


def test_seed_wire_shape_cannot_fall_through_to_legacy_scraping(
    monkeypatch, scraper_service_headers
):
    url = "https://seed.example/article"
    body = {"public_seed_url": url}
    with pytest.raises(ValidationError):
        application.ScrapeRequest.model_validate(body)
    guarded = AsyncMock(
        return_value={
            "url": url,
            "markdown": "Fixture text",
            "source": "content-negotiation",
        }
    )
    legacy = AsyncMock()
    monkeypatch.setattr(application, "scrape_public_seed", guarded)
    monkeypatch.setattr(application, "smart_scrape", legacy)
    response = TestClient(application.app).post(
        "/scrape", json=body, headers=scraper_service_headers
    )
    assert response.status_code == 200, response.text
    guarded.assert_awaited_once_with(url)
    legacy.assert_not_called()
