"""Scoped preservation extension for the existing schema-16 artifact authority."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .source_store import SourceStore, StorageConflictError


class OfflineStorage(SourceStore):
    @staticmethod
    def _key(scope: UUID, research: UUID) -> int:
        return int.from_bytes(
            hashlib.sha256(f"{scope}:{research}".encode()).digest()[:8],
            "big",
            signed=True,
        )

    @classmethod
    async def _lock_execution(cls, conn, scope: UUID, research: UUID) -> None:
        await conn.execute(
            "SELECT pg_advisory_xact_lock(%s)", (cls._key(scope, research),)
        )

    async def install_offline(self) -> None:
        async with self._transaction() as conn:
            await conn.execute(
                "LOCK TABLE research_staging.schema_version IN SHARE ROW EXCLUSIVE MODE"
            )
            versions = await (
                await conn.execute(
                    "SELECT version FROM research_staging.schema_version"
                )
            ).fetchall()
            if versions != [{"version": 16}]:
                raise StorageConflictError("schema 16 required")
            row = await (
                await conn.execute(
                    "SELECT to_regclass('research_staging.offline_version') AS installed"
                )
            ).fetchone()
            if not row or not row["installed"]:
                sql = (
                    Path(__file__)
                    .with_name("migrations")
                    .joinpath("optional", "offline_v1.sql")
                )
                await conn.execute(sql.read_text(), prepare=False)
            await self._check_extension(conn)

    @staticmethod
    async def _check_extension(conn: Any) -> None:
        versions = await (
            await conn.execute("SELECT version FROM research_staging.offline_version")
        ).fetchall()
        if versions != [{"version": 1}]:
            raise StorageConflictError("offline extension v1 required")

    async def ensure_offline(self) -> None:
        async with self._transaction(read=True) as conn:
            await self._check_extension(conn)

    async def stage_html(
        self,
        scope: UUID,
        research: UUID,
        url: str,
        final_url: str,
        markdown: str,
        html: str,
    ) -> str:
        """Persist bytes before recording the receipt. Unbound captures are never readable."""
        data = html.encode()
        capture = uuid4()
        async with self._transaction() as conn:
            await self._lock_execution(conn, scope, research)
            await self._check_open(conn, scope, research)
            await conn.execute(
                """INSERT INTO research_staging.offline_captures
                (scope_id,research_id,capture_id,source_url,final_url,markdown_digest,html,digest)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    scope,
                    research,
                    capture,
                    url,
                    final_url,
                    hashlib.sha256(markdown.encode()).hexdigest(),
                    data,
                    hashlib.sha256(data).hexdigest(),
                ),
            )
        return str(capture)

    @staticmethod
    async def _check_open(conn: Any, scope: UUID, research: UUID) -> None:
        if await (
            await conn.execute(
                "SELECT 1 FROM research_staging.research_artifact_sets WHERE scope_id=%s AND research_id=%s",
                (scope, research),
            )
        ).fetchone():
            raise StorageConflictError("capture root closed")

    @staticmethod
    async def bind_html(
        conn: Any,
        scope: UUID,
        research: UUID,
        captures: dict[str, str],
        knowledge: bytes,
    ) -> None:
        import json

        snapshots = json.loads(knowledge)["context"]["snapshots"]
        for item in snapshots:
            url = item.get("canonical_url")
            if url in captures and not item.get("origin_id"):
                await conn.execute(
                    """UPDATE research_staging.offline_captures SET snapshot_id=%s
                    WHERE scope_id=%s AND research_id=%s AND capture_id=%s
                    AND source_url=%s AND markdown_digest=%s AND snapshot_id IS NULL""",
                    (
                        item["snapshot_id"],
                        scope,
                        research,
                        UUID(captures[url]),
                        url,
                        item["content_digest"],
                    ),
                )


if __name__ == "__main__":
    import asyncio
    import os

    asyncio.run(
        OfflineStorage(os.environ["DURABLE_RESEARCH_POSTGRES_DSN"]).install_offline()
    )
