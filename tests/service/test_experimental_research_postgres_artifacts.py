"""PostgreSQL-authority route projection and reconciliation contracts."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import os
import runpy
import sys
import types
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from agent.experimental.artifact_authority import (
    ArtifactAuthority,
    ArtifactLifecycleError,
    RetainedArtifactSet,
)
from agent.experimental.durable_research import DurableResearchLedger
from agent.experimental.portal_presentation import PortalPresentation
from agent.experimental.source_store import StorageConflictError
from agent.routes import experimental_research as experimental
from fastapi import FastAPI
from redis import Redis


class FakeAuthority:
    def __init__(self) -> None:
        self.values: dict[tuple[UUID, UUID], RetainedArtifactSet] = {}
        self.deleted: set[tuple[UUID, UUID]] = set()
        self.identities = {}
        self.knowledge = {}
        self.evidence = {}
        self.presentations = {}
        self.locks = {}
        self.commits = 0
        self.deletions = 0

    @asynccontextmanager
    async def execution_lock(self, scope: UUID, research: UUID):
        lock = self.locks.setdefault((scope, research), asyncio.Lock())
        async with lock:
            yield

    async def read_portal_presentation(self, scope: UUID, research: UUID):
        return self.presentations.get((scope, research))

    async def list_retained(self, scope, *, limit=100, offset=0):
        return [
            {
                "research_id": value.research_id,
                "run_id": value.run_id,
                "artifact_set_id": value.artifact_set_id,
                "set_digest": value.set_digest,
                "expires_at": datetime.fromisoformat("2026-11-01T00:00:00+00:00"),
            }
            for value in sorted(
                self.values.values(), key=lambda value: str(value.run_id)
            )
            if value.scope_id == scope
            and (scope, value.research_id) not in self.deleted
        ][offset : offset + limit]

    async def lookup(self, scope, *, run=None, artifact_set=None, artifact_id=None):
        for (owner, research), (run_id, set_id) in self.identities.items():
            if (
                owner == scope
                and (run_id == run or set_id == artifact_set)
                and (owner, research) in self.deleted
            ):
                raise ArtifactLifecycleError(410)
        for value in self.values.values():
            if value.scope_id == scope and (
                value.run_id == run
                or value.artifact_set_id == artifact_set
                or any(item.artifact_id == artifact_id for item in value.artifacts)
            ):
                return await self.read(scope, value.research_id)
        raise ArtifactLifecycleError(404)

    async def retention(self, scope, research):
        if (scope, research) not in self.values and (
            scope,
            research,
        ) not in self.deleted:
            raise ArtifactLifecycleError(404)
        return {
            "deleted": (scope, research) in self.deleted,
            "live": True,
            "expires_at": "2026-11-01T00:00:00+00:00",
        }

    async def read_knowledge(self, scope, research):
        return self.knowledge[(scope, research)]

    async def read_evidence(self, scope, research, snapshot):
        if (scope, research) in self.deleted or snapshot not in self.evidence.get(
            (scope, research), {}
        ):
            raise ArtifactLifecycleError(
                410 if (scope, research) in self.deleted else 404
            )
        return self.evidence[(scope, research)][snapshot]

    async def ensure_evidence_schema(self):
        return None

    async def ensure_scope(self, scope: UUID) -> None:
        return None

    async def commit(
        self,
        scope: UUID,
        research: UUID,
        run: UUID,
        artifact_set: UUID,
        manifest: bytes,
        artifacts: dict[str, tuple[str, bytes]],
        evidence=None,
        knowledge=None,
        captures=None,
        presentation=None,
    ) -> RetainedArtifactSet:
        self.commits += 1
        manifest_digest, retained, set_digest, _ = ArtifactAuthority._validate(
            manifest,
            artifacts,
            ask=presentation is not None and presentation.profile == "ask",
        )
        candidate = RetainedArtifactSet(
            scope,
            research,
            run,
            artifact_set,
            manifest,
            manifest_digest,
            set_digest,
            retained,
        )
        if (scope, research) in self.deleted:
            raise StorageConflictError("artifact set replay changed")
        prior = self.values.get((scope, research))
        if prior is not None and prior != candidate:
            raise StorageConflictError("artifact set replay changed")
        self.identities[(scope, research)] = (run, artifact_set)
        self.knowledge[(scope, research)] = knowledge
        self.evidence[(scope, research)] = evidence or {}
        self.values[(scope, research)] = candidate
        if presentation is not None:
            now = datetime.now(UTC)
            self.presentations[(scope, research)] = PortalPresentation(
                **presentation.model_dump(),
                schema_version="portal-research-result/1",
                run_id=run,
                research_id=research,
                completed_at=now,
                expires_at=now + timedelta(days=30),
            )
        return candidate

    async def read(self, scope: UUID, research: UUID) -> RetainedArtifactSet:
        if (scope, research) in self.deleted:
            raise ArtifactLifecycleError(410)
        try:
            return self.values[(scope, research)]
        except KeyError as exc:
            raise StorageConflictError("artifact set unavailable") from exc

    async def find_run(self, scope: UUID, run: UUID) -> RetainedArtifactSet | None:
        return next(
            (
                value
                for value in self.values.values()
                if value.scope_id == scope and value.run_id == run
            ),
            None,
        )

    async def delete(self, scope: UUID, research: UUID) -> None:
        self.deletions += 1
        self.deleted.add((scope, research))
        self.knowledge.pop((scope, research), None)
        self.evidence.pop((scope, research), None)
        self.values.pop((scope, research), None)


@pytest.fixture
def authority_app(monkeypatch: pytest.MonkeyPatch):
    url = os.environ.get("DURABLE_RESEARCH_REDIS_URL") or os.environ.get("VALKEY_URL")
    if url is None:
        raise RuntimeError("DURABLE_RESEARCH_REDIS_URL or VALKEY_URL is required")
    # Keep the caller's supported database and isolate each test by namespace.
    # Worker indexes are unbounded; mapping them onto database numbers exceeds
    # Valkey's default database count and broad FLUSHDB would erase other tests.
    namespace = f"groktocrawl:test:authority:{uuid4()}"
    redis = Redis.from_url(url, decode_responses=True)
    created_ledgers: list[DurableResearchLedger] = []

    def namespaced_ledger_factory(redis_url: str, **options) -> DurableResearchLedger:
        ledger = DurableResearchLedger(
            redis_url, namespace=namespace + (":portal" if options else "")
        )
        created_ledgers.append(ledger)
        return ledger

    monkeypatch.setattr(
        experimental, "DurableResearchLedger", namespaced_ledger_factory
    )
    for name in (
        "EXPERIMENTAL_RESEARCH",
        "EXPERIMENTAL_RESEARCH_RUNS",
        "EXPERIMENTAL_RESEARCH_FIXTURE_RUNS",
        "EXPERIMENTAL_RESEARCH_DURABLE",
        "EXPERIMENTAL_RESEARCH_POSTGRES_ARTIFACTS",
    ):
        monkeypatch.setenv(f"FEATURE_{name}", "true")
    experimental._RUNS.clear()
    experimental._IDEMPOTENCY.clear()
    experimental._DURABLE_LEDGERS.clear()
    experimental._ARTIFACT_AUTHORITIES.clear()
    authority = FakeAuthority()
    experimental._ARTIFACT_AUTHORITIES["fixture-postgres"] = authority  # type: ignore[assignment]
    app = FastAPI()
    app.state.valkey_url = url
    app.state.research_durable_namespace = namespace
    app.state.research_postgres_dsn = "fixture-postgres"
    app.include_router(experimental.router)
    try:
        yield app, authority, url
    finally:
        prefix = f"{namespace}:"
        for key in redis.scan_iter(match=f"{prefix}*"):
            if isinstance(key, bytes):
                key = key.decode("utf-8")
            if key.startswith(prefix):
                redis.delete(key)
        for ledger in created_ledgers:
            ledger.redis.close()
        experimental._DURABLE_LEDGERS.pop(url, None)
        experimental._DURABLE_LEDGERS.pop(f"portal:{url}", None)
        redis.close()


async def _wait(client: httpx.AsyncClient, url: str) -> dict:
    for _ in range(200):
        response = await client.get(url)
        if response.json()["state"] in {"completed", "failed", "cancelled"}:
            return response.json()
        await asyncio.sleep(0.01)
    raise AssertionError("run did not finish")


@pytest.mark.asyncio
async def test_valkey_has_pointers_and_postgres_recovers_exact_bytes(
    authority_app,
) -> None:
    app, authority, url = authority_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "postgres-authority"},
            json={"objective": "Retain exact artifacts"},
        )
        status = await _wait(client, created.json()["status_url"])
        raw = DurableResearchLedger(
            url, namespace=app.state.research_durable_namespace
        ).redis.get(
            DurableResearchLedger(
                url, namespace=app.state.research_durable_namespace
            )._run_key(status["run_id"])
        )
        terminal = json.loads(raw)["terminal_payload"]
        assert "artifact_authority" in terminal
        assert "manifest" not in terminal
        assert "body_b64" not in json.dumps(terminal)
        assert "summary" not in terminal["result"]
        assert all(
            "summary" not in (event.get("result") or {}) for event in terminal["events"]
        )

        original = await client.get(status["result"]["artifacts"]["summary"])
        experimental._RUNS.clear()
        recovered = await client.get(status["result"]["artifacts"]["summary"])
        assert recovered.content == original.content
        assert authority.commits == 1


@pytest.mark.asyncio
async def test_postgres_commit_reconciles_after_valkey_interruption(
    authority_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, authority, url = authority_app
    original = DurableResearchLedger.commit_result
    interrupted = True

    def interrupt_once(self, *args, **kwargs):
        nonlocal interrupted
        if interrupted:
            interrupted = False
            raise RuntimeError("simulated projection interruption")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(DurableResearchLedger, "commit_result", interrupt_once)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "interrupted-projection"},
            json={"objective": "Reconcile committed artifacts"},
        )
        task = experimental._RUNS[created.json()["run_id"]].task
        assert task is not None
        await task
        # A committed PG root is neither failed nor rerun when the Valkey
        # projection is interrupted. Recovery projects that exact root.
        assert experimental._RUNS[created.json()["run_id"]].state == "running"
        ledger = DurableResearchLedger(
            url, namespace=app.state.research_durable_namespace
        )
        ledger.redis.delete(ledger._lease_key(created.json()["run_id"]))
        experimental._RUNS.clear()
        await client.get(created.json()["status_url"])
        status = await _wait(client, created.json()["status_url"])
        assert status["state"] == "completed"
        assert authority.commits == 1
        assert len(authority.values) == 1


@pytest.mark.asyncio
async def test_deletion_reaches_postgres_before_valkey(authority_app) -> None:
    app, authority, _ = authority_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "delete-authority"},
            json={"objective": "Delete retained artifacts"},
        )
        status = await _wait(client, created.json()["status_url"])
        deleted = await client.delete(
            f"/experimental/research/v1/research/{status['research_id']}"
        )
        assert deleted.status_code == 202
        assert authority.deletions == 1
        experimental._RUNS.clear()
        assert (await client.get(created.json()["status_url"])).status_code == 410


@pytest.mark.asyncio
async def test_recovered_bytes_match_http_sse_cli_and_mcp(
    authority_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One recovered authority set remains identical on every W6 client surface."""
    app, _, _ = authority_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "recovered-client-parity"},
            json={"objective": "Preserve one result across every client"},
        )
        original_status = await _wait(client, created.json()["status_url"])
        summary_url = original_status["result"]["artifacts"]["summary"]
        original_bytes = (await client.get(summary_url)).content

        # Simulate loss of all process-local route state. Subsequent reads must
        # reconstruct the result from Valkey pointers and PostgreSQL bytes.
        experimental._RUNS.clear()
        recovered_status = (await client.get(created.json()["status_url"])).json()
        manifest = (await client.get(recovered_status["result"]["manifest_url"])).json()
        recovered_bytes = (await client.get(summary_url)).content
        events = await client.get(created.json()["events_url"])

        assert recovered_bytes == original_bytes
        assert (
            manifest["artifact_set_id"] == recovered_status["result"]["artifact_set_id"]
        )
        assert "event: done" in events.text
        assert recovered_status["result"]["artifact_set_id"] in events.text

        summary_id = summary_url.rsplit("/", 1)[-1]

        cli_path = Path("/app/w6-fixtures/groktocrawl")
        if not cli_path.is_file():
            cli_path = Path(__file__).resolve().parents[2] / "groktocrawl"
        cli_ns = runpy.run_path(str(cli_path))
        cli_client = cli_ns["Client"](server="http://test")
        cli_response = httpx.Response(200, content=recovered_bytes)
        monkeypatch.setitem(
            sys.modules,
            "requests",
            types.SimpleNamespace(get=lambda *args, **kwargs: cli_response),
        )
        assert (
            cli_client.experimental_research_artifact_bytes(summary_id)
            == original_bytes
        )

        module_path = (
            Path(__file__).resolve().parents[2] / "mcp-svc/groktocrawl_client.py"
        )
        spec = importlib.util.spec_from_file_location(
            "recovered_mcp_client", module_path
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        mcp_client = module.GroktocrawlClient(base_url="http://test")
        mcp_client._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )
        mcp_artifact = await mcp_client.experimental_research_artifact(summary_id)
        await mcp_client.close()
        assert base64.b64decode(mcp_artifact["content_base64"]) == original_bytes

        foreign = await client.get(
            created.json()["status_url"], headers={"Authorization": "Bearer foreign"}
        )
        assert foreign.status_code == 404
        deleted = await client.delete(
            f"/experimental/research/v1/research/{recovered_status['research_id']}"
        )
        assert deleted.status_code == 202
        experimental._RUNS.clear()
        assert (await client.get(summary_url)).status_code == 410
        assert (await client.get(created.json()["events_url"])).status_code == 410


