"""Bundled research defaults, scoped stops and private archive authorization."""

import asyncio
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from agent import auth
from agent.experimental import offline_startup, portal_startup
from agent.experimental.artifact_authority import _CORE_TABLES
from agent.experimental.export_jobs import Exports, process_export
from agent.outputs.service import OutputService
from agent.portal_owner import retained_owner_middleware
from agent.routes import experimental_research as research
from agent.routes import offline_exports as exports
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from psycopg import OperationalError

from common.portal_owner import (
    BROWSER_SUBJECT_HEADER,
    OWNER_TOKEN_HEADER,
    SUBJECT_HEADER,
)
from common.research_config import research_enabled

PREFIX = "/experimental/research/v1"


@pytest.fixture
def app(monkeypatch):
    # Compose exec inherits the empty entrypoint sentinel, unlike uvicorn.
    monkeypatch.setenv("GROKTOCRAWL_MIGRATIONS", "verify")
    monkeypatch.setenv("GROKTOCRAWL_BUNDLED_RESEARCH", "1")
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    api = FastAPI()
    api.state.research_core_ready = True
    api.state.research_postgres_dsn = "fixture"
    api.state.portal_presentation_ready = True
    api.state.offline_ready = True
    api.state.searxng_url = "http://search.test"
    api.state.scraper_url = "http://scraper.test"
    api.state.llm_base_url = "http://model.test"
    api.state.llm_model = "fixture"
    api.state.output_service = OutputService(
        "redis://localhost/0", "{}", bundled_archive=True
    )
    api.include_router(research.router)
    api.include_router(exports.router)
    return api


def test_bundled_routes_require_proof_of_owner(app):
    with TestClient(app) as client:
        for route in (
            "/capabilities",
            "/workspace",
            f"/runs/{uuid4()}",
            f"/exports/{uuid4()}/download",
        ):
            response = client.get(
                PREFIX + route, headers={"Authorization": "Bearer self-selected"}
            )
            assert response.status_code == 403


