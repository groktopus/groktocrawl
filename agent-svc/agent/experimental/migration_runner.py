"""ADR-0087. Only explicitly registered, transactional additions belong here."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .source_store import SourceStore, StorageConflictError


@dataclass(frozen=True)
class Step:
    component: str
    core: int
    source: int
    target: int
    inspect: Callable[[Any], Awaitable[int]]
    apply: Callable[[Any], Awaitable[None]]


async def _version(conn: Any, step: Step) -> int:
    rows = await (
        await conn.execute("SELECT version FROM research_staging.schema_version")
    ).fetchall()
    if rows != [{"version": step.core}]:
        raise StorageConflictError(f"core schema {step.core} required")
    # Stabilize catalog output, including schema qualification of foreign keys.
    await conn.execute("SET LOCAL search_path TO pg_catalog")
    return await step.inspect(conn)


async def migrate(store: SourceStore, step: Step, *, auto: bool) -> bool:
    """Return whether this replica installed the step. Never lock for DDL on a no-op."""
    async with store._transaction(read=True) as conn:
        current = await _version(conn, step)
        if current == step.target:
            return False
        if current != step.source or not auto:
            raise StorageConflictError(f"{step.component} v{step.target} required")
    async with store._transaction() as conn:
        await conn.execute(
            "LOCK TABLE research_staging.schema_version IN SHARE ROW EXCLUSIVE MODE"
        )
        current = await _version(conn, step)
        if current == step.target:
            return False
        if current != step.source:
            raise StorageConflictError("unexpected source version")
        await step.apply(conn)
        if await _version(conn, step) != step.target:
            raise StorageConflictError("migration verification failed")
    return True
