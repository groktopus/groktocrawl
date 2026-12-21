"""Frozen presentation validation and fail-closed optional startup."""

import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from agent.experimental import portal_startup
from agent.experimental.portal_presentation import PortalPresentationDraft
from agent.experimental.portal_presentation_store import (
    decode_presentation,
    encode_presentation,
)
from agent.experimental.source_store import StorageConflictError
from pydantic import ValidationError


@pytest.fixture
def draft_inputs():
    return {
        "profile": "deep",
        "objective": "Original question",
        "admitted_at": datetime.now(UTC),
        "verification": "source_reviewed",
        "answer_markdown": "Accepted **text** [1] and [2].\n",
        "copy_markdown": 'Accepted **text** [1] and [2].\n\n[1]: <https://example.test/> "Title"\n',
        "sources": [
            {
                "url": "https://example.test/",
                "title": "Title",
                "snapshot_id": "snapshot",
                "availability": "retained",
            },
            {
                "url": None,
                "title": None,
                "snapshot_id": None,
                "availability": "unavailable",
            },
        ],
        "citations": [
            {
                "index": 1,
                "source_index": 1,
                "url": "https://example.test/",
                "snapshot_id": "snapshot",
            },
            {"index": 2, "source_index": 2, "url": None, "snapshot_id": None},
        ],
    }


@pytest.mark.parametrize("acquisition_saved", [False, True])
def test_frozen_bytes_and_scope_metadata_round_trip(draft_inputs, acquisition_saved):
    coverage = {
        "acquisition": {"candidates": 3, "captured": 1, "unconfirmed": 1, "skipped": 0}
    }
    if acquisition_saved:
        draft_inputs.update(
            profile="ask", verification="citation_validated", evidence_coverage=coverage
        )
    draft = PortalPresentationDraft.model_validate(draft_inputs)
    research, run = uuid4(), uuid4()
    committed = draft.admitted_at + timedelta(seconds=1)
    row = {
        "version": 1,
        "run_id": run,
        "research_id": research,
        "profile": draft.profile,
        "admitted_at": draft.admitted_at,
        "committed_at": committed,
        "expires_at": committed + timedelta(days=30),
    }
    body = encode_presentation(draft, research, run, row)
    row.update(body=body, digest=hashlib.sha256(body).hexdigest())
    result = decode_presentation(row)
    assert result.answer_markdown == draft.answer_markdown
    assert result.copy_markdown.encode() == draft.copy_markdown.encode()
    assert result.citations[1].url is None
    if acquisition_saved:
        assert result.model_dump()["evidence_coverage"] == coverage
    else:
        assert b'"evidence_coverage"' not in body
        assert result.evidence_coverage is None
    assert body == encode_presentation(draft, research, run, row)
    for changed in (
        {**row, "run_id": uuid4()},
        {**row, "version": 2},
        {**row, "digest": "0" * 64},
        {**row, "profile": "deep" if acquisition_saved else "ask"},
    ):
        with pytest.raises(StorageConflictError):
            decode_presentation(changed)


@pytest.mark.parametrize("unconfirmed", [True, "1", -1, 3])
def test_acquisition_counts_are_strict_and_bounded(draft_inputs, unconfirmed):
    draft_inputs.update(
        profile="ask",
        verification="citation_validated",
        evidence_coverage={
            "acquisition": {
                "candidates": 3,
                "captured": 1,
                "unconfirmed": unconfirmed,
                "skipped": 1,
            }
        },
    )
    with pytest.raises(ValidationError):
        PortalPresentationDraft.model_validate(draft_inputs)


@pytest.mark.parametrize(
    "replace_fields",
    [
        {"profile": "ask"},
        {"admitted_at": "2026-12-18T00:00:00"},
        {
            "citations": [
                {"index": 1, "source_index": 3, "url": None, "snapshot_id": None}
            ]
        },
        {
            "citations": [
                {"index": 1, "source_index": 1, "url": None, "snapshot_id": "snapshot"}
            ]
        },
        {
            "sources": [
                {
                    "url": None,
                    "title": None,
                    "snapshot_id": "snapshot",
                    "availability": "unavailable",
                }
            ]
        },
    ],
)
def test_invalid_frozen_linkage_is_rejected(draft_inputs, replace_fields):
    with pytest.raises(ValidationError):
        PortalPresentationDraft.model_validate({**draft_inputs, **replace_fields})


@pytest.mark.asyncio
async def test_startup_skips_when_disabled_and_sanitizes_failure(monkeypatch, caplog):
    migrate = AsyncMock(
        side_effect=StorageConflictError("test-raw-secret-database-detail")
    )
    authority = Mock()
    monkeypatch.setattr(portal_startup, "migrate", migrate)
    monkeypatch.setattr(portal_startup, "ArtifactAuthority", authority)
    monkeypatch.delenv("FEATURE_PORTAL_RETAINED_RESEARCH_PRESENTATION", raising=False)
    app = SimpleNamespace(state=SimpleNamespace(research_postgres_dsn="private-test"))
    await portal_startup.start_portal_presentation(app)
    authority.assert_not_called()
    migrate.assert_not_called()
    assert not hasattr(app.state, "portal_presentation_detail")
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_PRESENTATION", "true")
    for flag in portal_startup._REQUIRED_FLAGS:
        monkeypatch.setenv(f"FEATURE_{flag.upper()}", "true")
    monkeypatch.setenv("GROKTOCRAWL_MIGRATIONS", "verify")
    await portal_startup.start_portal_presentation(app)
    assert not app.state.portal_presentation_ready
    assert migrate.await_args.kwargs == {"auto": False}
    assert "test-raw-secret-database-detail" not in caplog.text


def test_portal_lifetime_has_a_bounded_default_and_override(monkeypatch):
    from agent.experimental.portal_presentation import portal_retention_days

    monkeypatch.delenv("PORTAL_RESEARCH_RETENTION_DAYS", raising=False)
    assert portal_retention_days() == 30
    monkeypatch.setenv("PORTAL_RESEARCH_RETENTION_DAYS", "7")
    assert portal_retention_days() == 7
    for invalid in ("0", "91", "7.5", "other"):
        monkeypatch.setenv("PORTAL_RESEARCH_RETENTION_DAYS", invalid)
        with pytest.raises(ValueError, match="1 to 90"):
            portal_retention_days()
