"""Run against the disposable schema-16 database in the storage probe job."""

import asyncio
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from agent.experimental.artifact_authority import (
    ArtifactAuthority,
    ArtifactLifecycleError,
)
from agent.experimental.migration_runner import migrate
from agent.experimental.portal_presentation import PortalPresentationDraft
from agent.experimental.portal_schema import PORTAL_PRESENTATION_V1
from agent.experimental.source_store import StorageConflictError


async def _schema_missing(authority):
    try:
        await migrate(authority, PORTAL_PRESENTATION_V1, auto=False)
    except StorageConflictError:
        async with authority._transaction(read=True) as conn:
            assert await (
                await conn.execute(
                    "SELECT to_regclass('research_staging.portal_presentations') AS relation"
                )
            ).fetchone() == {"relation": None}
    else:
        raise AssertionError(
            "fixture needs an uninstalled portal presentation extension"
        )


async def _install(authority):
    await _schema_missing(authority)

    async def fail_after_ddl(conn):
        await PORTAL_PRESENTATION_V1.apply(conn)
        raise RuntimeError("synthetic interruption after DDL")

    try:
        await migrate(
            authority, replace(PORTAL_PRESENTATION_V1, apply=fail_after_ddl), auto=True
        )
    except RuntimeError as exc:
        assert str(exc) == "synthetic interruption after DDL"
    await _schema_missing(authority)

    assert sorted(
        await asyncio.gather(
            migrate(authority, PORTAL_PRESENTATION_V1, auto=True),
            migrate(ArtifactAuthority(), PORTAL_PRESENTATION_V1, auto=True),
        )
    ) == [False, True]
    assert not await migrate(authority, PORTAL_PRESENTATION_V1, auto=True)
    assert not await migrate(authority, PORTAL_PRESENTATION_V1, auto=False)


async def _expect_lifecycle(authority, scope, research, status):
    try:
        await authority.read_portal_presentation(scope, research)
    except ArtifactLifecycleError as exc:
        assert exc.status_code == status
    else:
        raise AssertionError("closed portal root remained readable")