@pytest.mark.asyncio
async def test_workspace_recovers_cited_evidence_without_process_memory(authority_app):
    app, _, _ = authority_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = (
            await client.post(
                "/experimental/research/v1/runs",
                headers={"Idempotency-Key": "workspace-restart"},
                json={"objective": "Retain citations"},
            )
        ).json()
        status = await _wait(client, created["status_url"])
        selected_url = "/experimental/research/v1/workspace/" + status["run_id"]
        before = (await client.get(selected_url)).json()
        assert before["evidence"]
        cite = before["evidence"][0]
        original = (await client.get(cite["url"])).json()
        experimental._RUNS.clear()
        after = (await client.get(selected_url)).json()
        assert after["revision"] == before["revision"]
        assert after["evidence"] == before["evidence"]
        assert after["evidence_recovery"] == "postgres_artifact_authority"
        recovered = (await client.get(cite["url"])).json()
        assert recovered == original
        await client.delete(
            "/experimental/research/v1/research/" + status["research_id"]
        )
        experimental._RUNS.clear()
        assert (await client.get(cite["url"])).status_code == 410


@pytest.mark.asyncio
async def test_postgres_workspace_outlives_ledger_and_deletes_durably(
    authority_app, monkeypatch
):
    app, authority, _ = authority_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        admitted = (
            await client.post(
                "/experimental/research/v1/runs",
                headers={"Idempotency-Key": "catalog-lifetime"},
                json={"objective": "Independent artifact retention"},
            )
        ).json()
        status = await _wait(client, admitted["status_url"])
        run_id = status["run_id"]
        monkeypatch.delenv("FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS")
        record = experimental._RUNS[run_id]
        record.durable_ledger.redis.delete(record.durable_ledger._run_key(run_id))
        experimental._RUNS.clear()
        listing = (await client.get("/experimental/research/v1/workspace")).json()
        assert any(item["run_id"] == run_id for item in listing["items"])
        selected = (
            await client.get("/experimental/research/v1/workspace/" + run_id)
        ).json()
        assert selected["lifetime"]["authority"] == "postgres_artifact_authority"
        cite = selected["evidence"][0]
        assert (await client.get(cite["url"])).status_code == 200
        assert (
            await client.get(status["result"]["artifacts"]["summary"])
        ).status_code == 200
        response = await client.post(
            "/experimental/research/v1/workspace/" + run_id + "/actions",
            json={"action": "delete", "expected_revision": selected["revision"]},
        )
        assert response.status_code == 200
        assert authority.deletions == 1
        experimental._RUNS.clear()
        assert (
            await client.get("/experimental/research/v1/workspace/" + run_id)
        ).status_code == 410
        assert (await client.get(cite["url"])).status_code == 410
        assert (await client.get("/experimental/research/v1/workspace")).json()[
            "items"
        ] == []


