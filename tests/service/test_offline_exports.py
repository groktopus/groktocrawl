"""Cross-boundary contracts for offline preservation and authenticated retrieval."""

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from agent import auth
from agent.experimental.export_jobs import Exports
from agent.outputs.artifacts import PrivateDownload
from agent.outputs.offline import Snapshot, build_bundle
from agent.routes import offline_exports
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.service.test_cli import _cli_ns


@pytest.mark.asyncio
async def test_preservation_uses_same_response_only(monkeypatch):
    from scraper import fetch_tiers as tiers

    markup = "<html><article>" + "A retained sentence. " * 20 + "</article></html>"
    monkeypatch.setattr(tiers, "html_to_markdown", lambda _: "Extracted content. " * 20)
    reply = SimpleNamespace(
        status_code=200,
        headers={"content-type": "text/html"},
        text=markup,
        url="https://example.org/resolved",
    )
    client = SimpleNamespace(get=AsyncMock(return_value=reply))
    url = "https://example.org/page"
    baseline = await tiers.fetch_via_content_negotiation(url, client)
    captured = {}
    token = tiers.preservation.set(captured)
    try:
        selected = await tiers.fetch_via_content_negotiation(url, client)
        assert client.get.await_count == 2
        assert baseline == selected
        assert captured == {
            "html": markup,
            "markdown": selected["markdown"],
            "final_url": reply.url,
        }
        assert "html" not in selected
        captured.clear()
        reply.text = markup * 2000
        await tiers.fetch_via_content_negotiation(url, client)
        assert not captured
    finally:
        tiers.preservation.reset(token)


def test_cli_download_verifies_and_publishes_atomically(monkeypatch, tmp_path):
    import requests

    identity = str(uuid4())
    data = build_bundle([Snapshot("one", "https://example.org", None, "Evidence")])
    dest = tmp_path / "archive.zip"
    client = _cli_ns["Client"](server="http://test")
    status = {
        "delivery": "available",
        "size": len(data),
        "digest": hashlib.sha256(data).hexdigest(),
    }
    monkeypatch.setattr(client, "_request", lambda *args: status)
    monkeypatch.setenv("GROKTOCRAWL_API_KEY", "fixture")

    def respond(*args, **kwargs):
        assert not kwargs["allow_redirects"] and kwargs["stream"]
        response = requests.Response()
        response.status_code = 200
        response._content = data
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests, "get", respond)
    client.save_export(identity, str(dest))
    assert dest.read_bytes() == data
    with pytest.raises(FileExistsError):
        client.save_export(identity, str(dest))
    status["digest"] = "0" * 64
    with pytest.raises(SystemExit):
        client.save_export(identity, str(tmp_path / "corrupt.zip"))
    assert list(tmp_path.iterdir()) == [dest]


def test_private_route_requires_auth_and_live_scope(tmp_path, monkeypatch):
    for flag in (
        "EXPERIMENTAL_RESEARCH",
        "EXPERIMENTAL_RESEARCH_RUNS",
        "EXPERIMENTAL_RESEARCH_DURABLE",
        "EXPERIMENTAL_RESEARCH_POSTGRES_ARTIFACTS",
    ):
        monkeypatch.setenv("FEATURE_" + flag, "true")
    app = FastAPI()
    app.include_router(offline_exports.router)
    target = PrivateDownload("test", tmp_path / "artifacts", 1024)
    app.state.output_service = SimpleNamespace(artifact_destination=target)
    app.state.research_postgres_dsn = "fixture"
    identity = uuid4()
    ref = target.store(identity, b"fixture")
    row = {
        "export_id": identity,
        "digest": ref.digest,
        "delivery": "available",
        "size": ref.size,
    }
    lookup = AsyncMock(return_value=row)
    monkeypatch.setattr(Exports, "status", lookup)
    monkeypatch.setattr(auth, "API_KEY", "fixture")
    path = f"/experimental/research/v1/exports/{identity}/download"
    client = TestClient(app)
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    headers = {"Authorization": "Bearer fixture"}
    assert client.get(path, headers=headers).status_code == 403
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    assert client.get(path).status_code == 403
    lookup.assert_not_called()
    rejected = client.post(
        "/experimental/research/v1/exports",
        json={"run_id": str(uuid4())},
        headers={
            **headers,
            "Idempotency-Key": "reject",
            "X-GroktoCrawl-Output-Destinations": "lightrag",
        },
    )
    assert rejected.status_code == 422 and "ZIP" in rejected.text
    response = client.get(path, headers=headers)
    assert response.content == b"fixture"
    assert response.headers["cache-control"] == "private, no-store"
    lookup.side_effect = offline_exports.UnavailableError()
    assert client.get(path, headers=headers).status_code == 404


