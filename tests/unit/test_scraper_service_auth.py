"""Credential failures are rejected before scraper work or diagnostic disclosure."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from scraper import app as application

from common.service_auth import SERVICE_AUTH_HEADER


@pytest.mark.parametrize("token", [None, "bc" * 32])
def test_scraper_denials_perform_no_acquisition(
    monkeypatch,
    scraper_service_headers,
    token,
):
    work = AsyncMock(
        side_effect=AssertionError("unauthorized caller reached acquisition")
    )
    monkeypatch.setattr(application, "smart_scrape", work)
    monkeypatch.setattr(application, "scrape_public_seed", work)
    monkeypatch.setattr(application, "fetch_meta_tags", work)
    client = TestClient(application.app)
    headers = {SERVICE_AUTH_HEADER: token} if token else {}
    requests = [
        ("POST", "/scrape", {"url": "https://source.example"}),
        ("POST", "/scrape", {"public_seed_url": "https://source.example"}),
        ("POST", "/scrape/meta", {"url": "https://source.example"}),
        ("GET", "/metrics", None),
        ("GET", "/ready/browser", None),
    ]
    for method, path, body in requests:
        result = client.request(method, path, headers=headers, json=body)
        assert result.status_code == 401, (path, result.text)
    assert client.get("/health", headers=headers).json() == {"status": "ok"}
    work.assert_not_awaited()


def test_scraper_accepts_credential_from_file_not_public_key_or_query(
    monkeypatch, scraper_service_headers
):
    monkeypatch.setenv("API_KEY", "test-public-key")
    work = AsyncMock(
        return_value={
            "markdown": "Allowed fixture content.",
            "source": "fixture",
            "url": "https://source.example",
        }
    )
    monkeypatch.setattr(application, "smart_scrape", work)
    client = TestClient(application.app)
    body = {"url": "https://source.example"}
    denial = client.post(
        "/scrape?api_key=test-public-key",
        json=body,
        headers={"X-API-Key": "test-public-key"},
    )
    assert denial.status_code == 401
    assert (
        client.post("/scrape", json=body, headers=scraper_service_headers).status_code
        == 200
    )
    work.assert_awaited_once()
    monkeypatch.setenv("SCRAPER_SERVICE_TOKEN_FILE", "/missing/test-token")
    assert (
        client.post("/scrape", json=body, headers=scraper_service_headers).status_code
        == 401
    )


def test_service_initialization_keeps_existing_separate_credentials(
    monkeypatch, tmp_path
):
    from common import service_auth_init
    from common.service_auth import service_token

    scraper = tmp_path / "scraper" / "token"
    semantic = tmp_path / "semantic" / "token"
    monkeypatch.setenv("SCRAPER_SERVICE_TOKEN_FILE", str(scraper))
    monkeypatch.setenv("SEMANTIC_SERVICE_TOKEN_FILE", str(semantic))
    monkeypatch.setattr(service_auth_init.os, "chown", lambda *_args: None)
    monkeypatch.setattr(service_auth_init.os, "fchown", lambda *_args: None)

    service_auth_init.initialize_service_token("scraper")
    service_auth_init.initialize_service_token("semantic")
    initial = (service_token("scraper"), service_token("semantic"))
    assert all(initial)
    assert initial[0] != initial[1]
    assert scraper.stat().st_mode & 0o777 == 0o440

    service_auth_init.initialize_service_token("scraper")
    service_auth_init.initialize_service_token("semantic")
    assert (service_token("scraper"), service_token("semantic")) == initial
