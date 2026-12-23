"""Tests for agent-svc/agent/health.py — dependency health probes."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest


@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.parametrize("auth_enabled", [False, True])
async def test_health_details_require_successful_authentication(
    monkeypatch, auth_enabled
):
    from agent import app as application
    from agent import auth

    monkeypatch.setattr(application, "AUTH_ENABLED", auth_enabled)
    monkeypatch.setattr(auth, "AUTH_ENABLED", auth_enabled)
    monkeypatch.setattr(auth, "API_KEY", "health-fixture-key")
    monkeypatch.setenv("GROKTOCRAWL_REVISION", "fixture-revision")
    monkeypatch.setattr(
        application,
        "check_all",
        AsyncMock(
            return_value={
                "status": "down",
                "checks": {
                    "valkey": {"status": "down", "detail": "diagnostic-fixture"}
                },
            }
        ),
    )
    api = application.create_app()
    api.state.llm_model = "fixture-model"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://api.test"
    ) as client:
        for headers in ({}, {"Authorization": "Bearer invalid-fixture"}):
            public = await client.get("/health", headers=headers)
            assert public.status_code == 200
            assert public.headers["Cache-Control"] == "no-store"
            assert public.json()["status"] == "down"
            assert set(public.json()) == (
                {"status"} if auth_enabled else {"status", "security"}
            )
            assert "diagnostic-fixture" not in public.text
        authorized = await client.get(
            "/health", headers={"X-API-Key": "health-fixture-key"}
        )
        assert authorized.status_code == 200
        assert authorized.headers["Cache-Control"] == "no-store"
        assert ("checks" in authorized.json()) is auth_enabled
        assert ("runtime" in authorized.json()) is auth_enabled
        assert ("diagnostic-fixture" in authorized.text) is auth_enabled
        if auth_enabled:
            assert authorized.json()["runtime"] == {
                "model": "fixture-model",
                "revision": "fixture-revision",
            }


@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.parametrize("auth_enabled", [False, True])
async def test_metrics_use_route_templates_and_enforce_configured_auth(
    monkeypatch, auth_enabled
):
    from agent import app as application
    from agent import auth
    from agent.routes import browser

    from common.metrics import MetricsCollector

    monkeypatch.setattr(application, "AUTH_ENABLED", auth_enabled)
    monkeypatch.setattr(auth, "AUTH_ENABLED", auth_enabled)
    monkeypatch.setattr(auth, "API_KEY", "metrics-fixture-key")
    monkeypatch.setattr(application, "METRICS", MetricsCollector())
    monkeypatch.setattr(
        browser, "_browser_proxy", AsyncMock(return_value={"success": True})
    )
    api = application.create_app()
    api.state.browser_metrics_relay.collect = AsyncMock(return_value="")
    api.state.job_store = MagicMock()
    api.state.job_store.get_job.return_value = None

    authorized = {"Authorization": "Bearer metrics-fixture-key"} if auth_enabled else {}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://api.test"
    ) as client:
        await client.get("/v2/agent/synthetic-job-identifier", headers=authorized)
        await client.delete(
            "/v2/browser/synthetic-session-identifier", headers=authorized
        )
        await client.get("/unknown/synthetic-unmatched-identifier", headers=authorized)
        if auth_enabled:
            for headers in ({}, {"X-API-Key": "wrong-fixture"}):
                rejected = await client.get("/metrics", headers=headers)
                assert rejected.status_code == 403
                assert "http_request_duration_seconds" not in rejected.text
            api.state.browser_metrics_relay.collect.assert_not_awaited()
            api.state.job_store.list_active_jobs.assert_not_called()
        metrics = await client.get("/metrics", headers=authorized)

    assert metrics.status_code == 200
    assert 'path="/v2/agent/{job_id}"' in metrics.text
    assert 'path="/v2/browser/{session_id}"' in metrics.text
    assert 'path="<unmatched>"' in metrics.text
    assert "synthetic-" not in metrics.text


@pytest.mark.asyncio
async def test_check_valkey_ok():
    from agent.health import check_valkey

    mock_redis = MagicMock()
    with patch("redis.Redis.from_url", return_value=mock_redis):
        result = await check_valkey("redis://valkey:6379/0")

    assert result["status"] == "ok"
    assert "PING" in result["detail"]


@pytest.mark.asyncio
async def test_check_valkey_down():
    from agent.health import check_valkey

    mock_redis = MagicMock()
    mock_redis.ping.side_effect = ConnectionError("Connection refused")

    with patch("redis.Redis.from_url", return_value=mock_redis):
        result = await check_valkey("redis://valkey:6379/0")

    assert result["status"] == "down"


@pytest.mark.asyncio
async def test_check_searxng_ok():
    from agent.health import check_searxng

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "engines": [
            {"engine": "google", "results": 5},
            {"engine": "brave", "results": 3},
        ],
    }

    async def mock_get(url, params=None, headers=None):
        return mock_resp

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.get = mock_get
        mock_client_cls.return_value.__aenter__.return_value = mock_client

        result = await check_searxng("http://searxng:8080")

        assert result["status"] == "ok"


@pytest.mark.asyncio
async def test_check_searxng_error():
    from agent.health import check_searxng

    async def mock_get(url, params=None, headers=None):
        import httpx

        raise httpx.ConnectError("Connection refused")

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.get = mock_get
        mock_client_cls.return_value.__aenter__.return_value = mock_client

        result = await check_searxng("http://searxng:8080")

        assert result["status"] in ("degraded", "down")


@pytest.mark.asyncio
async def test_check_scraper_ok():
    from agent.health import check_scraper

    mock_resp = MagicMock()
    mock_resp.status_code = 200

    async def mock_get(url, **kw):
        return mock_resp

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.get = mock_get
        mock_client_cls.return_value.__aenter__.return_value = mock_client

        result = await check_scraper("http://scraper-svc:8001")

        assert result["status"] == "ok"


@pytest.mark.asyncio
async def test_check_scraper_down():
    from agent.health import check_scraper

    async def mock_get(url, **kw):
        import httpx

        raise httpx.ConnectError("Connection refused")

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.get = mock_get
        mock_client_cls.return_value.__aenter__.return_value = mock_client

        result = await check_scraper("http://scraper-svc:8001")

        assert result["status"] == "down"


@pytest.mark.asyncio
async def test_check_browser_ok():
    from agent.health import check_browser

    mock_resp = MagicMock()
    mock_resp.status_code = 200

    async def mock_get(url, **kw):
        return mock_resp

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.get = mock_get
        mock_client_cls.return_value.__aenter__.return_value = mock_client

        result = await check_browser("http://browser-svc:8012")

        assert result["status"] == "ok"


@pytest.mark.asyncio
async def test_check_browser_down():
    from agent.health import check_browser

    async def mock_get(url, **kw):
        raise ConnectionError("No route")

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.get = mock_get
        mock_client_cls.return_value.__aenter__.return_value = mock_client

        result = await check_browser("http://browser-svc:8012")

        assert result["status"] == "down"


@pytest.mark.asyncio
async def test_check_all_overall_status():
    from agent.health import check_all

    with (
        patch(
            "agent.health.check_valkey",
            return_value={"status": "ok", "latency_ms": 2.0, "detail": "ok"},
        ),
        patch(
            "agent.health.check_searxng",
            return_value={"status": "ok", "latency_ms": 100.0, "detail": "ok"},
        ),
        patch(
            "agent.health.check_scraper",
            return_value={"status": "ok", "latency_ms": 5.0, "detail": "ok"},
        ),
        patch(
            "agent.health.check_browser",
            return_value={"status": "down", "latency_ms": 0.0, "detail": "down"},
        ),
    ):
        result = await check_all()
        assert result["status"] == "down"  # browser is down
        assert result["checks"]["valkey"]["status"] == "ok"
        assert result["checks"]["browser"]["status"] == "down"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("primary", "fallback", "expected"),
    [(200, None, "ok"), (503, None, "down")]
    + [
        (404, code, status)
        for code, status in [
            (200, "ok"),
            (302, "degraded"),
            (401, "degraded"),
            (403, "degraded"),
            (404, "degraded"),
            (429, "degraded"),
            (500, "down"),
            (503, "down"),
        ]
    ],
)
async def test_searxng_fallback_statuses(primary, fallback, expected):
    from agent.health import check_searxng

    responses = [httpx.Response(primary)]
    if fallback is not None:
        responses.append(httpx.Response(fallback))
    client = AsyncMock()
    client.get.side_effect = responses
    with patch("agent.health.httpx.AsyncClient") as factory:
        factory.return_value.__aenter__.return_value = client
        result = await check_searxng("http://search:8080/")

    assert result["status"] == expected
    urls = [call.args[0] for call in client.get.await_args_list]
    assert urls == ["http://search:8080/health"] + (
        ["http://search:8080/config"] if fallback is not None else []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
async def test_searxng_connection_failures(fallback, error):
    from agent.health import check_searxng

    client = AsyncMock()
    client.get.side_effect = ([httpx.Response(404)] if fallback else []) + [
        error("unavailable")
    ]
    with patch("agent.health.httpx.AsyncClient") as factory:
        factory.return_value.__aenter__.return_value = client
        result = await check_searxng("http://search:8080")
    assert result["status"] == "down"


@pytest.mark.asyncio
async def test_browser_process_pressure_propagates_to_aggregate():
    from agent.health import check_all

    async def mock_get(url, **kwargs):
        assert url.endswith("/health")
        response = MagicMock()
        response.status_code = 503 if "browser-svc" in url else 200
        return response

    with (
        patch("httpx.AsyncClient") as client_class,
        patch("agent.health.check_valkey", return_value={"status": "ok"}),
    ):
        client = AsyncMock()
        client.get = mock_get
        client_class.return_value.__aenter__.return_value = client
        # Keep unrelated scraper root probe out of this contract.
        with patch("agent.health.check_scraper", return_value={"status": "ok"}):
            result = await check_all()
    assert result["status"] == "degraded"
    assert result["checks"]["browser"]["status"] == "degraded"
    assert result["checks"]["browser"]["detail"] == "Browser returned HTTP 503"