@pytest.mark.parametrize("api_key", ["", "agent-caller-key"])
@pytest.mark.parametrize("subject_header", [BROWSER_SUBJECT_HEADER, SUBJECT_HEADER])
def test_bundled_owner_grant_runs_through_general_auth(
    app, monkeypatch, tmp_path, api_key, subject_header
):
    token = "owner-credential-exposed-only-to-portal"
    secret = tmp_path / "owner-token"
    secret.write_text(token, encoding="utf-8")
    monkeypatch.setenv("PORTAL_RESEARCH_OWNER_TOKEN_FILE", str(secret))
    monkeypatch.setattr(auth, "AUTH_ENABLED", bool(api_key))
    monkeypatch.setattr(auth, "API_KEY", api_key)
    monkeypatch.setattr(Exports, "ensure_offline", AsyncMock())
    monkeypatch.setattr(research, "_durable_ledger", lambda *_, **__: Mock())
    secure = FastAPI()
    secure.middleware("http")(retained_owner_middleware)
    secure.include_router(research.router, dependencies=[Depends(auth.verify_api_key)])
    secure.state = app.state
    with TestClient(secure) as client:
        url = PREFIX + "/capabilities"
        headers = {subject_header: "a" * 64, OWNER_TOKEN_HEADER: token}
        if api_key:
            assert client.get(url, headers=headers).status_code == 403
            headers["Authorization"] = f"Bearer {api_key}"
        response = client.get(url, headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        assert response.json()["operations"]["runs"]["profiles"]["ask"]["available"]
        assert client.get(url, headers={subject_header: "a" * 64}).status_code == 403
        if api_key:
            native = client.get(url, headers={"Authorization": f"Bearer {api_key}"})
            assert native.status_code == 200
            assert "profiles" not in native.json()["operations"]["runs"]


@pytest.mark.asyncio
async def test_missing_bundled_fixture_model_is_reported_without_generation(
    app, monkeypatch
):
    app.state.llm_base_url = "http://llm-svc:8011/v1"
    lookup = AsyncMock(side_effect=socket.gaierror("fixture DNS name not present"))
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    issue = await research._bundled_admission_problem(app)
    assert issue and issue[0] == "providers_unconfigured"
    assert "LLM_BASE_URL" in issue[1]
    lookup.assert_awaited_once_with("llm-svc", 8011)
    app.state.llm_base_url = "http://operator-gateway.test/v1?tenant=local"
    assert await research._bundled_admission_problem(app) is None
    lookup.assert_awaited_once()


@pytest.mark.parametrize(
    "setting,value,ask,deep,stream,whole_run",
    [
        (None, None, True, True, True, True),
        ("FEATURE_EXPERIMENTAL_RESEARCH_DURABLE", " true ", True, True, True, True),
        ("FEATURE_EXPERIMENTAL_RESEARCH_DURABLE", "False", False, False, False, True),
        (
            "FEATURE_EXPERIMENTAL_RESEARCH_POSTGRES_ARTIFACTS",
            "invalid",
            False,
            False,
            False,
            True,
        ),
        (
            "FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS",
            "true",
            False,
            False,
            False,
            True,
        ),
        ("FEATURE_PORTAL_RETAINED_RESEARCH", "false", False, False, False, True),
        ("FEATURE_PORTAL_RETAINED_RESEARCH_ASK_STREAM", "0", True, True, False, True),
        ("GROKTOCRAWL_STOP_RESEARCH_ASK", "1", False, True, False, True),
        ("GROKTOCRAWL_STOP_RESEARCH_DEEP", "", True, False, True, True),
        ("GROKTOCRAWL_STOP_RESEARCH_EXPORTS", "1", True, True, True, False),
    ],
)
def test_bundled_capabilities_respect_operation_stops(
    app, monkeypatch, setting, value, ask, deep, stream, whole_run
):
    if setting:
        monkeypatch.setenv(setting, value)
    monkeypatch.setattr(research, "portal_scope", lambda _: "portal-owner:v1:fixture")
    monkeypatch.setattr(exports, "portal_scope", research.portal_scope)
    monkeypatch.setattr(Exports, "ensure_offline", AsyncMock())
    ledger = Mock()
    monkeypatch.setattr(research, "_durable_ledger", lambda *_, **__: ledger)
    with TestClient(app) as client:
        operations = client.get(PREFIX + "/capabilities").json()["operations"]
        assert operations["workspace"]["available"] is True
        assert operations["runs"]["profiles"]["ask"]["available"] is ask
        assert operations["runs"]["profiles"]["ask"]["direct_stream"] is stream
        assert operations["runs"]["profiles"]["deep"]["available"] is deep
        assert (
            "whole_run" in operations["offline_exports"].get("scopes", [])
        ) is whole_run
    assert not research_enabled("experimental_research_fixture_runs")


@pytest.mark.parametrize(
    "setting,profile",
    [
        ("GROKTOCRAWL_STOP_RESEARCH", "ask"),
        ("GROKTOCRAWL_STOP_RESEARCH_ASK", "ask"),
        ("GROKTOCRAWL_STOP_RESEARCH_DEEP", "deep"),
        ("FEATURE_PORTAL_RETAINED_RESEARCH", "deep"),
    ],
)
def test_bundled_stops_block_ledger_admission(app, monkeypatch, setting, profile):
    monkeypatch.setenv(
        setting, "true" if not setting.startswith("FEATURE_") else "false"
    )
    monkeypatch.setattr(research, "portal_scope", lambda _: "portal-owner:v1:fixture")
    ledger = Mock()
    ledger.read_admission.return_value = None
    monkeypatch.setattr(research, "_durable_ledger", lambda *_, **__: ledger)
    monkeypatch.setattr(
        research,
        "_artifact_authority",
        lambda _: SimpleNamespace(ensure_evidence_schema=AsyncMock()),
    )
    with TestClient(app) as client:
        response = client.post(
            PREFIX + "/runs",
            headers={"Idempotency-Key": "paused-work"},
            json={"objective": "an intentionally disabled request", "profile": profile},
        )
        assert response.status_code == 503
    ledger.admit.assert_not_called()


@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.asyncio
async def test_bundled_core_verification_is_read_only(app, monkeypatch, verified):
    verify = AsyncMock(side_effect=None if verified else OSError("redacted"))
    monkeypatch.setattr(
        portal_startup.ArtifactAuthority, "ensure_evidence_schema", verify
    )
    await portal_startup.start_bundled_research(app)
    assert app.state.research_core_ready is verified
    verify.assert_awaited_once_with(verify_runtime=True)
    assert "redacted" not in app.state.research_core_detail


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        (None, "verified"),
        ("missing_table", "schema 16"),
        ("missing_publication_column", "schema 16"),
        ("missing_write_grant", "runtime grants"),
    ],
)
@pytest.mark.asyncio
async def test_bundled_core_checks_restored_tables_and_grants(
    app, monkeypatch, damage, expected
):
    rows = {
        name: {
            "relname": name,
            "relkind": "r",
            "relpersistence": "p",
            "can_use_schema": True,
            "can_select": True,
            "can_insert": True,
            "can_update": True,
            "can_delete": True,
            "columns": list(columns),
        }
        for name, (columns, _) in _CORE_TABLES.items()
    }
    if damage == "missing_table":
        del rows["research_artifact_evidence"]
    elif damage == "missing_publication_column":
        rows["research_artifact_sets"]["columns"].remove("knowledge")
    elif damage == "missing_write_grant":
        rows["research_artifact_evidence"]["can_insert"] = False
    conn = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                SimpleNamespace(fetchall=AsyncMock(return_value=[{"version": 16}])),
                SimpleNamespace(fetchall=AsyncMock(return_value=list(rows.values()))),
            ]
        )
    )

    @asynccontextmanager
    async def transaction(self, *, read=False):
        assert read
        yield conn

    monkeypatch.setattr(portal_startup.ArtifactAuthority, "_transaction", transaction)
    await portal_startup.start_bundled_research(app)
    assert app.state.research_core_ready is (damage is None)
    assert expected in app.state.research_core_detail
    assert conn.execute.await_count == 2
    assert all(
        call.args[0].lstrip().startswith("SELECT")
        for call in conn.execute.await_args_list
    )


