"""Exercise portal controls against a disposable, populated authority clone."""

import asyncio
import hashlib
import json
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
from agent import auth
from agent.experimental.artifact_authority import ArtifactAuthority
from agent.experimental.durable_research import (
    DurableResearchLedger,
    OutcomeUnknownError,
)
from agent.experimental.export_jobs import Exports
from agent.experimental.migration_runner import migrate
from agent.experimental.portal_presentation import PortalPresentationDraft
from agent.experimental.portal_schema import PORTAL_PRESENTATION_V1
from agent.outputs.artifacts import PrivateDownload
from agent.outputs.offline import WHOLE_RUN_WRITER
from agent.portal_owner import retained_owner_middleware
from agent.routes import experimental_research as research
from agent.routes import offline_exports
from fastapi import Depends, FastAPI

NAMESPACE = "groktocrawl:portal-research:v1"
SUBJECT = "rehearsal-owner"
OWNER = "portal-owner:v1:" + hashlib.sha256(SUBJECT.encode()).hexdigest()
SCOPE = research._scope_uuid(OWNER)
PREFIX = "/experimental/research/v1"
SOURCE_VALKEY = "redis://research-valkey:6379/13"
RESTORE_VALKEY = "redis://research-valkey:6379/12"
RESTORE_DB = "research_portal_rollback_restore"
FEATURES = (
    "EXPERIMENTAL_RESEARCH",
    "EXPERIMENTAL_RESEARCH_RUNS",
    "EXPERIMENTAL_RESEARCH_DURABLE",
    "EXPERIMENTAL_RESEARCH_POSTGRES_ARTIFACTS",
    "PORTAL_RETAINED_RESEARCH_OWNERS",
    "PORTAL_RETAINED_RESEARCH_PRESENTATION",
    "PORTAL_RETAINED_RESEARCH_WHOLE_RUN_EXPORTS",
    "PORTAL_RETAINED_RESEARCH_ASK",
    "PORTAL_RETAINED_RESEARCH_DEEP",
)


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _admit(ledger: DurableResearchLedger, run: UUID, root: UUID) -> None:
    ledger.admit(
        OWNER,
        str(run),
        _digest(run.bytes),
        run_id=str(run),
        payload={
            "research_id": str(root),
            "execution_mode": "live",
            "profile": "deep",
            "objective": "Synthetic restore fixture",
        },
    )


async def seed(authority: ArtifactAuthority, exports: Exports, target: PrivateDownload):
    run, root, artifact_set = uuid4(), uuid4(), uuid4()
    await authority.ensure_scope(SCOPE)
    retained = await authority.commit(
        SCOPE,
        root,
        run,
        artifact_set,
        json.dumps(
            {
                "artifact_set_id": str(artifact_set),
                "research_id": str(root),
                "revision_id": "synthetic-portal-revision",
                "coverage": "insufficient",
            }
        ).encode(),
        {
            layer: (f"{layer}-{root}", b"Synthetic retained report.")
            for layer in ("summary", "analysis", "dossier")
        },
        presentation=PortalPresentationDraft(
            profile="deep",
            objective="Synthetic restore fixture",
            admitted_at=datetime.now(UTC) - timedelta(seconds=1),
            verification="source_reviewed",
            answer_markdown="Synthetic retained answer.\n",
            copy_markdown="Synthetic retained answer.\n",
            sources=(),
            citations=(),
        ),
    )
    receipt = await authority.read_portal_presentation(SCOPE, root)
    assert receipt is not None
    selection = json.dumps(
        {
            "formats": ["markdown"],
            "snapshots": [],
            "writer": WHOLE_RUN_WRITER,
        },
        sort_keys=True,
    )
    export, _, _ = await exports.admit(
        SCOPE, run, selection, target.revision, "fixture", None
    )
    await exports.generate(SCOPE, export, target)
    await exports.publish(SCOPE, export, target)
    published = await exports.status(SCOPE, export, target.revision)

    deleted_run, deleted_root = uuid4(), uuid4()
    await authority.delete(SCOPE, deleted_root)
    ledger = DurableResearchLedger(SOURCE_VALKEY, namespace=NAMESPACE)
    _admit(ledger, run, root)
    owner = ledger.claim(str(run), "committed-fixture")
    ledger.commit_result(
        str(run),
        "committed-fixture",
        owner.owner_generation,
        retained.set_digest,
        terminal_payload={
            "research_id": str(root),
            "artifact_authority": {
                "set_digest": retained.set_digest,
            },
        },
    )
    _admit(ledger, deleted_run, deleted_root)
    ledger.delete(str(deleted_run), terminal_payload={"deleted": True})

    interrupted = uuid4()
    _admit(ledger, interrupted, uuid4())
    owner = ledger.claim(str(interrupted), "interrupted-fixture")
    ledger.step(
        str(interrupted),
        "interrupted-fixture",
        owner.owner_generation,
        "synthetic-dispatch",
        _digest(b"fixture input"),
    )

    return {
        "schema_version": "portal-rollback-fixture/1",
        "ledger": ledger.export_snapshot(),
        "completed_run": str(run),
        "interrupted_run": str(interrupted),
        "deleted_run": str(deleted_run),
        "deleted_root": str(deleted_root),
        "export_id": str(export),
        "copy_digest": _digest(receipt.copy_markdown.encode()),
        "zip_digest": published["digest"],
        "expires_at": receipt.expires_at.isoformat(),
    }