@pytest.mark.asyncio
async def test_pending_postgres_root_delete_fences_late_fixture_result(
    authority_app, monkeypatch
):
    app, authority, _ = authority_app
    release = asyncio.Event()
    original = experimental.example_journey

    class DelayedJourney:
        def __init__(self, **options):
            self.journey = original(**options)

        async def run(self):
            await release.wait()
            return await self.journey.run()

    monkeypatch.setattr(experimental, "example_journey", DelayedJourney)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        admitted = (
            await client.post(
                "/experimental/research/v1/runs",
                headers={"Idempotency-Key": "pending-delete"},
                json={"objective": "Do not retain late bytes"},
            )
        ).json()
        await asyncio.sleep(0)
        record = experimental._RUNS[admitted["run_id"]]
        assert record.state in {"accepted", "running"}
        response = await client.delete(
            "/experimental/research/v1/research/" + record.research_id
        )
        assert response.status_code == 202
        release.set()
        await record.task
        assert record.state == "cancelled"
        assert authority.commits == 0
        assert authority.evidence == {}
        assert (
            await client.get("/experimental/research/v1/workspace/" + record.run_id)
        ).status_code == 410


@pytest.mark.asyncio
async def test_failed_root_without_committed_authority_expires(
    authority_app, monkeypatch
):
    app, authority, _ = authority_app

    class FailedJourney:
        def __init__(self, **_):
            pass

        async def run(self):
            raise RuntimeError("Synthetic fixture failure before publication")

    monkeypatch.setattr(experimental, "example_journey", FailedJourney)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        admitted = (
            await client.post(
                "/experimental/research/v1/runs",
                headers={"Idempotency-Key": "failed-expired-root"},
                json={"objective": "No artifact commit"},
            )
        ).json()
        status = await _wait(client, admitted["status_url"])
        assert status["state"] == "failed"
        record = experimental._RUNS[admitted["run_id"]]
        assert authority.commits == 0
        record.durable_ledger.redis.delete(
            record.durable_ledger._run_key(record.run_id)
        )
        response = await client.get(
            "/experimental/research/v1/workspace/" + record.run_id
        )
        assert response.status_code == 410
        assert (await client.get("/experimental/research/v1/workspace")).json()[
            "items"
        ] == []


