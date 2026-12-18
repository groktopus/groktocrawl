"""Scoped export admission, verified generation and independent publication."""

from __future__ import annotations

import asyncio
import hashlib
import json
from io import BytesIO
from typing import Any
from uuid import UUID, uuid4
from zipfile import ZipFile

from ..outputs.artifacts import ArtifactReference, PrivateDownload
from ..outputs.offline import MAX_INPUT, MAX_SOURCES, Snapshot, build_bundle
from ..webhook import build_webhook_intent
from .offline_storage import OfflineStorage
from .source_store import StorageConflictError


class ExportConflictError(ValueError):
    pass


class UnavailableError(LookupError):
    pass


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def reference(row: dict[str, Any]) -> ArtifactReference:
    return ArtifactReference(row["export_id"], row["digest"], row["size"])


class Exports(OfflineStorage):
    async def admit(
        self,
        scope: UUID,
        run: UUID,
        selection: str,
        revision: str,
        key: str,
        webhook: str | None,
    ) -> tuple[UUID, UUID, bool]:
        key_hash = digest(key.encode())
        payload_hash = digest(
            json.dumps([str(run), selection, revision, webhook]).encode()
        )
        async with self._transaction() as conn:
            await self._check_extension(conn)
            root = await (
                await conn.execute(
                    """SELECT research_id FROM research_staging.research_artifact_sets
                WHERE scope_id=%s AND run_id=%s AND NOT deleted AND expires_at>now() FOR SHARE""",
                    (scope, run),
                )
            ).fetchone()
            if not root:
                raise UnavailableError
            research = root["research_id"]
            requested = json.loads(selection)["snapshots"]
            if requested:
                found = await (
                    await conn.execute(
                        """SELECT snapshot_id FROM research_staging.research_artifact_evidence
                    WHERE scope_id=%s AND research_id=%s AND snapshot_id=ANY(%s)""",
                        (scope, research, requested),
                    )
                ).fetchall()
                if len(found) != len(requested):
                    raise UnavailableError
            row = await (
                await conn.execute(
                    """INSERT INTO research_staging.offline_exports
                (scope_id,research_id,export_id,selection,revision,generation,delivery)
                VALUES (%s,%s,%s,%s,%s,'pending','pending')
                ON CONFLICT(scope_id,research_id,selection,revision) DO UPDATE SET selection=excluded.selection
                RETURNING export_id""",
                    (scope, research, uuid4(), selection, revision),
                )
            ).fetchone()
            assert row
            request = await (
                await conn.execute(
                    """INSERT INTO research_staging.offline_requests
                (scope_id,request_digest,export_id,payload_digest,job_id) VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT(scope_id,request_digest) DO UPDATE SET request_digest=excluded.request_digest
                RETURNING export_id,payload_digest,job_id,
                    requested_at > now() - interval '24 hours' AS within_job_window""",
                    (scope, key_hash, row["export_id"], payload_hash, uuid4()),
                )
            ).fetchone()
            if (
                not request
                or request["payload_digest"] != payload_hash
                or request["export_id"] != row["export_id"]
            ):
                raise ExportConflictError
            return row["export_id"], request["job_id"], request["within_job_window"]

    @staticmethod
    async def _lookup(
        conn: Any, scope: UUID, identity: UUID, revision: str, *, lock: bool = False
    ) -> dict[str, Any]:
        query = """SELECT e.*,s.expires_at,s.run_id FROM research_staging.offline_exports e
            JOIN research_staging.research_artifact_sets s USING(scope_id,research_id)
            WHERE e.scope_id=%s AND e.export_id=%s AND e.revision=%s
            AND NOT s.deleted AND s.expires_at>clock_timestamp()"""
        if lock:
            query += " FOR UPDATE OF e FOR SHARE OF s"
        row = await (await conn.execute(query, (scope, identity, revision))).fetchone()
        if not row:
            raise UnavailableError
        return row

    async def status(
        self, scope: UUID, identity: UUID, revision: str
    ) -> dict[str, Any]:
        async with self._transaction(read=True) as conn:
            await self._check_extension(conn)
            return await self._lookup(conn, scope, identity, revision)

    @staticmethod
    async def _sources(conn: Any, row: dict[str, Any]) -> list[Snapshot]:
        scope, research = row["scope_id"], row["research_id"]
        selection = json.loads(row["selection"])
        root = await (
            await conn.execute(
                "SELECT knowledge,knowledge_digest FROM research_staging.research_artifact_sets WHERE scope_id=%s AND research_id=%s",
                (scope, research),
            )
        ).fetchone()
        if (
            not root
            or not root["knowledge"]
            or digest(bytes(root["knowledge"])) != root["knowledge_digest"]
        ):
            raise StorageConflictError("missing verified knowledge")
        meta = {
            s["snapshot_id"]: s
            for s in json.loads(bytes(root["knowledge"]))["context"]["snapshots"]
        }
        wanted = selection["snapshots"] or sorted(meta)
        if not 1 <= len(wanted) <= MAX_SOURCES:
            raise ValueError("source count")
        result = []
        size = 0
        for snapshot in wanted:
            item = meta[snapshot]
            source = await (
                await conn.execute(
                    """SELECT e.body,e.content_digest,c.html,c.digest,c.final_url
                FROM research_staging.research_artifact_evidence e
                LEFT JOIN research_staging.offline_captures c USING(scope_id,research_id,snapshot_id)
                WHERE e.scope_id=%s AND e.research_id=%s AND e.snapshot_id=%s""",
                    (scope, research, snapshot),
                )
            ).fetchone()
            if (
                not source
                or digest(bytes(source["body"])) != source["content_digest"]
                or source["content_digest"] != item["content_digest"]
            ):
                raise StorageConflictError("invalid evidence")
            html = bytes(source["html"] or b"")
            if html and digest(html) != source["digest"]:
                raise StorageConflictError("invalid capture")
            size += len(source["body"]) + len(html)
            if size > MAX_INPUT:
                raise ValueError("evidence exceeds input budget")
            result.append(
                Snapshot(
                    snapshot,
                    item.get("canonical_url") or snapshot,
                    item.get("retrieved_at"),
                    bytes(source["body"]).decode(),
                    html.decode() or None,
                    source["final_url"],
                )
            )
        return result

    async def generate(
        self, scope: UUID, identity: UUID, target: PrivateDownload
    ) -> None:
        async with self._transaction() as conn:
            row = await self._lookup(conn, scope, identity, target.revision, lock=True)
            if row["generation"] == "ready":
                return
            sources = await self._sources(conn, row)
            formats = frozenset(json.loads(row["selection"])["formats"])
            data = await asyncio.to_thread(build_bundle, sources, formats)
            with ZipFile(BytesIO(data)) as archive:
                records = json.loads(archive.read("manifest.json"))["sources"]
            omissions = [
                {"snapshot_id": r["snapshot_id"], "omissions": r["omissions"]}
                for r in records
                if r["omissions"]
            ]
            ref = await asyncio.to_thread(target.store, identity, data)
            await self._lookup(conn, scope, identity, target.revision)
            await conn.execute(
                """UPDATE research_staging.offline_exports
                SET generation='ready',delivery='pending',size=%s,digest=%s,omissions=%s WHERE export_id=%s""",
                (ref.size, ref.digest, json.dumps(omissions), identity),
            )

    async def publish(
        self, scope: UUID, identity: UUID, target: PrivateDownload
    ) -> None:
        async with self._transaction() as conn:
            row = await self._lookup(conn, scope, identity, target.revision, lock=True)
            if row["generation"] != "ready":
                raise ExportConflictError
            await asyncio.to_thread(self._verify, target, reference(row))
            await self._lookup(conn, scope, identity, target.revision)
            await conn.execute(
                "UPDATE research_staging.offline_exports SET delivery='available',failure=NULL WHERE export_id=%s",
                (identity,),
            )

    @staticmethod
    def _verify(target: PrivateDownload, ref: ArtifactReference) -> None:
        with target.open_verified(ref):
            pass

    async def failed(self, scope: UUID, identity: UUID, reason: str) -> None:
        async with self._transaction() as conn:
            await conn.execute(
                """UPDATE research_staging.offline_exports SET
                generation=CASE WHEN generation='ready' THEN generation ELSE 'failed' END,
                delivery='failed',failure=%s WHERE scope_id=%s AND export_id=%s AND delivery!='available'""",
                (reason, scope, identity),
            )


