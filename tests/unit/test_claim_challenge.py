import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from agent.exceptions import ProviderOutputError
from agent.experimental.answer_units import SourcePassage
from agent.experimental.knowledge import text_digest
from agent.experimental.knowledge_context import ContentReference
from agent.llm import LLMClient, LLMCompletion
from agent.research.claim_challenge import (
    CapturedEvidence,
    ChallengeBudget,
    ChallengePacket,
    ChallengeReceipt,
    ClaimProposal,
    EvidenceObligation,
)
from agent.research.claim_verifier import VerifierRoute, verify_challenge
from pydantic import ValidationError

SOURCE = "Édition notes: availability is limited to the preview."


def _capture(snapshot_id: str, text: str, quote: str) -> CapturedEvidence:
    start = text.index(quote)
    end = start + len(quote)
    digest = text_digest(text)
    return CapturedEvidence(
        content_ref=ContentReference(
            scope_id="fixture", research_id="run-1", snapshot_id=snapshot_id
        ),
        source_id="release-notes",
        content_digest=digest,
        normalization_version="markdown-1",
        origin_id="release-publisher",
        acquisition_ids=("base-query", "follow-up-query"),
        passages=(
            SourcePassage(
                passage_id=CapturedEvidence.passage_id(snapshot_id, digest, start, end),
                snapshot_id=snapshot_id,
                start=start,
                end=end,
                quote=quote,
                quote_digest=text_digest(quote),
            ),
        ),
    )


@pytest.fixture
def packet() -> ChallengePacket:
    return ChallengePacket(
        scope_id="fixture",
        research_id="run-1",
        claim_id="availability",
        claim_revision=1,
        proposal=ClaimProposal(
            claim="The feature is available only in preview.",
            relevance="Availability changes the adoption decision.",
            alternatives=("The feature is generally available.",),
            disconfirming_or_narrowing_evidence="A later general-availability release.",
            obligation=EvidenceObligation(
                authority="Versioned release notes",
                temporal_scope="Current release",
                applicability="All deployment environments",
                independence="Syndicated copies count once.",
            ),
        ),
        policy_version="shadow-1",
        budget=ChallengeBudget(
            search_queries=2,
            fetch_attempts=4,
            scrape_credits=4,
            model_attempts=2,
            elapsed_ms=20_000,
        ),
        evidence=(_capture("snapshot-1", SOURCE, "limited to the preview"),),
    )


@pytest.mark.parametrize(
    ("state", "use_evidence"),
    [("working_hypothesis", False), ("supported", True), ("unresolved", False)],
)
def test_round_trip_preserves_state_and_binding(packet, state, use_evidence):
    capture = packet.evidence[0]
    capture.verify_retained_text(SOURCE)
    receipt = ChallengeReceipt(
        input_digest=packet.input_digest(),
        state=state,
        passage_ids=(capture.passages[0].passage_id,) if use_evidence else (),
        reason="Fixture assessment",
    )

    reloaded = ChallengePacket.model_validate_json(packet.model_dump_json())
    readback = ChallengeReceipt.model_validate_json(receipt.model_dump_json())
    readback.validate_for(reloaded)
    assert readback.state == state
    assert reloaded.evidence[0].acquisition_ids == ("base-query", "follow-up-query")
    assert reloaded.evidence[0].origin_id == "release-publisher"
    assert reloaded.input_digest() == packet.input_digest()


def test_assessment_cannot_follow_claim_or_capture_changes(packet):
    receipt = ChallengeReceipt(
        input_digest=packet.input_digest(),
        state="supported",
        passage_ids=(packet.evidence[0].passages[0].passage_id,),
        reason="Preview wording is supported.",
    )
    revised_claim = packet.proposal.model_copy(
        update={"claim": "Preview is limited to paid accounts."}
    )
    revised_capture = _capture(
        "snapshot-2", SOURCE + " See also the upgrade guide.", "limited to the preview"
    )
    assert revised_capture.passages[0].passage_id != receipt.passage_ids[0]
    for changes in (
        {"claim_revision": 2, "proposal": revised_claim},
        {"evidence": (revised_capture,)},
        {"policy_version": "shadow-2"},
    ):
        candidate = ChallengePacket.model_validate(packet.model_copy(update=changes))
        with pytest.raises(ValueError, match="exact challenge packet"):
            receipt.validate_for(candidate)


def test_rejects_out_of_scope_or_nonexistent_evidence(packet):
    source = packet.evidence[0]
    foreign_ref = source.content_ref.model_copy(update={"scope_id": "other"})
    foreign_source = source.model_copy(update={"content_ref": foreign_ref})
    with pytest.raises(ValidationError, match="crosses the packet"):
        ChallengePacket.model_validate(
            packet.model_copy(update={"evidence": (foreign_source,)})
        )

    receipt = ChallengeReceipt(
        input_digest=packet.input_digest(),
        state="supported",
        passage_ids=("foreign-passage",),
        reason="Unavailable passage",
    )
    with pytest.raises(ValueError, match="unavailable evidence"):
        receipt.validate_for(packet)
    with pytest.raises(ValueError, match="requires evidence"):
        receipt.model_copy(update={"passage_ids": ()}).validate_for(packet)


