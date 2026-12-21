"""Independent portal publication material and Copy invariants."""

import hashlib
import json
from uuid import uuid4

import pytest
from agent.experimental.artifact_authority import ArtifactAuthority
from agent.experimental.durable_research import DurableResearchError, DurableRun
from agent.experimental.portal_copy import copy_markdown
from agent.experimental.portal_presentation import PortalCitation, PortalSource
from agent.experimental.portal_publication import (
    ask_publication,
    decode_ask_handoff,
    encode_ask_handoff,
)
from markdown_it import MarkdownIt


def test_copy_spaced_citations_preserves_nested_fences_and_wins_reference_collision():
    first = "https://example.test/a(b)?q=1&a=2"
    second = "https://example.test/b"
    sources = (
        PortalSource(
            url=first, title="Guide [v2]", snapshot_id="s-1", availability="retained"
        ),
        PortalSource(
            url=second, title=None, snapshot_id="s-2", availability="retained"
        ),
    )
    citations = tuple(
        PortalCitation(
            index=i, source_index=i, url=source.url, snapshot_id=source.snapshot_id
        )
        for i, source in enumerate(sources, 1)
    )
    code = "- ```text\n  before\n\n  [1][2]\n  ```\n"
    accepted = "[1]: <https://example.test/incorrect>\n\nFindings [1][2].\n\n" + code
    copied = copy_markdown(accepted, sources, citations)
    assert code in copied
    assert "Findings [1] [2]." in copied
    assert copied.startswith(f"[1]: <{first}>\n[2]: <{second}>\n\n")
    links = [
        child.attrGet("href")
        for token in MarkdownIt("commonmark").parse(copied)
        for child in token.children or ()
        if child.type == "link_open"
    ]
    assert links == [first, second, first, second]


def test_copy_closes_unterminated_fence_without_changing_literal_code():
    url = "https://example.test/"
    source = PortalSource(
        url=url, title="Guide", snapshot_id="s-1", availability="retained"
    )
    citation = PortalCitation(index=1, source_index=1, url=url, snapshot_id="s-1")
    answer = "Finding [1].\n\n```text\n[1][1]"
    copied = copy_markdown(answer, (source,), (citation,))
    assert copied.startswith(answer + "\n```\n\n## Sources")
    assert copied.endswith(f"[1]: <{url}>")


@pytest.mark.parametrize("policy", ["durable-ask/1", "durable-ask/2"])
def test_ask_publication_is_deterministic_and_has_no_reviewed_artifacts(policy):
    run = str(uuid4())
    admitted = DurableRun.from_record(
        {
            "run_id": run,
            "scope_id": "portal-owner:v1:test",
            "request_digest": "request",
            "state": "running",
            "owner_generation": 1,
            "created_at_ms": 1_800_000_000_000,
            "retry_deadline_ms": 1_800_000_001_000,
            "payload": {"objective": "Original question", "policy_version": policy},
        }
    )
    url = "https://example.test/source"
    exact = "Citation-worthy **source bytes**.\n"
    unselected = "https://example.test/extra"
    extra = "Captured but outside the synthesis context.\n"
    result = {
        "answer": "Exact answer [1].\n",
        "sources": [{"url": url, "title": "Original title"}],
        "citations": [{"index": 1, "url": url}],
        "source_contents": {url: exact, unselected: extra},
        "source_acquired_at": dict.fromkeys(
            (url, unselected), "2026-12-18T22:00:00+00:00"
        ),
        "evidence_coverage": {
            "acquisition": {"candidates": 4, "captured": 2}
            if policy == "durable-ask/1"
            else {"candidates": 4, "captured": 2, "unconfirmed": 1, "skipped": 1}
        },
        "evidence_outcome": "citation_validated",
    }
    ready = ask_publication(admitted, result)
    assert ready == ask_publication(admitted, result)
    assert ready.manifest.policy_version == policy
    assert ready.draft.answer_markdown == result["answer"]
    assert ready.draft.copy_markdown.endswith(f"[1]: <{url}>")
    snapshot = ready.draft.citations[0].snapshot_id
    extra_snapshot = ready.draft.sources[1].snapshot_id
    assert ready.draft.citations[0].index == 1
    assert ready.draft.sources[0].title == "Original title"
    assert ready.evidence == {
        snapshot: (exact.encode(), "text/markdown"),
        extra_snapshot: (extra.encode(), "text/markdown"),
    }
    assert (
        json.loads(ready.knowledge)["context"]["snapshots"][0]["snapshot_id"]
        == snapshot
    )
    lean = ask_publication(admitted, result, include_evidence=False)
    handoff = encode_ask_handoff(lean)
    assert exact.strip() not in handoff and extra.strip() not in handoff
    receipts = {
        f"ask:scrape:{hashlib.sha256(source_url.encode()).hexdigest()}:browser": {
            "received_at": result["source_acquired_at"][source_url],
            "response": {"data": {"markdown": markdown}},
        }
        for source_url, markdown in result["source_contents"].items()
    }
    assert decode_ask_handoff(handoff, receipts) == ready
    if policy == "durable-ask/1":
        assert "evidence_coverage" not in handoff
    else:
        reconstructed = json.loads(handoff)
        assert (
            reconstructed["presentation"]["evidence_coverage"]
            == result["evidence_coverage"]
        )
        reconstructed["presentation"]["evidence_coverage"]["acquisition"]["skipped"] = 0
        with pytest.raises(DurableResearchError, match="acquisition coverage changed"):
            decode_ask_handoff(json.dumps(reconstructed), receipts)
    with pytest.raises(DurableResearchError, match="receipt unavailable"):
        decode_ask_handoff(handoff, {})
    manifest = ready.manifest.model_dump_json().encode()
    assert ArtifactAuthority._validate(manifest, {}, ask=True)[1] == ()
    with pytest.raises(ValueError, match="Ask publications cannot include"):
        ArtifactAuthority._validate(
            manifest, {"summary": ("s", b"unexpected")}, ask=True
        )
    with pytest.raises(ValueError, match="complete summary, analysis, and dossier"):
        ArtifactAuthority._validate(manifest, {})
    with pytest.raises(ValueError, match="ordered source rows"):
        ask_publication(
            admitted,
            {**result, "citations": [{"index": 1, "url": "https://other.test/"}]},
        )


def test_ask_without_evidence_retains_an_explicit_insufficiency():
    run = str(uuid4())
    admitted = DurableRun.from_record(
        {
            "run_id": run,
            "scope_id": "portal-owner:v1:test",
            "request_digest": "request",
            "state": "running",
            "owner_generation": 1,
            "created_at_ms": 1_800_000_000_000,
            "retry_deadline_ms": 1_800_000_001_000,
            "payload": {"objective": "Original question"},
        }
    )
    result = ask_publication(
        admitted,
        {
            "answer": "No relevant web pages found.",
            "sources": [],
            "citations": [],
            "source_contents": {},
            "evidence_coverage": {},
            "evidence_outcome": "insufficient",
        },
    )
    assert result.manifest.coverage == "insufficient"
    assert result.draft.verification == "insufficient_evidence"
    assert result.draft.copy_markdown == result.draft.answer_markdown
    assert not result.evidence
