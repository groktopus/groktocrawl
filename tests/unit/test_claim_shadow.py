import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest
from agent.experimental.knowledge import text_digest
from agent.experimental.source_scope import SourceScope
from agent.llm import LLMClient, LLMCompletion
from agent.research.claim_challenge import ChallengeBudget, ClaimProposal
from agent.research.claim_retrieval import (
    MAX_QUERY_CHARS,
    FollowupCapture,
    challenge_queries,
)
from agent.research.claim_shadow import (
    ShadowAdapters,
    ShadowJob,
    assess_prepared_fixed_packets,
    run_shadow_challenge,
)
from agent.research.claim_shadow_store import read_shadow_receipt, write_shadow_receipt
from agent.research.claim_verifier import VerifierRoute
from agent.searxng_client import SearchHealth

from scripts.m13_fixed_control import run_fixed_control
from scripts.run_m13_claim_shadow import open_shadow_adapters

PREVIEW_NOTE = "Version 2 remains in preview and is limited to selected tenants."
BASELINE = "The vendor's announcement says Version 2 is available."
QUESTION = "Is Version 2 generally available?"
PROPOSAL = {
    "claim": "Version 2 is generally available.",
    "relevance": "Availability determines who can adopt the release.",
    "alternatives": ["Version 2 is available by invitation."],
    "disconfirming_or_narrowing_evidence": "Versioned preview notes with an exception.",
    "obligation": {
        "authority": "Release notes",
        "temporal_scope": "Version 2",
        "applicability": "All eligible tenants",
        "independence": "Track the publisher.",
    },
}


@pytest.fixture
def job():
    return ShadowJob(
        objective=QUESTION,
        scope_id="fixture",
        research_id="isolated-run",
        policy_version="shadow-v1",
        source_scope=SourceScope(),
        baseline_captures=(
            FollowupCapture(
                "https://example.test/announcements",
                BASELINE,
                "first-pass",
                text_digest(BASELINE),
                search_ids=["initial-search"],
            ),
        ),
        budget=ChallengeBudget(
            search_queries=1,
            fetch_attempts=1,
            scrape_credits=1,
            model_attempts=2,
            elapsed_ms=5_000,
        ),
        arm="targeted_followup",
        ordinary_queries=("Version 2 overview",),
    )


@pytest.fixture
def adapters():
    planner = AsyncMock(spec=LLMClient)
    planner.model = "planner-alias"
    planner.generate_with_provenance.return_value = LLMCompletion(
        json.dumps(
            {"schema_version": "claim-challenge-proposals/1", "proposals": [PROPOSAL]}
        ),
        resolved_model="planner-actual",
        input_tokens=11,
        output_tokens=7,
    )
    verifier = AsyncMock(spec=LLMClient)
    verifier.model = "verifier-alias"

    async def assess(**kwargs):
        packet = json.loads(kwargs["user_prompt"])
        assert set(packet) == {"claim", "obligation", "evidence"}
        decisive = [
            e["span_id"] for e in packet["evidence"] if "selected tenants" in e["text"]
        ]
        return LLMCompletion(
            json.dumps(
                {
                    "schema_version": "claim-challenge-verdict/1",
                    "verdict": "contradicted" if decisive else "insufficient",
                    "evidence_span_ids": decisive,
                    "contradiction_span_ids": decisive,
                    "confidence": 90,
                    "reason": "Release scope checked against the available evidence.",
                }
            ),
            resolved_model="verifier-actual",
            input_tokens=13,
            output_tokens=5,
        )

    async def search(query, _limit):
        url = "https://example.test/announcements"
        if "exception" in query:
            url = "https://example.test/release-notes"
        return [{"url": url}], SearchHealth()

    async def fetch(_url):
        return {"success": True, "data": {"markdown": PREVIEW_NOTE}}

    verifier.generate_with_provenance.side_effect = assess
    return ShadowAdapters(
        planner=planner,
        verifier=verifier,
        verifier_route=VerifierRoute(
            name="isolated-review", expected_model="verifier-actual"
        ),
        search=AsyncMock(side_effect=search),
        fetch=AsyncMock(side_effect=fetch),
    )


