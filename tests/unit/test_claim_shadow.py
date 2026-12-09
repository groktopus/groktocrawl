import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from agent.experimental.knowledge import text_digest
from agent.experimental.source_scope import SourceScope
from agent.llm import LLMClient, LLMCompletion
from agent.research.claim_challenge import ChallengeBudget
from agent.research.claim_retrieval import FollowupCapture
from agent.research.claim_shadow import ShadowAdapters, ShadowJob, run_shadow_challenge
from agent.research.claim_verifier import VerifierRoute
from agent.searxng_client import SearchHealth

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


def test_shadow_command_uses_fixture_services_and_preserves_dispatch_custody(
    job, tmp_path, monkeypatch
):
    import os
    import subprocess
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    from urllib.parse import urlsplit

    from agent.research.claim_shadow_store import read_shadow_receipt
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
            requests.append(urlsplit(self.path).path)
            self.respond({"results": [{"url": "https://example.test/release-notes"}]})

        def do_POST(self):
            requests.append(self.path)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/scrape":
                assert body["lightweight_only"] is True
                self.respond({"success": True, "data": {"markdown": PREVIEW_NOTE}})
                return
            if body["model"] == "planner-alias":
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
        monkeypatch.setenv("GROKTOCRAWL_SHADOW_PLANNER_KEY", "fixture")
        monkeypatch.setenv("GROKTOCRAWL_SHADOW_VERIFIER_KEY", "fixture")
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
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

    assert requests == [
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