@pytest.mark.asyncio
async def test_bundled_core_db_connection_failure_has_sanitized_remediation(
    app, monkeypatch
):
    monkeypatch.setattr(
        portal_startup.ArtifactAuthority,
        "ensure_evidence_schema",
        AsyncMock(side_effect=OperationalError("private connection descriptor")),
    )
    await portal_startup.start_bundled_research(app)
    assert not app.state.research_core_ready
    assert "credentials" in app.state.research_core_detail
    assert "private connection descriptor" not in app.state.research_core_detail


def test_bundled_agent_survives_an_invalid_optional_output_destination(monkeypatch):
    from agent import app as application

    monkeypatch.setenv("GROKTOCRAWL_BUNDLED_RESEARCH", "1")
    monkeypatch.setenv("GROKTOCRAWL_OUTPUTS_JSON", "invalid-json-operator-config")
    api = application.create_app()
    assert api.state.output_service is None
    assert "GROKTOCRAWL_OUTPUTS_JSON" in api.state.offline_detail
    assert "invalid-json-operator-config" not in api.state.offline_detail


def test_workspace_storage_failure_returns_sanitized_503(app, monkeypatch):
    monkeypatch.setattr(research, "portal_scope", lambda _: "portal-owner:v1:fixture")
    monkeypatch.setattr(
        research,
        "_durable_read_records",
        Mock(side_effect=OperationalError("private DSN")),
    )
    with TestClient(app) as client:
        response = client.get(PREFIX + "/workspace")
        assert response.status_code == 503
        assert (
            response.json()["detail"] == "Research storage is temporarily unavailable"
        )


def test_bundled_private_storage_preserves_explicit_destinations(tmp_path):
    output = OutputService("redis://localhost/0", "{}", bundled_archive=True)
    assert output.artifact_destination is not None
    assert str(output.artifact_destination.directory) == "/var/lib/groktocrawl/archives"
    assert output.artifact_destination.quota_bytes == 512 * 1024 * 1024
    explicit = OutputService(
        "redis://localhost/0",
        '{"artifact_destination":{"name":"review","type":"private_download",'
        f'"directory":"{tmp_path!s}"}}}}',
        bundled_archive=True,
    )
    assert explicit.artifact_destination is not None
    assert explicit.artifact_destination.directory == tmp_path
    disabled = OutputService(
        "redis://localhost/0", '{"artifact_destination":null}', bundled_archive=True
    )
    assert disabled.artifact_destination is None


@pytest.mark.asyncio
async def test_private_archive_storage_failure_blocks_migration(app, monkeypatch):
    app.state.task_tracker = SimpleNamespace(shutdown_event=object())
    target = Mock()
    target.verify_directory.side_effect = OSError("no space left on device")
    migrate = AsyncMock()
    monkeypatch.setattr(offline_startup, "migrate", migrate)
    await offline_startup.start_offline(app, target)
    assert not app.state.offline_ready
    migrate.assert_not_awaited()


@pytest.mark.asyncio
async def test_delegated_archive_worker_does_not_require_general_api_key(
    app, monkeypatch
):
    app.state.job_store = Mock()
    target = app.state.output_service.artifact_destination
    scope, export_id = uuid4(), uuid4()
    payload = {
        "portal_owned": True,
        "version": 2,
        "media_type": "application/zip",
        "scope": str(scope),
        "export_id": str(export_id),
        "revision": target.revision,
    }
    generate = AsyncMock()
    publish = AsyncMock()
    monkeypatch.setattr(Exports, "generate", generate)
    monkeypatch.setattr(Exports, "publish", publish)
    await process_export(app, "test", payload)
    generate.assert_awaited_once_with(scope, export_id, target, expected_whole_run=True)
    publish.assert_awaited_once_with(scope, export_id, target)
    app.state.job_store.fail_job.assert_not_called()