async def process_export(app: Any, job_id: str, payload: dict[str, Any]) -> None:
    import contextlib
    import os

    from .. import auth
    from ..routes.experimental_research import _artifact_authority_enabled

    store = app.state.job_store
    callback = payload.get("webhook")
    scope, identity = UUID(payload["scope"]), UUID(payload["export_id"])
    result = {"export_id": str(identity)}
    db = Exports(
        getattr(app.state, "research_postgres_dsn", None)
        or os.environ.get("DURABLE_RESEARCH_POSTGRES_DSN", "")
    )
    try:
        if (
            payload.get("version") != 1
            or payload.get("media_type") != "application/zip"
        ):
            raise UnavailableError
        target = app.state.output_service.artifact_destination
        if (
            not auth.AUTH_ENABLED
            or not _artifact_authority_enabled()
            or not target
            or payload["media_type"] not in target.accepts
            or target.revision != payload["revision"]
        ):
            raise UnavailableError
        await db.generate(scope, identity, target)
        await db.publish(scope, identity, target)
    except Exception as exc:
        error = "Offline export unavailable. Inspect generation and delivery status."
        if isinstance(exc, ValueError) and str(exc) in {
            "no selected representation available",
            "source count",
            "archive exceeds budget",
            "evidence exceeds input budget",
            "evidence input exceeds budget",
        }:
            error = str(exc)
        with contextlib.suppress(Exception):
            await db.failed(scope, identity, error)
        intent = build_webhook_intent(
            callback, "failed", job_id, result, success=False, error=error
        )
        await asyncio.to_thread(store.fail_job, job_id, error, webhook_event=intent)
        return
    intent = build_webhook_intent(callback, "completed", job_id, result)
    await asyncio.to_thread(store.complete_job, job_id, result, webhook_event=intent)