def test_targeted_query_preserves_both_long_fields_within_search_limit():
    subject = "Version 2 is generally available "
    scope_cue = "Release notes for invitation-only tenants "
    proposal = ClaimProposal.model_validate_json(
        json.dumps(
            PROPOSAL
            | {
                "claim": subject * 12,
                "disconfirming_or_narrowing_evidence": scope_cue * 12,
            }
        )
    )

    primary, *_ = challenge_queries(proposal)

    assert len(primary) <= MAX_QUERY_CHARS
    assert primary.startswith(subject)
    assert scope_cue.strip() in primary
    assert "correction exception effective date" not in primary


@pytest.mark.asyncio
async def test_targeted_followup_spends_first_search_on_the_planners_evidence_cue(
    job, adapters
):
    result = await run_shadow_challenge(job, adapters)

    adapters.search.assert_awaited_once_with(
        f"{PROPOSAL['claim']} {PROPOSAL['disconfirming_or_narrowing_evidence']}",
        8,
    )
    assert result.followup is not None
    assert result.followup.queries_started == 1
    assert result.assessments[0].finding.disposition == "contradicted"


@pytest.mark.asyncio
@pytest.mark.parametrize("attempts", [2, 3])
async def test_combined_verifiers_overlap_within_reserved_allowance(
    job, adapters, attempts
):
    second_claim = "Every tenant can enable Version 2."
    planner = adapters.planner.generate_with_provenance
    planner.return_value = LLMCompletion(
        json.dumps(
            {
                "schema_version": "claim-challenge-proposals/1",
                "proposals": [PROPOSAL, PROPOSAL | {"claim": second_claim}],
            }
        ),
        resolved_model="planner-actual",
    )
    verifier = adapters.verifier.generate_with_provenance
    assess = verifier.side_effect
    second_finished = asyncio.Event()
    completion_order = []

    async def coordinate(**kwargs):
        claim = json.loads(kwargs["user_prompt"])["claim"]
        if claim == PROPOSAL["claim"] and attempts == 3:
            await asyncio.wait_for(second_finished.wait(), timeout=1)
        reply = await assess(**kwargs)
        completion_order.append(claim)
        if claim == second_claim:
            second_finished.set()
        return reply

    verifier.side_effect = coordinate
    result = await run_shadow_challenge(
        replace(job, budget=job.budget.model_copy(update={"model_attempts": attempts})),
        adapters,
        parallel_verification=True,
    )

    assert result.model_attempts_reserved == attempts
    assert verifier.await_count == attempts - 1
    assert completion_order == (
        [second_claim, PROPOSAL["claim"]] if attempts == 3 else [PROPOSAL["claim"]]
    )
    expected = [PROPOSAL["claim"], second_claim][: attempts - 1]
    assert [item.finding.original_claim for item in result.assessments] == expected
    assert all(
        item.finding.disposition == "contradicted" for item in result.assessments
    )
    assert result.outcome == ("complete" if attempts == 3 else "budget")


@pytest.mark.asyncio
async def test_combined_verifier_deadline_cancels_pending_and_retains_finished(
    job, adapters
):
    second_claim = "Every tenant can enable Version 2."
    adapters.planner.generate_with_provenance.return_value = LLMCompletion(
        json.dumps(
            {
                "schema_version": "claim-challenge-proposals/1",
                "proposals": [PROPOSAL, PROPOSAL | {"claim": second_claim}],
            }
        ),
        resolved_model="planner-actual",
    )
    verifier = adapters.verifier.generate_with_provenance
    assess = verifier.side_effect
    cancelled = asyncio.Event()

    async def coordinate(**kwargs):
        if json.loads(kwargs["user_prompt"])["claim"] == second_claim:
            return await assess(**kwargs)
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    verifier.side_effect = coordinate
    result = await run_shadow_challenge(
        replace(
            job,
            budget=job.budget.model_copy(
                update={"model_attempts": 3, "elapsed_ms": 250}
            ),
        ),
        adapters,
        parallel_verification=True,
    )

    assert result.outcome == "deadline"
    assert cancelled.is_set()
    assert result.model_attempts_reserved == 3
    assert verifier.await_count == 2
    (assessment,) = result.assessments
    assert assessment.finding.original_claim == second_claim
    assert assessment.finding.disposition == "contradicted"