def test_whole_run_api_is_independently_gated_and_exposes_partial_download(
    monkeypatch, tmp_path
):
    from agent.outputs.offline import WHOLE_RUN_WRITER

    for flag in (
        "EXPERIMENTAL_RESEARCH",
        "EXPERIMENTAL_RESEARCH_RUNS",
        "EXPERIMENTAL_RESEARCH_DURABLE",
        "EXPERIMENTAL_RESEARCH_POSTGRES_ARTIFACTS",
    ):
        monkeypatch.setenv(f"FEATURE_{flag}", "true")
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "API_KEY", "fixture")
    app = FastAPI()
    app.include_router(offline_exports.router)
    target = PrivateDownload("fixture", tmp_path / "whole-run", 4096)
    app.state.output_service = SimpleNamespace(artifact_destination=target)
    app.state.research_postgres_dsn = "fixture"
    app.state.portal_presentation_ready = True
    export_id, job_id, run_id = uuid4(), uuid4(), uuid4()
    store = Mock()
    store.create_job.return_value = False
    app.state.job_store = store
    exported = target.store(export_id, b"retained archive")
    admit = AsyncMock(return_value=(export_id, job_id, False))
    selection = (
        '{"formats":["html","markdown"],"snapshots":[],"writer":"offline/whole-run/1"}'
    )
    row = {
        "export_id": export_id,
        "run_id": run_id,
        "selection": selection,
        "generation": "ready",
        "delivery": "available",
        "expires_at": None,
        "omissions": [{"snapshot_id": None, "omissions": ["no retained evidence"]}],
        "failure": None,
        "size": exported.size,
        "digest": exported.digest,
    }
    monkeypatch.setattr(Exports, "admit", admit)
    monkeypatch.setattr(Exports, "status", AsyncMock(return_value=row))
    client = TestClient(
        app,
        headers={
            "Authorization": "Bearer fixture",
            "Idempotency-Key": "whole-run-review",
        },
    )
    path = "/experimental/research/v1/exports"
    wanted = {"run_id": str(run_id), "scope": "whole_run", "packaging": "zip"}
    assert client.post(path, json=wanted).status_code == 404
    admit.assert_not_called()
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_WHOLE_RUN_EXPORTS", "true")
    assert (
        client.post(path, json={**wanted, "snapshots": ["partial"]}).status_code == 422
    )
    assert (
        client.post(path, json={**wanted, "webhook": "https://unused.test"}).status_code
        == 422
    )
    response = client.post(path, json=wanted)
    assert response.status_code == 202
    import json

    assert json.loads(admit.call_args.args[2])["writer"] == WHOLE_RUN_WRITER
    store.create_job.assert_not_called()
    status_url = response.json()["status_url"]
    available = client.get(status_url)
    assert available.json()["completeness"] == "partial"
    assert available.json()["scope"] == "whole_run"
    assert available.headers["cache-control"] == "private, no-store"
    download = client.get(status_url + "/download")
    assert download.content == b"retained archive"
    assert download.headers["x-groktocrawl-archive-completeness"] == "partial"
    assert f"research-{export_id}.zip" in download.headers["content-disposition"]
    admit.return_value = (export_id, job_id, True)
    assert client.post(status_url + "/retry", json={}).status_code == 202
    assert admit.call_args.kwargs == {"retry": True}
    assert store.create_job.call_args.args[1]["version"] == 2
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_WHOLE_RUN_EXPORTS", "false")
    assert client.get(status_url + "/download").status_code == 404


@pytest.mark.asyncio
async def test_whole_run_does_not_write_when_root_is_deleted_during_assembly(
    monkeypatch,
):
    import json
    from contextlib import asynccontextmanager

    from agent.experimental.export_jobs import UnavailableError
    from agent.outputs.offline import WHOLE_RUN_WRITER

    exports = Exports("unused-fixture")
    destination = SimpleNamespace(revision="fixture", store=Mock())
    selection = json.dumps({"writer": WHOLE_RUN_WRITER, "formats": ["markdown"]})
    phases = []

    @asynccontextmanager
    async def transaction(*, read=False):
        phases.append(("read" if read else "write", "begin"))
        try:
            yield object()
        finally:
            phases.append(("read" if read else "write", "end"))

    async def lookup(*_args, lock=False):
        if lock:
            raise UnavailableError("root was deleted during compression")
        return {"selection": selection, "generation": "pending"}

    def compress(*_args):
        assert phases == [("read", "begin"), ("read", "end")]
        phases.append(("compress", "end"))
        return b"prepared archive", []

    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_WHOLE_RUN_EXPORTS", "true")
    monkeypatch.setattr(exports, "_transaction", transaction)
    monkeypatch.setattr(exports, "_lookup", lookup)
    monkeypatch.setattr(exports, "_presentation", AsyncMock(return_value=object()))
    monkeypatch.setattr(exports, "_sources", AsyncMock(return_value=[]))
    monkeypatch.setattr(exports, "_build", compress)
    with pytest.raises(UnavailableError, match="root was deleted"):
        await exports.generate(uuid4(), uuid4(), destination)
    assert phases[-2:] == [("write", "begin"), ("write", "end")]
    destination.store.assert_not_called()
