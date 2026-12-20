"""Contracts for the fixed-destination retained research portal facade."""

import json
import sys
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient
from portal import retained_proxy
from portal.app import app


def test_retained_home_and_proxy_default_off(monkeypatch):
    monkeypatch.delenv("FEATURE_PORTAL_RETAINED_RESEARCH", raising=False)
    client = TestClient(app)
    assert 'id="searchForm"' in client.get("/").text
    response = client.get("/research/api/workspace")
    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "private, no-store"


def test_retained_proxy_contracts(monkeypatch):
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH", "true")
    owner = {
        "Authorization": "Bearer fixture-service-key",
        "X-GroktoCrawl-Portal-Subject": "fixture-owner",
        "X-GroktoCrawl-Portal-Token": "fixture-owner-token",
    }
    monkeypatch.setitem(
        sys.modules,
        "portal.retained_owner",
        SimpleNamespace(require_retained_owner=lambda _request: dict(owner)),
    )
    requests = []

    def upstream(request):
        requests.append(request)
        if request.url.path.endswith(("/events", "/ask-stream")):
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=b"event: progress\n\n",
            )
        if request.url.path.endswith("/download"):
            return httpx.Response(
                200,
                headers={
                    "Content-Type": "application/zip",
                    "X-GroktoCrawl-Archive-Completeness": "partial",
                },
                content=b"PK",
            )
        return httpx.Response(202, json={"run_id": "test-1"})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        retained_proxy.httpx,
        "AsyncClient",
        lambda **options: original(transport=httpx.MockTransport(upstream), **options),
    )
    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    assert 'id="researchForm"' in response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    assert owner["Authorization"] not in response.text
    assert 'data-legacy-fallback="false"' in response.text
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_LEGACY_FALLBACK", "true")
    assert 'data-legacy-fallback="true"' in client.get("/").text

    key = {"Idempotency-Key": "test-key"}
    admission = {"objective": "Question", "profile": "ask"}
    response = client.post(
        "/research/api/runs",
        headers={**key, "Authorization": "Bearer browser-value"},
        json=admission,
    )
    assert response.status_code == 202
    assert requests[-1].url.path == "/experimental/research/v1/runs"
    assert requests[-1].headers["Authorization"] == owner["Authorization"]
    assert requests[-1].headers["Idempotency-Key"] == "test-key"
    assert json.loads(requests[-1].content) == admission

    response = client.get(
        "/research/api/runs/test-1/events?wait_ms=800&unrelated=value",
        headers={"Last-Event-ID": "test-1:2"},
    )
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.content == b"event: progress\n\n"
    assert requests[-1].headers["Last-Event-ID"] == "test-1:2"
    assert dict(requests[-1].url.params) == {"wait_ms": "800"}
    response = client.get("/research/api/runs/test-1/ask-stream")
    assert response.content == b"event: progress\n\n"
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.headers["X-Accel-Buffering"] == "no"
    assert requests[-1].url.path == "/experimental/research/v1/runs/test-1/ask-stream"
    assert requests[-1].headers["X-GroktoCrawl-Portal-Subject"] == "fixture-owner"

    response = client.get("/research/api/exports/test-3/download")
    assert response.content == b"PK"
    assert response.headers["X-GroktoCrawl-Archive-Completeness"] == "partial"
    assert (
        response.headers["Content-Disposition"]
        == 'attachment; filename="research-test-3.zip"'
    )

    response = client.get("/research/api/workspace?limit=10&unrelated=value")
    assert response.status_code == 202
    assert dict(requests[-1].url.params) == {"limit": "10"}

    assert (
        client.post(
            "/research/api/exports/test-3/retry", headers=key, json={}
        ).status_code
        == 202
    )
    assert json.loads(requests[-1].content) == {}
    assert requests[-1].headers["Idempotency-Key"] == "test-key"

    export = {"run_id": "test-1", "scope": "whole_run", "packaging": "zip"}
    assert (
        client.post("/research/api/exports", headers=key, json=export).status_code
        == 202
    )
    assert json.loads(requests[-1].content) == {**export, "formats": ["markdown"]}

    request_count = len(requests)
    assert (
        client.post(
            "/research/api/exports/test-3/retry",
            headers=key,
            json={"formats": ["html"]},
        ).status_code
        == 422
    )
    assert client.get("/research/api/artifacts/test-1").status_code == 404
    assert (
        client.get(
            "/research/api/runs/test-1/events", headers={"Last-Event-ID": "other-1:2"}
        ).status_code
        == 422
    )
    assert client.post("/research/api/runs", json=admission).status_code == 422
    assert (
        client.post(
            "/research/api/runs",
            headers=key,
            json={**admission, "model": "unsupported"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/research/api/exports",
            headers=key,
            json={
                "run_id": "test-1",
                "scope": "whole_run",
                "packaging": "zip",
                "formats": ["html"],
            },
        ).status_code
        == 422
    )
    for query in ("wait_ms=-1", "wait_ms=1001", "wait_ms=1&wait_ms=2", "wait_ms=soon"):
        response = client.get("/research/api/runs/test-1/events?" + query)
        assert response.status_code == 422
        assert response.headers["Cache-Control"] == "private, no-store"
    assert len(requests) == request_count