@pytest.mark.asyncio
async def test_paired_shadow_arms_share_input_and_detect_a_targeted_contradiction(
    job, adapters
):
    targeted = await run_shadow_challenge(job, adapters)
    ordinary = await run_shadow_challenge(
        replace(job, arm="ordinary_followup"), adapters, shared_plan=targeted.plan
    )
    assert targeted.outcome == ordinary.outcome == "complete"
    assert targeted.followup is not None and ordinary.followup is not None
    assert targeted.followup.queries_started == ordinary.followup.queries_started == 1
    assert targeted.followup.fetch_attempts == 1
    assert ordinary.followup.fetch_attempts == 0
    assert targeted.model_attempts_reserved == 2
    assert targeted.plan is not None
    assert targeted.plan.input_tokens == 11
    assert targeted.assessments[0].attempt.output_tokens == 5
    assert ordinary.model_attempts_reserved == 1
    assert ordinary.used_shared_plan
    assert targeted.assessments[0].finding.disposition == "contradicted"
    assert targeted.assessments[0].finding.passages[0].quote == PREVIEW_NOTE
    assert ordinary.assessments[0].finding.disposition == "unresolved"
    adapters.planner.generate_with_provenance.assert_awaited_once()
    assert job.baseline_captures[0].discovered_urls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("markdown", "fetch_outcome", "disposition"),
    [
        (
            "The July notice corrects the June announcement: access is limited to selected tenants until September.",
            "captured",
            "contradicted",
        ),
        (BASELINE, "reused", "unresolved"),
    ],
)
async def test_date_scope_correction_distinguishes_new_and_duplicate_evidence(
    job, adapters, markdown, fetch_outcome, disposition
):
    note_url = "https://example.test/release-notes"
    dated_proposal = PROPOSAL | {
        "obligation": PROPOSAL["obligation"]
        | {"temporal_scope": "July after the June announcement"},
    }
    adapters.planner.generate_with_provenance.return_value = LLMCompletion(
        json.dumps(
            {
                "schema_version": "claim-challenge-proposals/1",
                "proposals": [dated_proposal],
            }
        ),
        resolved_model="planner-actual",
    )
    adapters.fetch.return_value = {"success": True, "data": {"markdown": markdown}}
    adapters.fetch.side_effect = None

    result = await run_shadow_challenge(job, adapters)

    assert result.followup.fetch_outcomes == {note_url: fetch_outcome}
    assert result.followup.fetch_attempts == result.followup.credits_used == 1
    (assessment,) = result.assessments
    assert assessment.finding.disposition == disposition
    assert (
        assessment.packet.proposal.obligation.temporal_scope
        == "July after the June announcement"
    )
    if disposition == "contradicted":
        (passage,) = assessment.finding.passages
        assert passage.quote == markdown
        (capture,) = result.followup.captures
        assert passage.content_ref.snapshot_id == capture.snapshot_id
        assert capture.text[passage.start : passage.end] == markdown
    else:
        assert not result.followup.captures
        assert not assessment.finding.passages


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        (httpx.ReadTimeout, "Scraper request timed out"),
        (httpx.ConnectError, "Scraper request failed"),
    ],
)
async def test_shadow_fetch_failure_omits_source_details(
    exception, expected, monkeypatch, caplog
):
    for name, value in {
        "VERIFIER_ROUTE": "fixture",
        "VERIFIER_RESOLVED_MODEL": "fixture-review",
        "VERIFIER_URL": "http://verifier.test/v1",
        "VERIFIER_MODEL": "fixture-review",
        "PLANNER_URL": "http://planner.test/v1",
        "PLANNER_MODEL": "fixture-planner",
        "SEARCH_URL": "http://search.test",
        "SCRAPER_URL": "http://scraper.test",
    }.items():
        monkeypatch.setenv(f"GROKTOCRAWL_SHADOW_{name}", value)
    shadow_url = "https://fixture.test/shadow-only-marker"

    async def post(_client, _url, *, json):
        assert json == {"url": shadow_url, "lightweight_only": True}
        raise exception(f"Fixture transport failed while fetching {shadow_url}")

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    async with open_shadow_adapters() as scoped_adapters:
        result = await scoped_adapters.fetch(shadow_url)

    assert result == {"success": False, "error": expected}
    assert "Isolated scraper request" in caplog.text
    assert shadow_url not in caplog.text