@pytest.mark.asyncio
async def test_postgres_catalog_paging_and_foreign_scope(authority_app):
    app, _, _ = authority_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        admitted_ids = set()
        for i in range(3):
            admitted = (
                await client.post(
                    "/experimental/research/v1/runs",
                    headers={"Idempotency-Key": f"catalog-page-{i}"},
                    json={"objective": f"Catalog page fixture {i}"},
                )
            ).json()
            await _wait(client, admitted["status_url"])
            admitted_ids.add(admitted["run_id"])
        observed = set()
        offset = 0
        while True:
            page = (
                await client.get(
                    "/experimental/research/v1/workspace",
                    params={"limit": 1, "offset": offset},
                )
            ).json()
            assert len(page["items"]) == 1
            observed.add(page["items"][0]["run_id"])
            if page["next_offset"] is None:
                break
            offset = page["next_offset"]
        assert observed == admitted_ids
        foreign = await client.get(
            "/experimental/research/v1/workspace",
            headers={"Authorization": "Bearer foreign-fixture"},
        )
        assert foreign.json()["items"] == []


@pytest.mark.asyncio
async def test_portal_presentation_reopens_after_ledger_expiry(
    authority_app, monkeypatch
):
    from datetime import UTC, timedelta

    from agent.experimental.portal_presentation import PortalPresentation

    app, authority, _ = authority_app

    @app.middleware("http")
    async def portal_fixture(request, call_next):
        request.state.retained_research_owner = (
            "portal-fixture:" + request.headers["owner"]
        )
        return await call_next(request)

    # A compatible worker can finish a prior completed/queued owner admission
    # made before portal profiles became mandatory on fresh requests.
    objective = "Retained exact answer"
    legacy_payload = experimental.CreateResearchRunRequest(objective=objective)
    digest = sha256(
        legacy_payload.model_dump_json(
            exclude={"source_scope", "preserve_html"}
        ).encode()
    ).hexdigest()
    legacy = DurableResearchLedger(
        app.state.valkey_url, namespace=app.state.research_durable_namespace
    )
    try:
        legacy.admit(
            "portal-fixture:one",
            "portal-fixture",
            digest,
            payload={
                "objective": objective,
                "research_id": str(uuid4()),
                "execution_mode": "fixture",
            },
        )
    finally:
        legacy.redis.close()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"owner": "one"},
    ) as client:
        prefix = "/experimental/research/v1"
        admitted = (
            await client.post(
                prefix + "/runs",
                headers={"Idempotency-Key": "portal-fixture"},
                json={"objective": "Retained exact answer"},
            )
        ).json()
        await _wait(client, admitted["status_url"])
        detailed = prefix + "/workspace/" + admitted["run_id"]
        default = (await client.get(detailed)).json()
        assert default["presentation"] is None
        record = experimental._RUNS[admitted["run_id"]]
        scope = experimental._scope_uuid(record.scope_id)
        research = UUID(record.research_id)
        retained = authority.values[(scope, research)]
        completed = datetime.now(UTC)
        result = PortalPresentation(
            schema_version="portal-research-result/1",
            run_id=retained.run_id,
            research_id=research,
            profile="ask",
            objective=record.objective,
            admitted_at=completed - timedelta(seconds=1),
            completed_at=completed,
            expires_at=completed + timedelta(days=30),
            verification="citation_validated",
            answer_markdown="Accepted exact UTF-8 ✓\n",
            copy_markdown="Accepted exact UTF-8 ✓\n",
            sources=(),
            citations=(),
        )

        async def read_presentation(owner, root):
            assert (owner, root) == (scope, research)
            return result

        async def list_presentations(owner, *, limit, offset):
            rows = await authority.list_retained(owner, limit=limit, offset=offset)
            return [
                {
                    **row,
                    "profile": result.profile,
                    "admitted_at": result.admitted_at,
                    "committed_at": result.completed_at,
                    "expires_at": result.expires_at,
                }
                for row in rows
            ]

        monkeypatch.setattr(
            authority, "read_portal_presentation", read_presentation, raising=False
        )
        monkeypatch.setattr(
            authority, "list_portal_retained", list_presentations, raising=False
        )
        monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_PRESENTATION", "true")
        assert (await client.get(prefix + "/workspace")).status_code == 503
        app.state.portal_presentation_ready = True

        record.durable_ledger.redis.delete(
            record.durable_ledger._run_key(record.run_id)
        )
        experimental._RUNS.clear()
        assert (await client.get(detailed)).json()["presentation"] == result.model_dump(
            mode="json"
        )
        listing = (await client.get(prefix + "/workspace")).json()
        assert listing["items"][0]["profile"] == "ask"
        assert listing["items"][0]["admitted_at"]
        assert (await client.get(detailed, headers={"owner": "two"})).status_code == 404
        assert (
            await client.get(prefix + "/workspace", headers={"owner": "two"})
        ).json()["items"] == []
        assert (
            await client.delete(prefix + "/research/" + str(research))
        ).status_code == 202
        assert (await client.get(detailed)).status_code == 410