async def _check_controls(
    target: PrivateDownload, fixture: dict, ledger: DurableResearchLedger
):
    app = FastAPI()
    app.middleware("http")(retained_owner_middleware)
    authenticated = [Depends(auth.verify_api_key)]
    app.include_router(research.router, dependencies=authenticated)
    app.include_router(offline_exports.router, dependencies=authenticated)
    api_key = secrets.token_urlsafe()
    auth.AUTH_ENABLED = True
    auth.API_KEY = api_key
    app.state.valkey_url = RESTORE_VALKEY
    app.state.research_postgres_dsn = "connect_timeout=10"
    app.state.llm_model = "unreachable-test-provider"
    app.state.searxng_url = "http://search.unreachable.invalid"
    app.state.scraper_url = "http://scraper.unreachable.invalid"
    app.state.llm_base_url = "http://model.unreachable.invalid/v1"
    app.state.portal_presentation_ready = True
    app.state.offline_ready = True
    app.state.output_service = SimpleNamespace(artifact_destination=target)
    started = []

    async def unexpected_worker(record):
        started.append(record.run_id)

    research._execute_run = unexpected_worker
    with TemporaryDirectory(prefix="portal-owner-fixture-") as directory:
        path = Path(directory) / "token"
        token = secrets.token_urlsafe()
        path.write_text(token, encoding="utf-8")
        path.chmod(0o600)
        os.environ["PORTAL_RESEARCH_OWNER_TOKEN_FILE"] = str(path)
        headers = {
            "Authorization": f"Bearer {api_key}",
            "X-GroktoCrawl-Portal-Subject": SUBJECT,
            "X-GroktoCrawl-Portal-Token": token,
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://fixture",
            headers=headers,
        ) as client:
            baseline = (await client.get(PREFIX + "/capabilities")).json()
            assert all(
                baseline["operations"]["runs"]["profiles"][name]["available"]
                for name in ("ask", "deep")
            )
            os.environ["FEATURE_PORTAL_RETAINED_RESEARCH_ASK"] = "false"
            quick_closed = (await client.get(PREFIX + "/capabilities")).json()
            profiles = quick_closed["operations"]["runs"]["profiles"]
            assert not profiles["ask"]["available"] and profiles["deep"]["available"]
            os.environ["FEATURE_PORTAL_RETAINED_RESEARCH_DEEP"] = "false"
            closed = (await client.get(PREFIX + "/capabilities")).json()
            assert not any(
                row["available"]
                for row in closed["operations"]["runs"]["profiles"].values()
            )
            for profile in ("ask", "deep", None):
                request = {"objective": "Closed synthetic admission"}
                if profile is not None:
                    request["profile"] = profile
                disabled = await client.post(
                    PREFIX + "/runs",
                    json=request,
                    headers={"Idempotency-Key": str(uuid4())},
                )
                assert disabled.status_code in {422, 503}, disabled.text

            index = f"{PREFIX}/workspace/{fixture['completed_run']}"
            workspace = await client.get(index)
            assert workspace.status_code == 200, workspace.text
            presentation = workspace.json()["presentation"]
            assert (
                _digest(presentation["copy_markdown"].encode())
                == fixture["copy_digest"]
            )
            assert datetime.fromisoformat(
                presentation["expires_at"]
            ) == datetime.fromisoformat(fixture["expires_at"])
            foreign = {"X-GroktoCrawl-Portal-Subject": "other-rehearsal-owner"}
            assert (await client.get(index, headers=foreign)).status_code == 404
            download = f"{PREFIX}/exports/{fixture['export_id']}/download"
            assert (await client.get(download, headers=foreign)).status_code == 404
            archived = await client.get(download)
            assert archived.status_code == 200, archived.text
            assert _digest(archived.content) == fixture["zip_digest"]
            os.environ["FEATURE_PORTAL_RETAINED_RESEARCH_WHOLE_RUN_EXPORTS"] = "false"
            closed = (await client.get(PREFIX + "/capabilities")).json()
            assert "whole_run" not in closed["operations"]["offline_exports"]["scopes"]
            assert (await client.get(download)).status_code == 404
            assert (await client.get(index)).status_code == 200
            os.environ["FEATURE_PORTAL_RETAINED_RESEARCH_OWNERS"] = "false"
            assert (await client.get(index)).status_code == 404
            assert (await client.get(download)).status_code == 404
            await asyncio.sleep(0)
            assert not started
            assert {item.run_id for item in ledger.retained()} == {
                fixture["interrupted_run"],
                fixture["deleted_run"],
            }