@pytest.mark.asyncio
async def test_reused_plan_cannot_cross_to_a_different_first_pass_input(job, adapters):
    fixed = await run_shadow_challenge(replace(job, arm="fixed_packet"), adapters)
    with pytest.raises(ValueError, match="different first-pass input"):
        await run_shadow_challenge(
            replace(job, objective="different question"),
            adapters,
            shared_plan=fixed.plan,
        )
    adapters.search.assert_not_awaited()
    adapters.fetch.assert_not_awaited()
    adapters.verifier.generate_with_provenance.assert_awaited_once()


@pytest.mark.asyncio
async def test_model_budget_and_unknown_generator_never_produce_support(job, adapters):
    capped = await run_shadow_challenge(
        replace(
            job,
            arm="fixed_packet",
            budget=job.budget.model_copy(update={"model_attempts": 1}),
        ),
        adapters,
    )
    assert capped.outcome == "budget"
    assert capped.assessments == []
    adapters.verifier.generate_with_provenance.assert_not_awaited()

    assert capped.plan is not None
    unknown = await run_shadow_challenge(
        replace(job, arm="fixed_packet"),
        adapters,
        shared_plan=capped.plan.model_copy(update={"resolved_model": None}),
    )
    assert unknown.assessments[0].finding.disposition == "unresolved"
    adapters.verifier.generate_with_provenance.assert_not_awaited()


@pytest.mark.asyncio
async def test_global_deadline_excludes_partial_decisions(job, adapters):
    async def stall(*args):
        await asyncio.Future()

    adapters.search.side_effect = stall
    result = await run_shadow_challenge(
        replace(job, budget=job.budget.model_copy(update={"elapsed_ms": 40})), adapters
    )
    assert result.outcome == "deadline"
    assert result.assessments == []
    adapters.verifier.generate_with_provenance.assert_not_awaited()


@pytest.mark.asyncio
async def test_private_shadow_receipt_round_trips_exact_passages(
    job, adapters, tmp_path
):
    from agent.research.claim_shadow_store import (
        read_shadow_receipt,
        write_shadow_receipt,
    )

    directory = tmp_path / "shadow"
    directory.mkdir(mode=0o700)
    result = await run_shadow_challenge(job, adapters)
    stored = write_shadow_receipt(directory, job, result)

    bundle = read_shadow_receipt(
        directory, scope_id=job.scope_id, research_id=job.research_id, arm=job.arm
    )
    assert bundle.result.assessments[0].finding.passages[0].quote == PREVIEW_NOTE
    assert bundle.job.baseline_captures[0].digest == text_digest(BASELINE)
    assert stored.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        write_shadow_receipt(directory, job, result)
    with pytest.raises(FileNotFoundError):
        read_shadow_receipt(
            directory,
            scope_id="another-scope",
            research_id=job.research_id,
            arm=job.arm,
        )
    assert list(directory.iterdir()) == [stored]


@pytest.mark.asyncio
async def test_receipt_rejects_nonprivate_store_or_changed_capture(
    job, adapters, tmp_path
):
    from agent.research.claim_shadow_store import (
        read_shadow_receipt,
        write_shadow_receipt,
    )

    directory = tmp_path / "shadow"
    directory.mkdir(mode=0o755)
    result = await run_shadow_challenge(job, adapters)
    with pytest.raises(PermissionError, match="private"):
        write_shadow_receipt(directory, job, result)

    directory.chmod(0o700)
    stored = write_shadow_receipt(directory, job, result)
    assert stored.read_text().count(PREVIEW_NOTE) >= 1
    payload = json.loads(stored.read_text())
    payload["result"]["followup"]["captures"][0]["text"] = "Replaced source bytes."
    stored.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="does not match its digest"):
        read_shadow_receipt(
            directory, scope_id=job.scope_id, research_id=job.research_id, arm=job.arm
        )


