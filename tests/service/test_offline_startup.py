"""Startup isolation, retry and access contracts for ADR-0087."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from agent import auth
from agent.app import groktocrawl_error_handler
from agent.exceptions import GroktoCrawlError
from agent.experimental import offline_startup as startup
from agent.experimental.source_store import StorageConflictError
from agent.job_execution import JobExecutionCoordinator
from agent.routes import experimental_research, offline_exports
from agent.tasks import TaskTracker
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def app(monkeypatch):
    monkeypatch.delenv("GROKTOCRAWL_MIGRATIONS", raising=False)
    api = FastAPI()
    api.state.task_tracker = TaskTracker()
    api.state.research_postgres_dsn = "private-fixture"
    api.state.output_service = SimpleNamespace(artifact_destination=object())
    api.add_exception_handler(GroktoCrawlError, groktocrawl_error_handler)
    api.include_router(offline_exports.router)
    api.include_router(experimental_research.router)
    return api


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,auto", [(None, False), ("verify", False), ("auto", True)]
)
async def test_startup_mode_and_single_sweep(app, mode, auto, monkeypatch):
    if mode:
        monkeypatch.setenv("GROKTOCRAWL_MIGRATIONS", mode)
    migrate = AsyncMock(return_value=False)
    sweep = AsyncMock()
    monkeypatch.setattr(startup, "migrate", migrate)
    monkeypatch.setattr(startup, "sweep_exports", sweep)
    await startup.start_offline(app, object())
    await asyncio.sleep(0)
    assert app.state.offline_ready
    assert migrate.await_args.kwargs == {"auto": auto}
    sweep.assert_awaited_once()
    await app.state.task_tracker.shutdown()


@pytest.mark.asyncio
async def test_permanent_failure_blocks_only_private_access(app, monkeypatch, caplog):
    for flag in (
        "RESEARCH",
        "RESEARCH_RUNS",
        "RESEARCH_DURABLE",
        "RESEARCH_POSTGRES_ARTIFACTS",
    ):
        monkeypatch.setenv("FEATURE_EXPERIMENTAL_" + flag, "true")
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "API_KEY", "test")
    migrate = AsyncMock(side_effect=StorageConflictError("private-fixture"))
    monkeypatch.setattr(startup, "migrate", migrate)
    await startup.start_offline(app, object())
    assert not app.state.offline_ready
    assert "private-fixture" not in caplog.text
    base = "/experimental/research/v1"
    with TestClient(app) as client:
        path = f"{base}/exports/{uuid4()}"
        assert client.get(path).status_code == 403
        client.headers.update(
            {"Authorization": "Bearer test", "Idempotency-Key": "migration"}
        )
        for response in (
            client.get(path),
            client.get(path + "/download"),
            client.post(path + "/retry", json={}),
            client.post(base + "/exports", json={"run_id": str(uuid4())}),
            client.post(
                base + "/runs", json={"objective": "question", "preserve_html": True}
            ),
        ):
            assert response.status_code == 503, response.text
            assert response.json()["error_code"] == "OFFLINE_SCHEMA_UNAVAILABLE"
        caps = client.get(base + "/capabilities").json()
        assert caps["operations"]["offline_exports"]["available"] is False
    migrate.assert_awaited_once()
    await app.state.task_tracker.shutdown()


@pytest.mark.asyncio
async def test_retry_reconciles_uncertain_commit_and_stops(app, monkeypatch):
    migrate = AsyncMock(side_effect=[TimeoutError(), False])
    sweep = AsyncMock()
    monkeypatch.setattr(startup, "migrate", migrate)
    monkeypatch.setattr(startup.random, "uniform", lambda *_: 0.001)
    monkeypatch.setattr(startup, "sweep_exports", sweep)
    await startup.start_offline(app, object())
    assert not app.state.offline_ready
    async with asyncio.timeout(2):
        while not sweep.await_count:
            await asyncio.sleep(0.01)
    assert app.state.offline_ready and migrate.await_count == 2
    await app.state.task_tracker.shutdown()
    sweep.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_mode_and_retry_shutdown(app, monkeypatch):
    migrate = AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(startup, "migrate", migrate)
    monkeypatch.setenv("GROKTOCRAWL_MIGRATIONS", "unrecognized")
    await startup.start_offline(app, object())
    migrate.assert_not_awaited()
    assert not app.state.offline_ready
    monkeypatch.setenv("GROKTOCRAWL_MIGRATIONS", "verify")
    await startup.start_offline(app, object())
    await app.state.task_tracker.shutdown()
    migrate.assert_awaited_once()


@pytest.mark.asyncio
async def test_queued_exports_wait_without_stalling_other_jobs(app, monkeypatch):
    app.state.offline_ready = False
    app.state.output_service = None
    store = Mock()
    store.list_processing_jobs.return_value = [
        {
            "id": kind,
            "kind": kind,
            "status": "processing",
            "execution": {"version": 1, "state": "queued", "fence": 0},
        }
        for kind in ("offline_export", "agent")
    ]
    coordinator = JobExecutionCoordinator(store, app.state.task_tracker, app)
    submit = Mock()
    monkeypatch.setattr(coordinator, "_rebuild", lambda job: job["kind"])
    monkeypatch.setattr(coordinator, "submit", submit)
    await coordinator.recover_queued_jobs()
    submit.assert_called_once_with("agent", "agent")
    app.state.offline_ready = True
    store.list_processing_jobs.return_value = store.list_processing_jobs.return_value[
        :1
    ]
    await coordinator.recover_queued_jobs()
    submit.assert_called_with("offline_export", "offline_export")


@pytest.mark.asyncio
@pytest.mark.parametrize("destination", ["none", "text", "private"])
@pytest.mark.parametrize("exports_stopped", ["0", "1"])
async def test_app_preflight_is_optional_and_health_is_read_only(
    destination, monkeypatch, tmp_path, exports_stopped
):
    import json

    from agent import app as application

    from tests.service.test_output_destinations import settings

    monkeypatch.setenv("GROKTOCRAWL_STOP_RESEARCH_EXPORTS", exports_stopped)
    monkeypatch.setenv("OUTPUT_TEST_KEY", "fixture")
    monkeypatch.setenv(
        "GROKTOCRAWL_OUTPUTS_JSON",
        {
            "none": "",
            "text": settings(),
            "private": json.dumps(
                {
                    "artifact_destination": {
                        "name": "review",
                        "type": "private_download",
                        "directory": str(tmp_path / "archives"),
                    }
                }
            ),
        }[destination],
    )
    monkeypatch.setenv("DURABLE_RESEARCH_POSTGRES_DSN", "fixture")
    monkeypatch.setenv("GROKTOCRAWL_MIGRATIONS", "auto")
    monkeypatch.setattr(application, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "API_KEY", "offline-health-fixture")
    migrate = AsyncMock(side_effect=PermissionError("hidden DSN"))
    monkeypatch.setattr(startup, "migrate", migrate)
    monkeypatch.setattr(
        application, "check_all", AsyncMock(return_value={"status": "ok", "checks": {}})
    )
    api = application.create_app()
    api.state.slopsearx_provenance = None
    # Suppress unrelated network workers while running real FastAPI lifecycle hooks.
    monkeypatch.setattr(
        api.state.task_tracker, "create_background_task", lambda coro: coro.close()
    )
    async with api.router.lifespan_context(api):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://agent.test"
        ) as client:
            response = await client.get(
                "/health", headers={"X-API-Key": "offline-health-fixture"}
            )
        assert response.status_code == 200
        result = response.json()
        if destination == "private":
            migrate.assert_awaited_once()
            assert migrate.await_args.kwargs == {"auto": True}
            assert result["status"] == "degraded"
            assert "grants" in result["checks"]["offline_schema"]["detail"]
        else:
            migrate.assert_not_awaited()
            assert "offline_schema" not in result["checks"]