async def verify(
    authority: ArtifactAuthority,
    exports: Exports,
    target: PrivateDownload,
    fixture: dict,
):
    assert fixture["schema_version"] == "portal-rollback-fixture/1"
    ledger = DurableResearchLedger(RESTORE_VALKEY, namespace=NAMESPACE)
    restored = ledger.restore_snapshot(fixture["ledger"])
    interrupted = fixture["interrupted_run"]
    reclaimed = ledger.claim(interrupted, "restored-fixture")
    try:
        ledger.step(
            interrupted,
            "restored-fixture",
            reclaimed.owner_generation,
            "synthetic-dispatch",
            _digest(b"fixture input"),
        )
    except OutcomeUnknownError:
        ledger.fail(
            interrupted,
            "restored-fixture",
            reclaimed.owner_generation,
            {"error": {"code": "outcome_unknown", "retryable": False}},
        )
    else:
        raise AssertionError(
            "restored uncertain operation could have been dispatched again"
        )
    assert ledger.get(fixture["deleted_run"]).state == "deleted"
    assert (await authority.retention(SCOPE, UUID(fixture["deleted_root"])))["deleted"]
    assert ledger.get(fixture["completed_run"]).state == "completed"
    ledger.redis.delete(ledger._run_key(fixture["completed_run"]))
    await _check_controls(target, fixture, ledger)
    status = await exports.status(SCOPE, UUID(fixture["export_id"]), target.revision)
    assert status["digest"] == fixture["zip_digest"]
    return {
        "schema_version": "portal-rollback-rehearsal/1",
        "kind": "isolated_synthetic_clone",
        "restored_valkey_keys": restored,
        "copy_survived_ledger_expiry": True,
        "archive_sha256_matched": True,
        "expiry_unchanged": True,
        "deletion_preserved": True,
        "uncertain_dispatch_rejected": True,
        "profile_archive_and_owner_controls_checked": True,
        "new_worker_starts": 0,
    }


async def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"seed", "verify"}:
        raise SystemExit("usage: portal_rollback_rehearsal.py seed|verify")
    phase = sys.argv[1]
    database = "research_experiment" if phase == "seed" else RESTORE_DB
    if (
        os.environ.get("PGHOST") != "research-postgres"
        or os.environ.get("PGDATABASE") != database
        or os.environ.get("VALKEY_URL") != SOURCE_VALKEY
    ):
        raise SystemExit(
            "portal rollback rehearsal requires the disposable storage composition"
        )

    for flag in FEATURES:
        os.environ[f"FEATURE_{flag}"] = "true"
    os.environ["FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS"] = "false"
    authority, exports = ArtifactAuthority(), Exports()
    await migrate(authority, PORTAL_PRESENTATION_V1, auto=False)
    await exports.ensure_offline()
    target = PrivateDownload("portal-rollback-fixture", Path("/portal-archives"), 8192)
    result = (
        await seed(authority, exports, target)
        if phase == "seed"
        else await verify(authority, exports, target, json.load(sys.stdin))
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
