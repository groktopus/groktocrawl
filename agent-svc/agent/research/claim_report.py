"""Deterministic claim assessment and rendering from retained passage references."""

import re
import string
from typing import Literal

from pydantic import Field

from ..experimental.knowledge import Digest, Identity, Text
from ..experimental.knowledge_context import ContentReference, Count, StrictRecord
from .claim_challenge import ChallengePacket
from .claim_verifier import VerifierAttempt

_MIN_CONFIDENCE = 70
_MAX_EXCERPT = 240
Disposition = Literal[
    "unchecked",
    "skipped",
    "supported",
    "contradicted",
    "unresolved",
    "narrowed",
    "corrected",
]


class ReportPassage(StrictRecord):
    content_ref: ContentReference
    source_id: Identity
    passage_id: Identity
    start: Count
    end: Count
    quote_digest: Digest
    quote: Text


class ClaimFinding(StrictRecord):
    claim_id: Identity
    original_claim: Text
    disposition: Disposition
    reason: Text
    revised_claim: Text | None = None
    passages: tuple[ReportPassage, ...] = Field(default=(), max_length=40)


class AssessedRevision(StrictRecord):
    """A separately planned wording revision, assessed on its own evidence."""

    kind: Literal["narrowed", "corrected"]
    packet: ChallengePacket
    attempt: VerifierAttempt


def _passages(
    packet: ChallengePacket, ids: tuple[str, ...]
) -> tuple[ReportPassage, ...]:
    index = {
        passage.passage_id: (source, passage)
        for source in packet.evidence
        for passage in source.passages
    }
    result: list[ReportPassage] = []
    for identity in ids:
        source, passage = index[identity]
        result.append(
            ReportPassage(
                content_ref=source.content_ref,
                source_id=source.source_id,
                passage_id=identity,
                start=passage.start,
                end=passage.end,
                quote_digest=passage.quote_digest,
                quote=passage.quote,
            )
        )
    return tuple(result)


# Necessary, not sufficient: when a versioned claim cites an issue, its cited
# evidence must identify that version. A version mention alone does not
# establish relevance, release inclusion, or semantic support.
_VERSION = re.compile(r"(?<![\w.])\d+\.\d+(?:\.\d+)?(?!\w|\.\d)")
_GITHUB_ISSUE_HEADER = re.compile(
    r"\A---\s*\n(?:(?!---\s*$).)*?^source:\s*github-social-adapter\s*$"
    r"(?:(?!---\s*$).)*?^resource:\s*issue\s*$",
    re.MULTILINE | re.DOTALL,
)


_ISSUE_PLAN = re.compile(
    r"(?:^|(?<=[.!?])\s+)[ \t]*(?:[#>*-]+[ \t]*)?"
    r"(?:proposal(?:[ \t]+for\b|[ \t]*:)|proposed (?:change|feature)\b|"
    r"feature request\b|planned for\b|target (?:release|milestone)\b|"
    r"milestone[ \t]*:)",
    re.IGNORECASE | re.MULTILINE,
)


def _missing_issue_version(
    packet: ChallengePacket, cited: tuple[str, ...], contrary: tuple[str, ...]
) -> bool:
    versions = set(_VERSION.findall(packet.proposal.claim))
    if not versions:
        return False
    supporting = set(cited) - set(contrary)
    passages = [
        (
            source.source_kind == "github_issue"
            or bool(_GITHUB_ISSUE_HEADER.search(p.quote)),
            p.quote,
        )
        for source in packet.evidence
        for p in source.passages
        if p.passage_id in supporting
    ]
    if not any(issue for issue, _ in passages):
        return False
    scoped_versions = {
        version
        for issue, text in passages
        if not (issue and _ISSUE_PLAN.search(text))
        for version in _VERSION.findall(text)
    }
    return not versions <= scoped_versions