@pytest.mark.asyncio
async def test_portal_reopen_reconciles_committed_ask_without_running_it_again(
    authority_app, monkeypatch
):
    from agent.experimental.durable_research import DurableResearchError

    app, authority, url = authority_app
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS", "false")
    for flag in (
        "PORTAL_RETAINED_RESEARCH_OWNERS",
        "PORTAL_RETAINED_RESEARCH_PRESENTATION",
        "PORTAL_RETAINED_RESEARCH_ASK",
    ):
        monkeypatch.setenv(f"FEATURE_{flag}", "true")
    app.state.portal_presentation_ready = True
    app.state.searxng_url = "http://isolated-search"
    app.state.scraper_url = "http://isolated-capture"
    app.state.llm_base_url = "http://isolated-model"
    app.state.llm_model = "fixture-model"

    @app.middleware("http")
    async def controlled_owner(request, call_next):
        request.state.retained_research_owner = "portal-owner:v1:service-test"
        return await call_next(request)

    executions = 0
    allow_completion = asyncio.Event()
    running = asyncio.Event()
    source = "https://example.test/source"

    async def fixture_ask(admitted, _app, _recorder, progress):
        nonlocal executions
        executions += 1
        assert admitted.payload["profile"] == "ask"
        await progress("sources_pending", 1)
        running.set()
        await allow_completion.wait()
        return {
            "answer": "Accepted result [1].",
            "sources": [{"url": source, "title": "Recorded title"}],
            "citations": [{"index": 1, "url": source}],
            "source_contents": {source: "Original source.\n"},
            "source_acquired_at": {source: "2026-12-18T00:00:00+00:00"},
            "evidence_coverage": {
                "acquisition": {
                    "candidates": 2,
                    "captured": 1,
                    "unconfirmed": 1,
                    "skipped": 0,
                }
            },
            "evidence_outcome": "citation_validated",
        }

    monkeypatch.setattr(experimental, "execute_ask", fixture_ask)
    checkpoint = DurableResearchLedger.checkpoint
    interrupted = False

    def interrupt_after_storage(self, *args, **kwargs):
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            assert authority.commits == 1
            raise DurableResearchError("fixture loss of terminal ledger projection")
        return checkpoint(self, *args, **kwargs)

    monkeypatch.setattr(DurableResearchLedger, "checkpoint", interrupt_after_storage)
    root = "/experimental/research/v1"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        started = await client.post(
            f"{root}/runs",
            headers={"Idempotency-Key": "commit-interruption"},
            json={"objective": "Retain once", "profile": "ask"},
        )
        assert started.status_code == 202, started.text
        run = started.json()
        await asyncio.wait_for(running.wait(), timeout=2)
        replay = await client.get(run["events_url"])
        assert replay.status_code == 200 and "sources_pending" in replay.text
        assert "event: done" not in replay.text
        assert (await client.get(run["status_url"])).json()["state"] == "running"
        assert executions == 1
        task = experimental._RUNS[run["run_id"]].task
        assert task is not None
        allow_completion.set()
        await asyncio.wait_for(task, timeout=2)
        assert interrupted
        experimental._RUNS.clear()
        fixture_ledger = DurableResearchLedger(
            url, namespace=app.state.research_durable_namespace + ":portal"
        )
        try:
            fixture_ledger.redis.delete(fixture_ledger._lease_key(run["run_id"]))
            assert fixture_ledger.get(run["run_id"]).state == "running"
            reopened = await client.get(f"{root}/workspace/{run['run_id']}")
            assert reopened.status_code == 200, reopened.text
            result = reopened.json()["presentation"]
            assert result["answer_markdown"] == "Accepted result [1]."
            assert result["evidence_coverage"]["acquisition"]["unconfirmed"] == 1
            assert result["copy_markdown"].endswith(f"[1]: <{source}>")
            assert fixture_ledger.get(run["run_id"]).state == "completed"
            assert executions == authority.commits == 1
        finally:
            fixture_ledger.redis.close()