@pytest.mark.parametrize("prepare_first", [False, True])
@pytest.mark.parametrize("verifier_format", [None, "json_schema_passage_roles"])
@pytest.mark.parametrize("planner_format", [None, "json_schema"])
def test_shadow_command_uses_fixture_services_and_preserves_dispatch_custody(
    job, tmp_path, monkeypatch, prepare_first, planner_format, verifier_format
):
    import os
    import subprocess
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit

    from agent.research.claim_baseline import BaselineAllocation
    from agent.research.claim_shadow_store import (
        read_baseline_preparation,
        read_shadow_receipt,
    )
    from agent.research.prompts import QUERY_INTELLIGENCE_SYSTEM_PROMPT
    from pydantic import TypeAdapter

    requests = []

    class Fixture(BaseHTTPRequestHandler):
        def respond(self, payload):
            content = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_args):
            pass

        def do_GET(self):
            parsed = urlsplit(self.path)
            requests.append(parsed.path)
            query = parse_qs(parsed.query).get("q", [""])[0]
            slug = (
                "announcements"
                if query in {"initial query", "ordinary gap"}
                else "release-notes"
            )
            self.respond({"results": [{"url": f"https://example.test/{slug}"}]})

        def do_POST(self):
            requests.append(self.path)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/scrape":
                targeted = body["url"].endswith("/release-notes")
                if targeted:
                    assert body["lightweight_only"] is True
                self.respond(
                    {
                        "success": True,
                        "data": {"markdown": PREVIEW_NOTE if targeted else BASELINE},
                    }
                )
                return
            if body["model"] == "baseline-alias":
                instructions = body["messages"][0]["content"]
                if instructions == QUERY_INTELLIGENCE_SYSTEM_PROMPT:
                    response = json.dumps(
                        {
                            "focused_queries": ["initial query"],
                            "research_strategy": "deep",
                        }
                    )
                elif instructions.startswith("You are a research gap analyzer."):
                    response = json.dumps({"topics": ["ordinary gap"]})
                else:
                    response = "The public announcement is the available record [1]."
                self.respond(
                    {
                        "model": "baseline-actual",
                        "choices": [
                            {"message": {"content": response}, "finish_reason": "stop"}
                        ],
                    }
                )
                return
            if body["model"] == "planner-alias":
                response_format = body["response_format"]
                assert response_format["type"] == (planner_format or "json_object")
                if planner_format:
                    assert response_format["json_schema"]["strict"] is True
                output = {
                    "schema_version": "claim-challenge-proposals/1",
                    "proposals": [PROPOSAL],
                }
                resolved = "planner-actual"
            else:
                content = json.loads(body["messages"][-1]["content"])
                passage = next(
                    e for e in content["evidence"] if "selected tenants" in e["text"]
                )
                output = {
                    "schema_version": "claim-challenge-verdict/1",
                    "verdict": "contradicted",
                    "evidence_span_ids": [passage["span_id"]],
                    "contradiction_span_ids": [passage["span_id"]],
                    "confidence": 91,
                    "reason": "The release note limits availability.",
                }
                if verifier_format:
                    response_format = body["response_format"]
                    schema = response_format["json_schema"]["schema"]["properties"]
                    roles = {
                        item["span_id"]: (
                            "refutes_claim" if item is passage else "unused"
                        )
                        for item in content["evidence"]
                    }
                    assert response_format["type"] == "json_schema"
                    assert schema["passage_roles"]["required"] == list(roles)
                    output.pop("evidence_span_ids")
                    output.pop("contradiction_span_ids")
                    output.update(
                        schema_version="claim-challenge-passage-verdict/3",
                        passage_roles=roles,
                    )
                resolved = "verifier-actual"
            self.respond(
                {
                    "model": resolved,
                    "choices": [
                        {
                            "message": {"content": json.dumps(output)},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 15, "completion_tokens": 5},
                }
            )

    directory = tmp_path / "receipts"
    directory.mkdir(mode=0o700)
    case_path = tmp_path / "approved-case.json"
    allocation = BaselineAllocation(
        schema_version="claim-baseline-allocation/1",
        objective=job.objective,
        scope_id=job.scope_id,
        research_id=job.research_id,
        policy_version=job.policy_version,
        total_searches=2,
        total_credits=2,
        deadline_ms=5000,
        followup=job.budget,
    )
    if prepare_first:
        case_path.write_text(allocation.model_dump_json())
    else:
        case_path.write_bytes(TypeAdapter(ShadowJob).dump_json(job))
    script = Path(__file__).resolve().parents[2] / "scripts/run_m13_claim_shadow.py"
    command = (
        sys.executable,
        str(script),
        "--case",
        str(case_path),
        "--receipt-dir",
        str(directory),
    )

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        config = {
            "BASELINE_URL": f"{address}/v1",
            "BASELINE_MODEL": "baseline-alias",
            "PLANNER_URL": f"{address}/v1",
            "PLANNER_MODEL": "planner-alias",
            "VERIFIER_URL": f"{address}/v1",
            "VERIFIER_MODEL": "verifier-alias",
            "VERIFIER_ROUTE": "fixture-route",
            "VERIFIER_RESOLVED_MODEL": "verifier-actual",
            "SEARCH_URL": address,
            "SCRAPER_URL": address,
        }
        for name, value in config.items():
            monkeypatch.setenv(f"GROKTOCRAWL_SHADOW_{name}", value)
        if planner_format is None:
            monkeypatch.delenv(
                "GROKTOCRAWL_SHADOW_PLANNER_RESPONSE_FORMAT", raising=False
            )
        else:
            monkeypatch.setenv(
                "GROKTOCRAWL_SHADOW_PLANNER_RESPONSE_FORMAT", planner_format
            )
        monkeypatch.setenv("GROKTOCRAWL_SHADOW_BASELINE_KEY", "fixture")
        monkeypatch.setenv("GROKTOCRAWL_SHADOW_PLANNER_KEY", "fixture")
        if verifier_format is None:
            monkeypatch.delenv(
                "GROKTOCRAWL_SHADOW_VERIFIER_RESPONSE_FORMAT", raising=False
            )
        else:
            monkeypatch.setenv(
                "GROKTOCRAWL_SHADOW_VERIFIER_RESPONSE_FORMAT", verifier_format
            )
        monkeypatch.setenv("GROKTOCRAWL_SHADOW_VERIFIER_KEY", "fixture")
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            if prepare_first:
                prepared = subprocess.run(
                    (*command, "--prepare-baseline"),
                    env=os.environ.copy(),
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                assert prepared.returncode == 0, prepared.stderr
                assert prepared.stdout == "Shadow trial recorded (complete).\n"
                baseline = read_baseline_preparation(directory, allocation)
                assert baseline.ordinary_job is not None
                assert baseline.ordinary_job.ordinary_queries == ("ordinary gap",)
                assert baseline.ordinary_job.baseline_captures[0].text == BASELINE
                assert baseline.ordinary_job.budget.search_queries == 1
                assert [call.stage for call in baseline.provider_calls] == [
                    "plan",
                    "gap_detection",
                    "synthesis",
                ]
                assert all(
                    call.resolved_model == "baseline-actual"
                    for call in baseline.provider_calls
                )
                assert all(
                    call.outcome == "success" for call in baseline.provider_calls
                )
                command = (*command, "--prepared-arm", "targeted_followup")
            result = subprocess.run(
                command,
                env=os.environ.copy(),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert result.returncode == 0, result.stderr
            assert result.stdout == "Shadow trial recorded (complete).\n"
            reused = subprocess.run(
                command,
                env=os.environ.copy(),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert reused.returncode == 2
            assert "FileExistsError" in reused.stderr
        finally:
            server.shutdown()
            thread.join(timeout=3)

    baseline_requests = (
        [
            "/v1/chat/completions",
            "/search",
            "/scrape",
            "/v1/chat/completions",
            "/search",
            "/v1/chat/completions",
        ]
        if prepare_first
        else []
    )
    assert requests == [
        *baseline_requests,
        "/v1/chat/completions",
        "/search",
        "/scrape",
        "/v1/chat/completions",
    ]
    receipt = read_shadow_receipt(
        directory, scope_id=job.scope_id, research_id=job.research_id, arm=job.arm
    )
    assert receipt.result.assessments[0].finding.disposition == "contradicted"
    assert receipt.result.assessments[0].attempt.output_tokens == 5


@pytest.mark.asyncio
async def test_fixed_control_receives_exact_treatment_packet_and_cannot_redispatch(
    job, adapters, tmp_path
):
    fixed_job = replace(job, arm="fixed_packet")
    prepared = await run_shadow_challenge(fixed_job, adapters, prepare_only=True)
    adapters.verifier.generate_with_provenance.assert_not_awaited()
    bundle_path = write_shadow_receipt(tmp_path, fixed_job, prepared, preparation=True)
    assert bundle_path.is_file()
    bundle = read_shadow_receipt(
        tmp_path,
        scope_id=fixed_job.scope_id,
        research_id=fixed_job.research_id,
        arm="fixed_packet",
        preparation=True,
    )
    incumbent = AsyncMock(spec=LLMClient)
    incumbent.generate_with_provenance.return_value = LLMCompletion(
        "The supplied announcement does not establish general availability.",
        resolved_model="incumbent",
    )

    directory = tmp_path / "control"
    assert await run_fixed_control(bundle, incumbent, directory) == "complete"
    treatment = await assess_prepared_fixed_packets(fixed_job, bundle.result, adapters)
    adapters.planner.generate_with_provenance.assert_awaited_once()
    sent = incumbent.generate_with_provenance.call_args.kwargs["user_prompt"]
    assert (
        sent
        == adapters.verifier.generate_with_provenance.call_args.kwargs["user_prompt"]
    )
    assert set(json.loads(sent)) == {"claim", "obligation", "evidence"}
    receipt = json.loads((directory / "control.json").read_bytes())
    assert receipt["packet_digests"] == [treatment.assessments[0].packet.input_digest()]
    assert receipt["assessments"][0]["reported_model"] == "incumbent"
    with pytest.raises(FileExistsError):
        await run_fixed_control(bundle, incumbent, directory)
    incumbent.generate_with_provenance.assert_awaited_once()


@pytest.mark.asyncio
async def test_outer_deadline_retains_partial_followup_accounting(job, adapters):
    started = asyncio.Event()
    drained = asyncio.Event()

    async def slow_fetch(url):
        started.set()
        try:
            await asyncio.Future()
        finally:
            drained.set()

    search = AsyncMock(
        return_value=([{"url": "https://example.test/new"}], SearchHealth())
    )
    adapters = replace(adapters, fetch=slow_fetch, search=search)
    limited = replace(
        job,
        arm="ordinary_followup",
        budget=job.budget.model_copy(update={"elapsed_ms": 100}),
    )
    result = await run_shadow_challenge(limited, adapters)

    assert started.is_set() and drained.is_set()
    assert result.outcome == "deadline"
    assert result.followup is not None
    assert result.followup.stop_reason == "deadline"
    assert result.followup.queries_started == 1
    assert result.followup.fetch_attempts == result.followup.credits_used == 1


@pytest.mark.asyncio
async def test_frozen_component_plan_binds_input_and_does_not_dispatch_planner(
    job, adapters
):
    import hashlib

    from scripts.m13_frozen_component_plan import bind_frozen_component_plan

    raw = json.dumps(PROPOSAL).encode()
    plan = await bind_frozen_component_plan(job, raw, hashlib.sha256(raw).hexdigest())
    result = await run_shadow_challenge(job, adapters, shared_plan=plan)
    assert result.used_shared_plan
    assert result.plan == plan
    assert result.assessments
    assert result.assessments[0].attempt.status == "not_independent"
    trusted = await run_shadow_challenge(
        job, adapters, shared_plan=plan, non_model_generator=True
    )
    assert trusted.assessments[0].attempt.status == "assessed"
    same_model = plan.model_copy(update={"resolved_model": "verifier-actual"})
    rejected = await run_shadow_challenge(
        job, adapters, shared_plan=same_model, non_model_generator=True
    )
    assert rejected.assessments[0].attempt.status == "not_independent"
    adapters.planner.generate_with_provenance.assert_not_awaited()

    with pytest.raises(ValueError, match="sealed digest"):
        await bind_frozen_component_plan(
            job, raw + b" ", hashlib.sha256(raw).hexdigest()
        )
    labeled = json.dumps(PROPOSAL | {"expected_verdict": "supported"}).encode()
    with pytest.raises(ValueError):
        await bind_frozen_component_plan(
            job, labeled, hashlib.sha256(labeled).hexdigest()
        )
    changed = replace(job, objective="A different question?")
    with pytest.raises(ValueError, match="different first-pass input"):
        await run_shadow_challenge(changed, adapters, shared_plan=plan)


@pytest.mark.asyncio
async def test_frozen_component_preparation_is_independent_and_sealed(
    job, adapters, tmp_path, monkeypatch
):
    import hashlib
    from argparse import Namespace
    from contextlib import asynccontextmanager

    from agent.research.claim_baseline import BaselineAllocation, bind_shadow_baseline
    from agent.research.claim_retrieval import FirstPassSnapshot
    from agent.research.claim_shadow_store import write_baseline_preparation

    from scripts import run_m13_claim_shadow
    from scripts.prepare_m13_work_order import materialize

    order = {
        "schema_version": "m13-shadow-work-order/1",
        "purpose": "calibration",
        "scope_id": "fixture",
        "policy_version": "shadow-v1",
        "baseline_revision": "a" * 40,
        "candidate_revision": "b" * 40,
        "source_cutoff": "2026-11-01T00:00:00Z",
        "isolation_receipt_digest": "c" * 64,
        "total_searches": 2,
        "total_credits": 2,
        "deadline_ms": 10000,
        "reuse_combined_first_pass": True,
        "followup": {
            "search_queries": 1,
            "fetch_attempts": 1,
            "scrape_credits": 1,
            "model_attempts": 2,
            "elapsed_ms": 5000,
        },
        "cases": [
            {
                "case_id": "m13-000000000001",
                "question": QUESTION,
                "repetitions": 1,
                "component_proposal": PROPOSAL,
            }
        ],
    }
    launch = tmp_path / "launch"
    manifest = materialize(json.dumps(order).encode(), launch)
    sha = hashlib.sha256((launch / "launch.json").read_bytes()).hexdigest()
    allocation = BaselineAllocation.model_validate_json(
        (launch / manifest["trials"][0]["allocation_path"]).read_bytes()
    )
    snapshot = FirstPassSnapshot(job.baseline_captures, 1, 1, 1)
    prepared = bind_shadow_baseline(
        allocation,
        snapshot,
        (),
        first_pass_elapsed_ms=1,
        elapsed_ms=2,
        control={"result": "A baseline answer."},
    )
    write_baseline_preparation(launch / "receipts", prepared)
    monkeypatch.setattr(
        run_m13_claim_shadow, "source_revision", lambda *_a, **_k: "b" * 40
    )

    @asynccontextmanager
    async def fixture_adapters():
        yield adapters

    monkeypatch.setattr(run_m13_claim_shadow, "open_shadow_adapters", fixture_adapters)
    args = Namespace(
        launch_dir=launch,
        launch_sha256=sha,
        trial="m13-000000000001-01",
        step=2,
        image=True,
        fixed_control=False,
        prepare_fixed=True,
    )
    proposal_file = launch / manifest["trials"][0]["component_proposal_path"]
    frozen = proposal_file.read_bytes()
    proposal_file.unlink()
    with pytest.raises(FileNotFoundError):
        await run_m13_claim_shadow._run(args)
    adapters.planner.generate_with_provenance.assert_not_awaited()
    proposal_file.write_bytes(frozen)
    proposal_file.chmod(0o600)
    assert await run_m13_claim_shadow._run(args) == "complete"
    bundle = read_shadow_receipt(
        launch / "receipts",
        scope_id="fixture",
        research_id=allocation.research_id,
        arm="fixed_packet",
        preparation=True,
    )
    assert bundle.result.used_shared_plan
    assert bundle.result.plan.proposals[0].claim == PROPOSAL["claim"]
    assert bundle.result.prepared_packets
    adapters.planner.generate_with_provenance.assert_not_awaited()

    if manifest["trials"][0]["commands"][1]["fixed_control_first"]:
        control = (
            launch / "receipts" / "fixed-control-m13-000000000001-01" / "control.json"
        )
        control.parent.mkdir()
        control.write_text("{}")
    args.prepare_fixed = False
    for step in (2, 3, 4):
        args.step = step
        assert await run_m13_claim_shadow._run(args) == "complete"
        arm = manifest["trials"][0]["commands"][step - 1]["mode"]
        actual = read_shadow_receipt(
            launch / "receipts",
            scope_id="fixture",
            research_id=allocation.research_id,
            arm=arm,
        )
        assert actual.result.assessments[0].attempt.status == "assessed"
    adapters.planner.generate_with_provenance.assert_not_awaited()

    # A manifest that omits the reuse step must not turn a model-authored plan
    # into an allegedly operator-authored claim.
    manifest["trials"][0]["commands"][2].pop("reuse_plan_from")
    altered = json.dumps(manifest).encode()
    (launch / "launch.json").write_bytes(altered)
    args.launch_sha256 = hashlib.sha256(altered).hexdigest()
    args.step = 3
    with pytest.raises(ValueError, match="requires its matching plan"):
        await run_m13_claim_shadow._run(args)
