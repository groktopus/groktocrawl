"""Versioned internal records for challenging a consequential research claim.

Only the application assigns scope, capture identities, budgets and policy.
Planner output describes what to check and carries no execution authority.
"""

from typing import Any, Literal, Self

from pydantic import (
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from ..experimental.answer_units import SourcePassage
from ..experimental.canonical import admit_canonical_json
from ..experimental.knowledge import Digest, Identity, Text, text_digest
from ..experimental.knowledge_context import ContentReference, Count, StrictRecord

MAX_CHALLENGE_CLAIMS = 2


class EvidenceObligation(StrictRecord):
    authority: Text
    temporal_scope: Text
    applicability: Text
    independence: Text


class ClaimProposal(StrictRecord):
    """The planner's contribution, ready for validation before policy admission."""

    claim: Text
    relevance: Text
    alternatives: tuple[Text, ...] = Field(max_length=5)
    disconfirming_or_narrowing_evidence: Text
    obligation: EvidenceObligation


class ChallengeBudget(StrictRecord):
    search_queries: Count
    fetch_attempts: Count
    scrape_credits: Count
    model_attempts: Count
    elapsed_ms: Count


class CapturedEvidence(StrictRecord):
    """Scope-bound retained capture with acquisition lineage after deduplication."""

    content_ref: ContentReference
    source_id: Identity
    content_digest: Digest
    normalization_version: Identity
    origin_id: Identity | None
    source_kind: Literal["github_issue"] | None = None
    acquisition_ids: tuple[Identity, ...] = Field(min_length=1, max_length=32)
    passages: tuple[SourcePassage, ...] = Field(min_length=1, max_length=20)

    @model_serializer(mode="wrap")
    def serialize_legacy_compatible(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.source_kind is None:
            data.pop("source_kind", None)
        return data

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        if len(set(self.acquisition_ids)) != len(self.acquisition_ids):
            raise ValueError("acquisition references must be distinct")
        for passage in self.passages:
            expected = self.passage_id(
                self.content_ref.snapshot_id,
                self.content_digest,
                passage.start,
                passage.end,
            )
            if (
                passage.snapshot_id != self.content_ref.snapshot_id
                or passage.passage_id != expected
            ):
                raise ValueError("passage identity does not match the retained capture")
        return self

    @staticmethod
    def passage_id(snapshot_id: str, digest: str, start: int, end: int) -> str:
        return "challenge-passage-" + text_digest(
            f"{digest}:{start}:{end}:{snapshot_id}"
        )

    def verify_retained_text(self, retained_text: str) -> None:
        """Check actual bytes at packet admission and whenever they are resolved."""
        if text_digest(retained_text) != self.content_digest:
            raise ValueError("retained source digest mismatch")
        for passage in self.passages:
            if retained_text[passage.start : passage.end] != passage.quote:
                raise ValueError("passage quote does not match the retained offsets")


class ChallengePacket(StrictRecord):
    schema_version: Literal["claim-challenge-packet/1"] = "claim-challenge-packet/1"
    scope_id: Identity
    research_id: Identity
    claim_id: Identity
    claim_revision: Count
    proposal: ClaimProposal
    policy_version: Identity
    budget: ChallengeBudget
    evidence: tuple[CapturedEvidence, ...] = Field(max_length=20)

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        snapshots = {source.content_ref.snapshot_id for source in self.evidence}
        if len(snapshots) != len(self.evidence):
            raise ValueError("packet must have one record per retained capture")
        for source in self.evidence:
            if (source.content_ref.scope_id, source.content_ref.research_id) != (
                self.scope_id,
                self.research_id,
            ):
                raise ValueError("evidence crosses the packet's research scope")
        passage_ids = [
            p.passage_id for source in self.evidence for p in source.passages
        ]
        if len(set(passage_ids)) != len(passage_ids) or len(passage_ids) > 20:
            raise ValueError("packet requires at most 20 distinct passages")
        return self

    def input_digest(self) -> str:
        """Bind the exact ordered evidence and claim revision to a receipt."""
        return admit_canonical_json(
            self.model_dump_json().encode("utf-8"), schema_version=self.schema_version
        ).digest


class ChallengeReceipt(StrictRecord):
    schema_version: Literal["claim-challenge-receipt/1"] = "claim-challenge-receipt/1"
    input_digest: Digest
    state: Literal[
        "working_hypothesis", "supported", "contradicted", "unresolved", "skipped"
    ]
    passage_ids: tuple[Identity, ...] = Field(max_length=20)
    reason: Text

    def validate_for(self, packet: ChallengePacket) -> None:
        """Check binding and permitted references before persisting or reading back."""
        if self.input_digest != packet.input_digest():
            raise ValueError("receipt does not match the exact challenge packet")
        available = {
            p.passage_id for source in packet.evidence for p in source.passages
        }
        cited = set(self.passage_ids)
        if len(cited) != len(self.passage_ids) or not cited <= available:
            raise ValueError("receipt references unavailable evidence")
        if self.state in {"supported", "contradicted"} and not cited:
            raise ValueError("a resolved assessment requires evidence")
