"""Startup and manual verification contract for the released offline v1 SQL."""

from pathlib import Path
from typing import Any

from .migration_runner import Step
from .source_store import StorageConflictError

# Column signatures use PostgreSQL internal type names, ? for nullable fields.
_COLUMNS = {
    "offline_version": "version:int4",
    "offline_captures": (
        "scope_id:uuid research_id:uuid capture_id:uuid snapshot_id:text? "
        "source_url:text final_url:text markdown_digest:text html:bytea digest:text staged_at:timestamptz"
    ),
    "offline_exports": (
        "scope_id:uuid research_id:uuid export_id:uuid selection:text revision:text "
        "generation:text delivery:text failure:text? digest:text? size:int4? omissions:jsonb created_at:timestamptz"
    ),
    "offline_requests": (
        "scope_id:uuid request_digest:text requested_at:timestamptz payload_digest:text job_id:uuid export_id:uuid"
    ),
}

_DEFAULTS = {
    ("offline_captures", "staged_at"): "now()",
    ("offline_exports", "created_at"): "now()",
    ("offline_exports", "omissions"): "'[]'::jsonb",
    ("offline_requests", "requested_at"): "now()",
}

_CONSTRAINTS = {
    "offline_version": {"PRIMARY KEY (version)", "CHECK ((version = 1))"},
    "offline_captures": {
        "PRIMARY KEY (capture_id)",
        "UNIQUE (scope_id, research_id, snapshot_id)",
        "FOREIGN KEY (scope_id, research_id, snapshot_id) REFERENCES "
        "research_staging.research_artifact_evidence(scope_id, research_id, snapshot_id) ON DELETE CASCADE",
        "CHECK ((length(source_url) <= 8192))",
        "CHECK ((length(final_url) <= 8192))",
        "CHECK ((length(markdown_digest) = 64))",
        "CHECK (((octet_length(html) >= 1) AND (octet_length(html) <= 524288)))",
        "CHECK ((length(digest) = 64))",
    },
    "offline_exports": {
        "PRIMARY KEY (export_id)",
        "UNIQUE (scope_id, research_id, selection, revision)",
        "FOREIGN KEY (scope_id, research_id) REFERENCES "
        "research_staging.research_artifact_sets(scope_id, research_id) ON DELETE CASCADE",
        "CHECK ((generation = ANY (ARRAY['pending'::text, 'ready'::text, 'failed'::text])))",
        "CHECK ((delivery = ANY (ARRAY['pending'::text, 'available'::text, 'failed'::text])))",
    },
    "offline_requests": {
        "PRIMARY KEY (scope_id, request_digest)",
        "FOREIGN KEY (export_id) REFERENCES research_staging.offline_exports(export_id) ON DELETE CASCADE",
    },
}


async def inspect_offline(conn: Any) -> int:
    tables = await (
        await conn.execute(
            """
        SELECT relname, relkind, relpersistence,
            has_table_privilege(oid,'SELECT') AND (relname='offline_version' OR
            (has_table_privilege(oid,'INSERT') AND has_table_privilege(oid,'UPDATE')
             AND (relname='offline_requests' OR has_table_privilege(oid,'DELETE')))) AS usable
        FROM pg_class WHERE relnamespace='research_staging'::regnamespace
        AND relname = ANY(%s)""",
            (list(_COLUMNS),),
        )
    ).fetchall()
    if not tables:
        return 0
    if len(tables) != len(_COLUMNS) or any(
        t["relkind"] != "r" or t["relpersistence"] != "p" for t in tables
    ):
        raise StorageConflictError("partial offline schema")
    if not all(t["usable"] for t in tables):
        raise PermissionError("offline runtime privileges required")

    rows = await (
        await conn.execute(
            """
        SELECT r.relname, a.attname, t.typname, a.attnotnull,
            pg_get_expr(d.adbin,d.adrelid) AS expr
        FROM pg_class r JOIN pg_attribute a ON a.attrelid=r.oid
        JOIN pg_type t ON a.atttypid=t.oid AND t.typnamespace='pg_catalog'::regnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid=r.oid AND d.adnum=a.attnum
        WHERE r.relnamespace='research_staging'::regnamespace AND r.relname=ANY(%s)
        AND a.attnum>0 AND NOT a.attisdropped""",
            (list(_COLUMNS),),
        )
    ).fetchall()
    columns: dict[str, set[str]] = {name: set() for name in _COLUMNS}
    for row in rows:
        name, field = row["relname"], row["attname"]
        if row["expr"] != _DEFAULTS.get((name, field)):
            raise StorageConflictError("offline default mismatch")
        columns[name].add(
            f"{field}:{row['typname']}" + ("" if row["attnotnull"] else "?")
        )
    if any(columns[k] != set(v.split()) for k, v in _COLUMNS.items()):
        raise StorageConflictError("offline column mismatch")

    keys = await (
        await conn.execute(
            """
        SELECT r.relname, pg_get_constraintdef(k.oid) AS definition
        FROM pg_constraint k JOIN pg_class r ON r.oid=k.conrelid
        WHERE r.relnamespace='research_staging'::regnamespace AND r.relname=ANY(%s)
        AND k.contype IN ('p','u','f','c') AND k.convalidated""",
            (list(_COLUMNS),),
        )
    ).fetchall()
    actual: dict[str, set[str]] = {name: set() for name in _COLUMNS}
    for key in keys:
        actual[key["relname"]].add(key["definition"])
    if actual != _CONSTRAINTS:
        raise StorageConflictError("offline constraint mismatch")
    versions = await (
        await conn.execute("SELECT version FROM research_staging.offline_version")
    ).fetchall()
    if versions != [{"version": 1}]:
        raise StorageConflictError("offline extension v1 required")
    return 1


async def _install(conn: Any) -> None:
    path = Path(__file__).with_name("migrations") / "optional" / "offline_v1.sql"
    await conn.execute(path.read_text(), prepare=False)


OFFLINE_V1 = Step("offline", 16, 0, 1, inspect_offline, _install)
