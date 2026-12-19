"""Portal presentation rows share the artifact publication transaction."""

import hashlib
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from .portal_presentation import (
    MAX_PRESENTATION_BYTES,
    PortalPresentation,
    PortalPresentationDraft,
)
from .source_store import StorageConflictError


def encode_presentation(
    draft: PortalPresentationDraft,
    research: UUID,
    run: UUID,
    lifetime: dict[str, Any],
) -> bytes:
    snapshot = PortalPresentation(
        **draft.model_dump(),
        schema_version="portal-research-result/1",
        run_id=run,
        research_id=research,
        completed_at=lifetime["committed_at"],
        expires_at=lifetime["expires_at"],
    )
    body = snapshot.model_dump_json().encode("utf-8")
    if not 0 < len(body) <= MAX_PRESENTATION_BYTES:
        raise ValueError("portal presentation byte limit exceeded")
    return body


def decode_presentation(row: dict[str, Any]) -> PortalPresentation:
    body = bytes(row["body"])
    if row["version"] != 1 or hashlib.sha256(body).hexdigest() != row["digest"]:
        raise StorageConflictError("portal presentation integrity mismatch")
    try:
        snapshot = PortalPresentation.model_validate_json(body)
    except ValidationError as exc:
        raise StorageConflictError("portal presentation invalid") from exc
    if (
        snapshot.run_id != row["run_id"]
        or snapshot.research_id != row["research_id"]
        or snapshot.profile != row["profile"]
        or snapshot.admitted_at != row["admitted_at"]
        or snapshot.completed_at != row["committed_at"]
        or snapshot.expires_at != row["expires_at"]
    ):
        raise StorageConflictError("portal presentation authority mismatch")
    return snapshot


async def insert_presentation(
    conn: Any, scope: UUID, research: UUID, draft: PortalPresentationDraft, body: bytes
) -> None:
    await conn.execute(
        """
        INSERT INTO research_staging.portal_presentations
          (scope_id, research_id, version, profile, admitted_at, body, digest)
        VALUES (%s,%s,1,%s,%s,%s,%s)
        """,
        (
            scope,
            research,
            draft.profile,
            draft.admitted_at,
            body,
            hashlib.sha256(body).hexdigest(),
        ),
    )


async def verify_presentation_replay(
    conn: Any,
    scope: UUID,
    research: UUID,
    draft: PortalPresentationDraft,
    body: bytes,
) -> None:
    existing = await (
        await conn.execute(
            """
            SELECT profile, admitted_at, body, digest FROM research_staging.portal_presentations
            WHERE scope_id=%s AND research_id=%s AND version=1
            """,
            (scope, research),
        )
    ).fetchone()
    if (
        existing is None
        or existing["profile"] != draft.profile
        or existing["admitted_at"] != draft.admitted_at
        or bytes(existing["body"]) != body
        or existing["digest"] != hashlib.sha256(body).hexdigest()
    ):
        raise StorageConflictError("portal presentation replay changed")