def _finding(packet: ChallengePacket, attempt: VerifierAttempt | None) -> ClaimFinding:
    def finding(
        disposition: Disposition, reason: str, passage_ids: tuple[str, ...] = ()
    ) -> ClaimFinding:
        return ClaimFinding(
            claim_id=packet.claim_id,
            original_claim=packet.proposal.claim,
            disposition=disposition,
            reason=reason,
            passages=_passages(packet, passage_ids),
        )

    if attempt is None:
        return finding("unchecked", "No verdict was recorded.")
    if attempt.input_digest != packet.input_digest():
        return finding(
            "unresolved", "The verdict refers to different evidence or wording."
        )
    if attempt.status == "skipped_budget":
        return finding("skipped", "The verification allowance was exhausted.")
    if attempt.status == "empty_packet":
        return finding("skipped", "No eligible passage was available.")

    verdict = attempt.assessment
    if attempt.status != "assessed" or verdict is None or not attempt.resolved_model:
        return finding("unresolved", "An independent verdict was unavailable.")
    try:
        verdict.validate_spans(
            {p.passage_id for source in packet.evidence for p in source.passages}
        )
    except ValueError:
        return finding("unresolved", "The verdict cited unavailable evidence.")

    state = verdict.verdict
    if state == "supported" and _missing_issue_version(
        packet, verdict.evidence_span_ids, verdict.contradiction_span_ids
    ):
        return finding(
            "unresolved",
            "The cited passages do not establish the version required by the claim.",
            verdict.evidence_span_ids,
        )
    if state == "supported" or state == "contradicted":
        if verdict.confidence < _MIN_CONFIDENCE:
            return finding(
                "unresolved",
                "The verdict did not meet the confidence requirement.",
                verdict.evidence_span_ids,
            )
        return finding(state, verdict.reason, verdict.evidence_span_ids)
    return finding("unresolved", verdict.reason, verdict.evidence_span_ids)


def assess_claim(
    packet: ChallengePacket,
    attempt: VerifierAttempt | None,
    *,
    revision: AssessedRevision | None = None,
) -> ClaimFinding:
    """Report a revision only if it belongs to the claim and has its own support."""
    original = _finding(packet, attempt)
    if revision is None or original.disposition not in {"unresolved", "contradicted"}:
        return original
    if revision.kind == "corrected" and original.disposition != "contradicted":
        return original
    updated = revision.packet
    if (
        (packet.scope_id, packet.research_id, packet.claim_id, packet.policy_version)
        != (
            updated.scope_id,
            updated.research_id,
            updated.claim_id,
            updated.policy_version,
        )
        or updated.claim_revision != packet.claim_revision + 1
        or updated.proposal.claim == packet.proposal.claim
    ):
        return original
    revised = _finding(updated, revision.attempt)
    if revised.disposition != "supported":
        return original
    passages = {
        value.passage_id: value for value in (*original.passages, *revised.passages)
    }
    return ClaimFinding(
        claim_id=original.claim_id,
        original_claim=original.original_claim,
        disposition=revision.kind,
        reason=revised.reason,
        revised_claim=revised.original_claim,
        passages=tuple(passages.values()),
    )


_MARKDOWN_ESCAPES = str.maketrans({char: "\\" + char for char in string.punctuation})


def _literal(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().translate(_MARKDOWN_ESCAPES)


def render_claim_findings(findings: tuple[ClaimFinding, ...]) -> str:
    """Render review findings without replacing the report's main synthesis.

    Passage identifiers and exact offsets accompany display excerpts. The
    transport may attach authorized links using the structured references.
    """
    if not findings:
        return ""
    lines = ["## Claim checks"]
    for finding in findings:
        lines.extend(
            (
                "",
                f"**{finding.disposition.capitalize()}** — {_literal(finding.original_claim)}",
                "",
                _literal(finding.reason),
            )
        )
        if finding.revised_claim is not None:
            lines.extend(("", f"Revised wording — {_literal(finding.revised_claim)}"))
        if finding.passages:
            lines.append("")
        for passage in finding.passages:
            excerpt = passage.quote[:_MAX_EXCERPT]
            suffix = "…" if len(passage.quote) > _MAX_EXCERPT else ""
            lines.append(
                f"- {_literal(excerpt)}{suffix} "
                f"({_literal(passage.passage_id)}, offsets {passage.start}–{passage.end})"
            )
    return "\n".join(lines)
