"""Registered, additive schema-16 presentation extension and verification."""

from pathlib import Path
from typing import Any

from .migration_runner import Step
from .source_store import StorageConflictError

_SQL = (
    Path(__file__).with_name("migrations") / "optional" / "portal_presentation_v1.sql"
)
_TABLE = "research_staging.portal_presentations"
_CONSTRAINTS = {
    "PRIMARY KEY (scope_id, research_id)",
    "FOREIGN KEY (scope_id, research_id) REFERENCES "
    "research_staging.research_artifact_sets(scope_id, research_id) ON DELETE CASCADE",
    "CHECK ((version = 1))",
    "CHECK ((profile = ANY (ARRAY['ask'::text, 'deep'::text])))",
    "CHECK (((octet_length(body) >= 1) AND (octet_length(body) <= 1048576)))",
    "CHECK ((length(digest) = 64))",
}


async def _inspect(conn: Any) -> int:
    signature = await (
        await conn.execute(
            """
            SELECT
                to_regclass(%s) AS portal_table,
                to_regprocedure('research_staging.delete_portal_presentation()') AS cleanup,
                (SELECT tgname FROM pg_trigger
                 WHERE tgrelid='research_staging.research_artifact_sets'::regclass
                 AND tgname='delete_portal_presentation') AS trigger
            """,
            (_TABLE,),
        )
    ).fetchone()
    if not any(signature.values()):
        return 0
    if not all(signature.values()):
        raise StorageConflictError("partial portal presentation schema")

    metadata = await (
        await conn.execute(
            """
            SELECT relkind, relpersistence,
                   has_table_privilege(oid, 'SELECT') AND
                   has_table_privilege(oid, 'INSERT') AND
                   has_table_privilege(oid, 'DELETE') AS usable
            FROM pg_class WHERE oid=%s::regclass
            """,
            (_TABLE,),
        )
    ).fetchone()
    if metadata["relkind"] != "r" or metadata["relpersistence"] != "p":
        raise StorageConflictError("portal presentation table mismatch")
    if not metadata["usable"]:
        raise PermissionError("portal presentation privileges required")

    attributes = await (
        await conn.execute(
            """
            SELECT a.attname, t.typname, a.attnotnull, a.atthasdef
            FROM pg_attribute a JOIN pg_type t ON a.atttypid=t.oid
            WHERE a.attrelid=%s::regclass AND a.attnum>0 AND NOT a.attisdropped
            """,
            (_TABLE,),
        )
    ).fetchall()
    expected = {
        ("scope_id", "uuid"),
        ("research_id", "uuid"),
        ("version", "int2"),
        ("profile", "text"),
        ("admitted_at", "timestamptz"),
        ("body", "bytea"),
        ("digest", "text"),
    }
    if {(a["attname"], a["typname"]) for a in attributes} != expected or any(
        not a["attnotnull"] or a["atthasdef"] for a in attributes
    ):
        raise StorageConflictError("portal presentation column mismatch")

    rules = await (
        await conn.execute(
            """
            SELECT pg_get_constraintdef(oid) AS definition
            FROM pg_constraint WHERE conrelid=%s::regclass
              AND contype IN ('p','f','c') AND convalidated
            """,
            (_TABLE,),
        )
    ).fetchall()
    if {row["definition"] for row in rules} != _CONSTRAINTS:
        raise StorageConflictError("portal presentation constraint mismatch")

    trigger = await (
        await conn.execute(
            """
            SELECT pg_get_triggerdef(t.oid) AS definition, t.tgenabled, p.prosrc,
                   p.prosecdef, p.proconfig
            FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid='research_staging.research_artifact_sets'::regclass
              AND t.tgname='delete_portal_presentation'
              AND p.oid='research_staging.delete_portal_presentation()'::regprocedure
            """
        )
    ).fetchone()
    if (
        trigger is None
        or trigger["tgenabled"] != "O"
        or trigger["prosecdef"]
        or trigger["proconfig"] != ["search_path=pg_catalog"]
        or trigger["prosrc"].strip() != _SQL.read_text().split("$cleanup$")[1].strip()
        or trigger["definition"]
        != (
            "CREATE TRIGGER delete_portal_presentation AFTER UPDATE OF deleted ON "
            "research_staging.research_artifact_sets FOR EACH ROW WHEN "
            "((new.deleted AND (NOT old.deleted))) EXECUTE FUNCTION "
            "research_staging.delete_portal_presentation()"
        )
    ):
        raise StorageConflictError("portal presentation tombstone trigger mismatch")
    return 1


async def _install(conn: Any) -> None:
    await conn.execute(_SQL.read_text(), prepare=False)


PORTAL_PRESENTATION_V1 = Step("portal presentation", 16, 0, 1, _inspect, _install)
