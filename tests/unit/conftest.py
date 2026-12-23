"""Fixtures for explicit authenticated calls into private HTTP services."""

import pytest

from common.service_auth import service_auth_headers


@pytest.fixture
def scraper_service_headers(monkeypatch, tmp_path):
    token_file = tmp_path / "scraper-token"
    token_file.write_text("ab" * 32)
    monkeypatch.setenv("SCRAPER_SERVICE_TOKEN_FILE", str(token_file))
    return service_auth_headers("scraper")