def test_retained_text_must_match_digest_and_exact_unicode_offsets(packet):
    capture = packet.evidence[0]
    with pytest.raises(ValueError, match="retained source digest mismatch"):
        capture.verify_retained_text(SOURCE.replace("É", "E"))

    original = capture.passages[0]
    quote = "X" + original.quote[1:]
    forged = SourcePassage.model_validate(
        original.model_copy(update={"quote": quote, "quote_digest": text_digest(quote)})
    )
    forged_capture = CapturedEvidence.model_validate(
        capture.model_copy(update={"passages": (forged,)})
    )
    with pytest.raises(ValueError, match="retained offsets"):
        forged_capture.verify_retained_text(SOURCE)


def test_planner_cannot_supply_execution_authority(packet):
    raw = packet.proposal.model_dump(mode="json")
    raw["budget"] = {"search_queries": 100}
    with pytest.raises(ValidationError, match="Extra inputs"):
        ClaimProposal.model_validate_json(json.dumps(raw))


def _verifier(packet, *, model="actual-verifier", verdict="supported", span_id=None):
    llm = AsyncMock(spec=LLMClient)
    llm.model = "verification-alias"
    span_id = span_id or packet.evidence[0].passages[0].passage_id
    llm.generate_with_provenance.return_value = LLMCompletion(
        json.dumps(
            {
                "schema_version": "claim-challenge-verdict/1",
                "verdict": verdict,
                "evidence_span_ids": [span_id],
                "contradiction_span_ids": [],
                "confidence": 92,
                "reason": "The retained release note limits availability.",
            }
        ),
        resolved_model=model,
    )
    return llm


@pytest.mark.asyncio
async def test_verifier_is_blinded_and_cites_only_the_admitted_packet(packet):
    llm = _verifier(packet)
    receipt = await verify_challenge(
        llm,
        packet,
        route=VerifierRoute(name="independent-route", expected_model="actual-verifier"),
        generator_models=frozenset({"planner-model", "generator-model"}),
    )
    sent = json.loads(llm.generate_with_provenance.call_args.kwargs["user_prompt"])
    assert set(sent) == {"claim", "obligation", "evidence"}
    assert sent["evidence"] == [
        {
            "span_id": packet.evidence[0].passages[0].passage_id,
            "text": "limited to the preview",
            "origin_id": "release-publisher",
        }
    ]
    assert receipt.input_digest == packet.input_digest()
    assert receipt.status == "assessed"
    assert receipt.resolved_model == "actual-verifier"
    assert receipt.assessment is not None and receipt.assessment.verdict == "supported"
    llm.generate_with_provenance.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "verdict", "span_id", "expected"),
    [
        ("actual-verifier", "supported", "unknown", "invalid_output"),
        ("actual-verifier", "contradicted", None, "invalid_output"),
        (None, "supported", None, "not_independent"),
        ("generator-model", "supported", None, "not_independent"),
    ],
)
async def test_verifier_cannot_promote_invalid_or_fallback_results(
    packet, model, verdict, span_id, expected
):
    llm = _verifier(packet, model=model, verdict=verdict, span_id=span_id)
    receipt = await verify_challenge(
        llm,
        packet,
        route=VerifierRoute(name="independent-route", expected_model="actual-verifier"),
        generator_models=frozenset({"generator-model"}),
    )
    assert receipt.status == expected
    assert receipt.resolved_model == model
    assert receipt.assessment is None


@pytest.mark.asyncio
async def test_verifier_skips_a_shared_route_and_reports_a_provider_failure(packet):
    llm = _verifier(packet)
    llm.generate_with_provenance.side_effect = ProviderOutputError(detail="unavailable")
    route = VerifierRoute(name="independent-route", expected_model="actual-verifier")
    shared = await verify_challenge(
        llm, packet, route=route, generator_models=frozenset({"actual-verifier"})
    )
    assert shared.status == "not_independent"
    llm.generate_with_provenance.assert_not_awaited()
    failed = await verify_challenge(
        llm, packet, route=route, generator_models=frozenset({"generator-model"})
    )
    assert failed.status == "provider_failure"
    assert failed.assessment is None
    llm.generate_with_provenance.assert_awaited_once()


@pytest_asyncio.fixture
async def verifier_transport():
    client = LLMClient(base_url="http://llm.test/v1", model="verification-alias")
    try:
        yield client
    finally:
        await client.close()


class TestLLMCompletionProvenance:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("model", "expected"),
        [("actual-model", "actual-model"), (None, None), ({}, None), (" ", None)],
    )
    async def test_reports_only_the_provider_model(
        self, verifier_transport, model, expected
    ):
        response = httpx.Response(
            200,
            json={
                "model": model,
                "choices": [
                    {"message": {"content": "result"}, "finish_reason": "stop"}
                ],
            },
        )
        with patch.object(verifier_transport._client, "post", return_value=response):
            result = await verifier_transport.generate_with_provenance(
                "system", "question"
            )
            assert await verifier_transport.generate("system", "question") == "result"
        assert result.content == "result"
        assert result.resolved_model == expected

    @pytest.mark.asyncio
    async def test_provider_error_does_not_log_the_response_body(
        self, verifier_transport, caplog
    ):
        response = httpx.Response(500, text="private shadow material")
        with patch.object(verifier_transport._client, "post", return_value=response):
            with pytest.raises(ProviderOutputError):
                await verifier_transport.generate_with_provenance("system", "question")
        assert "LLM API error 500" in caplog.text
        assert "private shadow material" not in caplog.text
