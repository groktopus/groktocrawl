"""Versioned, immutable presentation for portal research."""

import os
from datetime import UTC, datetime
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from .source_scope import SourceScope, canonical_source_url

FEATURE = "portal_retained_research_presentation"
MAX_PRESENTATION_BYTES = 1024 * 1024


def portal_retention_days() -> int:
    """Read the bounded lifetime used for new portal publications."""
    try:
        days = int(os.getenv("PORTAL_RESEARCH_RETENTION_DAYS", "30"))
    except ValueError as exc:
        raise ValueError(
            "Portal research retention must be an integer from 1 to 90 days"
        ) from exc
    if not 1 <= days <= 90:
        raise ValueError(
            "Portal research retention must be an integer from 1 to 90 days"
        )
    return days


ASK_ARTIFACT_SCHEMA: Final = "portal-ask-artifact/1"


class AskArtifactManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["portal-ask-artifact/1"] = ASK_ARTIFACT_SCHEMA
    artifact_set_id: UUID
    answer_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    knowledge_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    copy_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    policy_version: Literal["durable-ask/1", "durable-ask/2"]
    coverage: Literal["citation_validated", "insufficient"]


class AskAcquisitionCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidates: int = Field(ge=0, strict=True)
    captured: int = Field(ge=0, strict=True)
    unconfirmed: int = Field(ge=0, strict=True)
    skipped: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def validate_counted_candidates(self):
        if self.captured + self.unconfirmed + self.skipped > self.candidates:
            raise ValueError("acquisition outcomes exceed distinct candidates")
        return self


class AskEvidenceCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    acquisition: AskAcquisitionCoverage


class PortalSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str | None
    title: str | None = Field(max_length=1000)
    snapshot_id: str | None = Field(min_length=1, max_length=200)
    availability: Literal["retained", "unavailable"]

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        if value is not None:
            canonical_source_url(value)
        return value

    @model_validator(mode="after")
    def validate_availability(self):
        if (self.availability == "retained") != (self.snapshot_id is not None):
            raise ValueError("source availability and snapshot must agree")
        return self


class PortalCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    index: int = Field(gt=0, strict=True)
    source_index: int = Field(gt=0, strict=True)
    url: str | None
    snapshot_id: str | None = Field(min_length=1, max_length=200)


class PortalPresentationDraft(BaseModel):
    """Accepted presentation produced by the Quick or Deep execution policy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: Literal["ask", "deep"]
    objective: str = Field(min_length=1, max_length=10_000)
    source_scope: SourceScope | None = None
    admitted_at: AwareDatetime
    verification: Literal[
        "citation_validated", "source_reviewed", "insufficient_evidence"
    ]
    answer_markdown: str = Field(min_length=1, max_length=MAX_PRESENTATION_BYTES)
    copy_markdown: str = Field(min_length=1, max_length=MAX_PRESENTATION_BYTES)
    sources: tuple[PortalSource, ...] = Field(max_length=64)
    citations: tuple[PortalCitation, ...] = Field(max_length=64)
    evidence_coverage: AskEvidenceCoverage | None = None

    @model_serializer(mode="wrap")
    def serialize_presentation(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        result = handler(self)
        if self.evidence_coverage is None:
            result.pop("evidence_coverage", None)
        return result

    @field_validator("admitted_at")
    @classmethod
    def normalize_admission_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_links(self):
        if self.evidence_coverage is not None and self.profile != "ask":
            raise ValueError("acquisition coverage is only supported on Ask")
        if (self.profile, self.verification) not in {
            ("ask", "citation_validated"),
            ("ask", "insufficient_evidence"),
            ("deep", "source_reviewed"),
        }:
            raise ValueError("verification does not match the research profile")
        if self.verification == "insufficient_evidence" and self.citations:
            raise ValueError(
                "insufficient evidence presentation cannot assert citations"
            )
        if len({item.index for item in self.citations}) != len(self.citations):
            raise ValueError("citation indices must be unique")
        for citation in self.citations:
            if citation.source_index > len(self.sources):
                raise ValueError("citation has no retained source row")
            source = self.sources[citation.source_index - 1]
            if (citation.url, citation.snapshot_id) != (source.url, source.snapshot_id):
                raise ValueError("citation does not match its source row")
        return self


class PortalPresentation(PortalPresentationDraft):
    schema_version: Literal["portal-research-result/1"]
    run_id: UUID
    research_id: UUID
    completed_at: AwareDatetime
    expires_at: AwareDatetime

    @field_validator("completed_at", "expires_at")
    @classmethod
    def normalize_publication_times(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_lifetime(self):
        if not self.admitted_at <= self.completed_at < self.expires_at:
            raise ValueError("invalid portal presentation lifetime")
        return self
