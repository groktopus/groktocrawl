"""Profile-specific publication material and an audited Deep citation mapping."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid5

from .consolidated_journey import JourneyResult
from .durable_research import DurableResearchError, DurableRun
from .knowledge import text_digest
from .knowledge_context import KnowledgeContext
from .live_policy import LEGACY_QUICK_ASK_POLICY, QUICK_ASK_POLICY
from .portal_copy import copy_markdown
from .portal_presentation import (
    AskArtifactManifest,
    AskEvidenceCoverage,
    PortalCitation,
    PortalPresentationDraft,
    PortalSource,
)
from .source_scope import SourceScope


@dataclass(frozen=True)
class AskPublication:
    draft: PortalPresentationDraft
    manifest: AskArtifactManifest
    knowledge: bytes
    evidence: dict[str, tuple[bytes, str]]


def snapshot_citation_indices(
    context: KnowledgeContext, evidence: list[str] | tuple[str, ...]
) -> tuple[int, ...]:
    numbered = {s.snapshot_id: index for index, s in enumerate(context.snapshots, 1)}
    passages = {p.evidence_id: p.snapshot_id for p in context.evidence}
    return tuple(sorted({numbered[passages[evidence_id]] for evidence_id in evidence}))


def _scope(admitted: DurableRun) -> SourceScope | None:
    value = admitted.payload.get("source_scope")
    return SourceScope.model_validate(value) if value is not None else None


def _admission_time(admitted: DurableRun) -> datetime:
    return datetime.fromtimestamp(admitted.created_at_ms / 1000, UTC)


def _draft(
    admitted: DurableRun,
    answer: str,
    sources: tuple[PortalSource, ...],
    indices: tuple[int, ...],
    *,
    profile: Literal["ask", "deep"],
    verification: Literal[
        "citation_validated", "source_reviewed", "insufficient_evidence"
    ],
    evidence_coverage: AskEvidenceCoverage | None = None,
) -> PortalPresentationDraft:
    citations = tuple(
        PortalCitation(
            index=i,
            source_index=i,
            url=sources[i - 1].url,
            snapshot_id=sources[i - 1].snapshot_id,
        )
        for i in indices
    )
    return PortalPresentationDraft(
        profile=profile,
        objective=admitted.payload["objective"],
        source_scope=_scope(admitted),
        admitted_at=_admission_time(admitted),
        verification=verification,
        answer_markdown=answer,
        copy_markdown=copy_markdown(answer, sources, citations),
        sources=sources,
        citations=citations,
        evidence_coverage=evidence_coverage,
    )


def ask_publication(
    admitted: DurableRun,
    result: dict[str, Any],
    *,
    include_evidence: bool = True,
) -> AskPublication:
    run = UUID(admitted.run_id)
    policy = admitted.payload.get("policy_version", LEGACY_QUICK_ASK_POLICY)
    coverage = result["evidence_coverage"]
    evidence_coverage = (
        AskEvidenceCoverage.model_validate({"acquisition": coverage.get("acquisition")})
        if policy == QUICK_ASK_POLICY
        else None
    )
    sources = []
    snapshots = []
    material = {}
    captured = result["source_contents"]
    ranked = result["sources"]
    known_urls = {row["url"] for row in ranked}
    rows = [*ranked, *({"url": url} for url in captured if url not in known_urls)]
    for row in rows:
        url = row["url"]
        title = (row.get("title") or "")[:1000] or None
        markdown = captured.get(url)
        if markdown is None:
            sources.append(
                PortalSource(
                    url=url, title=title, snapshot_id=None, availability="unavailable"
                )
            )
            continue
        snapshot_id = str(uuid5(run, f"ask-source:{url}"))
        body = markdown.encode("utf-8")
        if include_evidence:
            material[snapshot_id] = (body, "text/markdown")
        sources.append(
            PortalSource(
                url=url,
                title=title,
                snapshot_id=snapshot_id,
                availability="retained",
            )
        )
        snapshots.append(
            {
                "snapshot_id": snapshot_id,
                "canonical_url": url,
                "retrieved_at": result["source_acquired_at"][url],
                "media_type": "text/markdown",
                "normalization_version": "scraper-markdown/1",
                "content_bytes": len(body),
                "content_digest": text_digest(markdown),
            }
        )
    indices = tuple(item["index"] for item in result["citations"])
    if not all(
        0 < item["index"] <= len(ranked)
        and sources[item["index"] - 1].url == item["url"]
        for item in result["citations"]
    ):
        raise ValueError("Ask result does not match its ordered source rows")
    draft = _draft(
        admitted,
        result["answer"],
        tuple(sources),
        indices,
        profile="ask",
        verification="insufficient_evidence"
        if result["evidence_outcome"] == "insufficient"
        else "citation_validated",
        evidence_coverage=evidence_coverage,
    )
    knowledge = json.dumps(
        {
            "schema_version": "portal-ask-evidence/1",
            "context": {"objective": draft.objective, "snapshots": snapshots},
            "coverage": coverage,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    manifest = AskArtifactManifest(
        artifact_set_id=uuid5(run, "portal-ask-artifact/1"),
        answer_digest=text_digest(draft.answer_markdown),
        copy_digest=text_digest(draft.copy_markdown),
        knowledge_digest=text_digest(knowledge.decode("utf-8")),
        policy_version=policy,
        coverage=result["evidence_outcome"],
    )
    return AskPublication(draft, manifest, knowledge, material)


def encode_ask_handoff(result: AskPublication) -> str:
    """Persist the accepted output with evidence references, without source bodies."""
    return json.dumps(
        {
            "version": 1,
            "presentation": result.draft.model_dump(mode="json"),
            "manifest": result.manifest.model_dump(mode="json"),
            "knowledge": result.knowledge.decode("utf-8"),
        },
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def decode_ask_handoff(raw: str, receipts: dict[str, Any]) -> AskPublication:
    handoff = json.loads(raw)
    if handoff["version"] != 1:
        raise DurableResearchError("unsupported Ask handoff version")
    draft = PortalPresentationDraft.model_validate_json(
        json.dumps(handoff["presentation"])
    )
    manifest = AskArtifactManifest.model_validate_json(json.dumps(handoff["manifest"]))
    knowledge = handoff["knowledge"]
    parsed = json.loads(knowledge)
    if manifest.policy_version == QUICK_ASK_POLICY and (
        draft.evidence_coverage is None
        or draft.evidence_coverage.acquisition.model_dump()
        != parsed["coverage"]["acquisition"]
    ):
        raise DurableResearchError("Ask handoff acquisition coverage changed")
    evidence = {}
    for snapshot in parsed["context"]["snapshots"]:
        url_key = hashlib.sha256(snapshot["canonical_url"].encode()).hexdigest()
        for tier in ("lightweight", "browser"):
            receipt = receipts.get(f"ask:scrape:{url_key}:{tier}", {})
            if receipt.get("received_at") != snapshot["retrieved_at"]:
                continue
            response = receipt["response"]
            markdown = (response.get("data") or {}).get("markdown")
            if (
                isinstance(markdown, str)
                and text_digest(markdown) == snapshot["content_digest"]
            ):
                evidence[snapshot["snapshot_id"]] = (
                    markdown.encode(),
                    snapshot["media_type"],
                )
                break
        else:
            raise DurableResearchError("Ask handoff evidence receipt unavailable")
    return AskPublication(draft, manifest, knowledge.encode("utf-8"), evidence)


def deep_presentation(
    admitted: DurableRun, journey: JourneyResult, titles: dict[str, str]
) -> PortalPresentationDraft:
    context = KnowledgeContext.model_validate(
        json.loads(journey.knowledge_bytes)["context"], strict=False
    )
    summary = next(
        report for report in journey.reports if report.artifact.layer == "summary"
    )
    sources = tuple(
        PortalSource(
            url=snapshot.canonical_url,
            title=titles.get(snapshot.canonical_url or ""),
            snapshot_id=snapshot.snapshot_id,
            availability="retained",
        )
        for snapshot in context.snapshots
    )
    indices = snapshot_citation_indices(
        context,
        [
            identity
            for claim in summary.artifact.statements
            for identity in claim.evidence_ids
        ],
    )
    return _draft(
        admitted,
        summary.body.decode("utf-8"),
        sources,
        indices,
        profile="deep",
        verification="source_reviewed",
    )