async def collect_exports(db: Exports, target: PrivateDownload) -> None:
    """Reclaim only files in this dedicated store, after checking committed roots."""
    async with db._transaction() as conn:
        await db._check_extension(conn)
        # Acquisition ends within five minutes. Publication holds the root lock.
        stale = await (
            await conn.execute("""SELECT DISTINCT scope_id,research_id
            FROM research_staging.offline_captures WHERE snapshot_id IS NULL
            AND staged_at < now()-interval '1 hour' LIMIT 128""")
        ).fetchall()
        for row in stale:
            pair = row["scope_id"], row["research_id"]
            if await (
                await conn.execute(
                    "SELECT 1 WHERE pg_try_advisory_xact_lock(%s)", (db._key(*pair),)
                )
            ).fetchone():
                await conn.execute(
                    """DELETE FROM research_staging.offline_captures
                    WHERE scope_id=%s AND research_id=%s AND snapshot_id IS NULL
                    AND staged_at < now()-interval '1 hour'""",
                    pair,
                )
        await conn.execute("""DELETE FROM research_staging.offline_captures c
            WHERE EXISTS (SELECT 1 FROM research_staging.research_artifact_sets s
            WHERE s.scope_id=c.scope_id AND s.research_id=c.research_id
            AND (s.deleted OR s.expires_at<=now()))""")
        await conn.execute("""DELETE FROM research_staging.offline_exports e USING research_staging.research_artifact_sets s
            WHERE s.scope_id=e.scope_id AND s.research_id=e.research_id
            AND (s.deleted OR s.expires_at<=now())""")
    ids = await asyncio.to_thread(target.stored_ids)
    for start in range(0, len(ids), 128):
        batch = ids[start : start + 128]
        async with db._transaction(read=True) as conn:
            rows = await (
                await conn.execute(
                    "SELECT export_id FROM research_staging.offline_exports WHERE export_id=ANY(%s)",
                    (batch,),
                )
            ).fetchall()
        live = {r["export_id"] for r in rows}
        for identity in batch:
            if identity not in live:
                await asyncio.to_thread(target.remove, identity)


async def sweep_exports(
    dsn: str, target: PrivateDownload, shutdown: asyncio.Event
) -> None:
    import logging

    while not shutdown.is_set():
        try:
            await collect_exports(Exports(dsn), target)
        except Exception:
            logging.getLogger(__name__).warning("Private export cleanup unavailable")
        try:
            await asyncio.wait_for(shutdown.wait(), timeout=300)
        except TimeoutError:
            continue