async def main():
    authority = ArtifactAuthority()
    scope, foreign = uuid4(), uuid4()
    await authority.ensure_scope(scope)
    await authority.ensure_scope(foreign)
    manifest = b'{"revision_id":"fixture","coverage":1}'
    artifacts = {
        layer: (f"fixture-{layer}", layer.encode())
        for layer in ("summary", "analysis", "dossier")
    }
    legacy_ids = (uuid4(), uuid4(), uuid4())
    legacy = await authority.commit(scope, *legacy_ids, manifest, artifacts)
    await _install(authority)

    # An older writer and reader still use the schema-16 artifact contract.
    assert await authority.read_run(scope, legacy.run_id) == legacy
    assert await authority.read_portal_presentation(scope, legacy.research_id) is None

    draft = PortalPresentationDraft(
        profile="ask",
        objective="Repeated question",
        admitted_at=datetime.now(UTC) - timedelta(seconds=1),
        verification="citation_validated",
        answer_markdown="Accepted [1]\n",
        copy_markdown="Accepted [1]\n\n[1]: <https://example.test/>\n",
        sources=(
            {
                "url": "https://example.test/",
                "title": "Fixture",
                "snapshot_id": "source",
                "availability": "retained",
            },
        ),
        citations=(
            {
                "index": 1,
                "source_index": 1,
                "url": "https://example.test/",
                "snapshot_id": "source",
            },
        ),
    )
    evidence = {"source": (b"Original evidence\n", "text/markdown")}
    first = (uuid4(), uuid4(), uuid4())
    second = (uuid4(), uuid4(), uuid4())
    os.environ.pop("PORTAL_RESEARCH_RETENTION_DAYS", None)
    await authority.commit(
        scope, *first, manifest, artifacts, evidence=evidence, presentation=draft
    )
    os.environ["PORTAL_RESEARCH_RETENTION_DAYS"] = "7"
    await authority.commit(
        scope, *second, manifest, artifacts, evidence=evidence, presentation=draft
    )
    async with authority.execution_lock(scope, first[0]):
        await authority.commit(
            scope, *first, manifest, artifacts, evidence=evidence, presentation=draft
        )
    rejected = (uuid4(), uuid4(), uuid4())
    try:
        await authority.commit(
            scope, *rejected, manifest, artifacts, presentation=draft
        )
    except ValueError:
        assert await authority.find_run(scope, rejected[1]) is None
    else:
        raise AssertionError("publication accepted missing evidence")
    changed = draft.model_copy(update={"answer_markdown": "Reformatted answer"})
    try:
        await authority.commit(
            scope, *first, manifest, artifacts, evidence=evidence, presentation=changed
        )
    except StorageConflictError:
        pass
    else:
        raise AssertionError("publication altered an immutable presentation")

    restarted = ArtifactAuthority()
    presentation = await restarted.read_portal_presentation(scope, first[0])
    assert presentation is not None
    assert presentation.answer_markdown == draft.answer_markdown
    assert presentation.copy_markdown == draft.copy_markdown
    retained_lifetime = await restarted.retention(scope, first[0])
    assert presentation.expires_at == datetime.fromisoformat(
        retained_lifetime["expires_at"]
    )
    assert (
        timedelta(days=29)
        < presentation.expires_at - presentation.completed_at
        < timedelta(days=31)
    )
    assert (
        await restarted.read_evidence(scope, first[0], "source") == evidence["source"]
    )
    history = await restarted.list_portal_retained(scope, limit=5, offset=0)
    assert [row["run_id"] for row in history] == [second[1], first[1], legacy.run_id]
    assert history[0]["profile"] == "ask" and history[2]["profile"] is None
    assert not await restarted.list_portal_retained(foreign, limit=5, offset=0)
    await _expect_lifecycle(restarted, foreign, first[0], 404)

    async with authority._transaction() as conn:
        await conn.execute(
            "UPDATE research_staging.portal_presentations SET digest=repeat('0',64) "
            "WHERE scope_id=%s AND research_id=%s",
            (scope, first[0]),
        )
    try:
        await restarted.read_portal_presentation(scope, first[0])
    except StorageConflictError:
        pass
    else:
        raise AssertionError("presentation accepted an integrity mismatch")

    # The pre-extension tombstone statement also deletes the new receipt.
    async with authority._transaction() as conn:
        await conn.execute(
            "UPDATE research_staging.research_artifact_sets SET deleted=true,manifest=NULL "
            "WHERE scope_id=%s AND research_id=%s",
            (scope, first[0]),
        )
        assert (
            await (
                await conn.execute(
                    "SELECT 1 FROM research_staging.portal_presentations WHERE scope_id=%s AND research_id=%s",
                    (scope, first[0]),
                )
            ).fetchone()
            is None
        )
    await _expect_lifecycle(restarted, scope, first[0], 410)
    assert (
        await restarted.read_evidence(scope, second[0], "source") == evidence["source"]
    )

    async with authority._transaction() as conn:
        await conn.execute(
            "UPDATE research_staging.research_artifact_sets SET expires_at=now()-interval '1 second' "
            "WHERE scope_id=%s AND research_id=%s",
            (scope, second[0]),
        )
    await _expect_lifecycle(restarted, scope, second[0], 410)
    assert [
        row["run_id"]
        for row in await restarted.list_portal_retained(scope, limit=5, offset=0)
    ] == [legacy.run_id]
    await restarted.expire_portal_presentations()
    assert (await restarted.retention(scope, second[0]))["deleted"]

    fenced = (uuid4(), uuid4(), uuid4())
    async with authority.execution_lock(scope, fenced[0]):
        deleting = asyncio.create_task(authority.delete(scope, fenced[0]))
    await deleting
    async with authority.execution_lock(scope, fenced[0]):
        try:
            await authority.commit(
                scope,
                *fenced,
                manifest,
                artifacts,
                evidence=evidence,
                presentation=draft,
            )
        except StorageConflictError:
            pass
        else:
            raise AssertionError("publication crossed a committed deletion fence")
    await _expect_lifecycle(restarted, scope, fenced[0], 410)
    print(
        "Portal presentation migration, compatibility, publication and expiry verified."
    )


if __name__ == "__main__":
    asyncio.run(main())
