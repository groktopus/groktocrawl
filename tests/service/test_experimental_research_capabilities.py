"""The experimental capability adapter advertises only implemented behavior."""

from agent.routes.experimental_research import (
    capability_document,
    router,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_capabilities_are_hidden_by_default(monkeypatch) -> None:
    monkeypatch.delenv("FEATURE_EXPERIMENTAL_RESEARCH", raising=False)
    response = _client().get("/experimental/research/v1/capabilities")
    assert response.status_code == 404


def test_capabilities_report_contract_only_stage(monkeypatch) -> None:
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH", "true")
    response = _client().get("/experimental/research/v1/capabilities")
    assert response.status_code == 200
    payload = response.json()
    assert payload == capability_document()
    assert payload["implementation_stage"] == "contract_and_golden_traces"
    assert payload["recovery_mode"] == "not_advertised"
    assert payload["operations"]["runs"]["available"] is False


def test_capabilities_advertise_fixture_run_adapter_only_when_enabled(
    monkeypatch,
) -> None:
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH", "true")
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_RUNS", "true")
    payload = _client().get("/experimental/research/v1/capabilities").json()
    assert payload["implementation_stage"] == "fixture_run_adapter"
    assert payload["recovery_mode"] == "process_local"
    assert payload["operations"]["runs"]["available"] is True
    assert payload["operations"]["sessions"]["available"] is True
    assert payload["operations"]["sessions"]["mode"] == "live_research_evidence"


def test_capabilities_advertise_valkey_fenced_recovery_when_enabled(
    monkeypatch,
) -> None:
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH", "true")
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_RUNS", "true")
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_DURABLE", "true")
    payload = _client().get("/experimental/research/v1/capabilities").json()
    assert payload["implementation_stage"] == "durable_fixture_run_adapter"
    assert payload["recovery_mode"] == "valkey_fenced"


def test_capabilities_advertise_postgres_artifact_authority(monkeypatch) -> None:
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH", "true")
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_RUNS", "true")
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_DURABLE", "true")
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_POSTGRES_ARTIFACTS", "true")
    payload = _client().get("/experimental/research/v1/capabilities").json()
    assert payload["implementation_stage"] == "postgres_artifact_authority_live_adapter"
    assert payload["recovery_mode"] == "postgres_artifacts_valkey_fenced"


def test_retained_capabilities_distinguish_fixture_creation_from_reads(monkeypatch):
    for flag in (
        "EXPERIMENTAL_RESEARCH",
        "EXPERIMENTAL_RESEARCH_RUNS",
        "EXPERIMENTAL_RESEARCH_DURABLE",
        "EXPERIMENTAL_RESEARCH_POSTGRES_ARTIFACTS",
    ):
        monkeypatch.setenv("FEATURE_" + flag, "true")
    monkeypatch.delenv("FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS", raising=False)
    payload = _client().get("/experimental/research/v1/capabilities").json()
    assert payload["live_research_available"] is True
    assert payload["implementation_stage"] == "postgres_artifact_authority_live_adapter"
    assert payload["operations"]["workspace"]["available"] is True
    assert payload["operations"]["artifacts"]["available"] is True
    runs = payload["operations"]["runs"]
    assert runs["available"] is True
    assert runs["create_available"] is True
    assert runs["creation_reason"] is None
    assert runs["execution_mode"] == "live"
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS", "true")
    enabled = _client().get("/experimental/research/v1/capabilities").json()
    assert enabled["operations"]["runs"]["create_available"] is True
    assert enabled["operations"]["runs"]["creation_reason"] is None
    assert enabled["live_research_available"] is False
    # The fixture opt-in cannot bypass the existing route/readability gate.
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_RUNS", "false")
    disabled = _client().get("/experimental/research/v1/capabilities").json()
    assert disabled["operations"]["runs"]["create_available"] is False


def test_portal_admissions_cannot_fall_back_to_process_local_fixtures(monkeypatch):
    from agent.routes import experimental_research

    for flag in (
        "EXPERIMENTAL_RESEARCH",
        "EXPERIMENTAL_RESEARCH_RUNS",
        "EXPERIMENTAL_RESEARCH_FIXTURE_RUNS",
        "PORTAL_RETAINED_RESEARCH_OWNERS",
    ):
        monkeypatch.setenv(f"FEATURE_{flag}", "true")
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_DURABLE", "false")
    monkeypatch.setattr(
        experimental_research,
        "portal_scope",
        lambda _request: "portal-owner:v1:fixture",
    )
    prefix = "/experimental/research/v1"
    with _client() as client:
        for profile in (None, "ask", "deep"):
            response = client.post(
                prefix + "/runs",
                json={
                    "objective": "Portal fixture isolation check",
                    "profile": profile,
                },
                headers={"Idempotency-Key": f"portal-fixture-disabled-{profile}"},
            )
            assert response.status_code == 503
            assert (
                response.json()["detail"]
                == "Portal research requires durable execution"
            )
        monkeypatch.setattr(
            experimental_research, "portal_scope", lambda _request: None
        )
        response = client.post(
            prefix + "/runs",
            json={"objective": "Legacy explicit development fixture"},
            headers={"Idempotency-Key": "legacy-fixture-still-available"},
        )
        assert response.status_code == 202
