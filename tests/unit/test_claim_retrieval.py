import asyncio
from unittest.mock import AsyncMock, call

import pytest
from agent.cancel import JobCancelledError, cancel_scope
from agent.experimental.knowledge import text_digest
from agent.experimental.source_scope import SourceScope
from agent.outputs.service import OutputService, captures_sources
from agent.research.claim_challenge import ChallengeBudget
from agent.research.claim_retrieval import (
    FollowupCapture,
    followup_passages,
    retrieve_followup,
)
from agent.searxng_client import SearchHealth

BUDGET = ChallengeBudget(
    search_queries=2,
    fetch_attempts=5,
    scrape_credits=5,
    model_attempts=0,
    elapsed_ms=2_000,
)
RELEASE = "Édition notes. This release is a preview limited to selected tenants."
ADDRESS = "https://release.example/preview"


def _done(text):
    return {"success": True, "data": {"markdown": text}}


@pytest.mark.asyncio
async def test_followup_preserves_passage_and_discovery_lineage():
    mirror = "https://mirror.example/copy"
    search = AsyncMock(
        side_effect=[
            ([{"url": ADDRESS}, {"url": mirror}], SearchHealth()),
            ([{"url": ADDRESS + "#fragment"}], SearchHealth()),
        ]
    )
    fetch = AsyncMock(return_value=_done(RELEASE))
    result = await retrieve_followup(
        ("scope", "  SCOPE ", "correction"),
        budget=BUDGET,
        scope=SourceScope(),
        existing=(),
        search=search,
        fetch=fetch,
    )

    assert result.stop_reason == "complete"
    assert result.queries_started == result.fetch_attempts == result.credits_used == 2
    assert result.fetch_outcomes == {ADDRESS: "captured", mirror: "reused"}
    search.assert_has_awaits([call("scope", 8), call("correction", 8)])
    (capture,) = result.captures
    assert capture.discovered_urls == [ADDRESS, mirror]
    assert len(capture.search_ids) == 2
    assert capture.origin_id is None

    (evidence,) = await followup_passages(
        result.captures, scope_id="fixture", research_id="run", query="preview"
    )
    assert evidence.content_ref.snapshot_id == capture.snapshot_id
    assert evidence.acquisition_ids == tuple(capture.search_ids)
    assert evidence.passages[0].quote == RELEASE
    evidence.verify_retained_text(capture.text)


@pytest.mark.asyncio
async def test_followup_reuses_first_pass_and_debits_failed_or_refused_fetches():
    blocked = "https://release.example/blocked"
    failed = "https://release.example/fail"
    excess = "https://release.example/excess"
    prior = FollowupCapture(ADDRESS, RELEASE, "first-capture", text_digest(RELEASE))
    search = AsyncMock(
        return_value=(
            [{"url": u} for u in (ADDRESS, blocked, failed, excess)],
            SearchHealth(),
        )
    )
    fetch = AsyncMock(
        side_effect=[
            {
                "success": True,
                "warning": "blocked source",
                "data": {"markdown": "barrier"},
            },
            RuntimeError("Unavailable source"),
        ]
    )
    result = await retrieve_followup(
        ("release",),
        budget=BUDGET.model_copy(update={"scrape_credits": 2}),
        scope=SourceScope(),
        existing=(prior,),
        search=search,
        fetch=fetch,
    )
    assert result.stop_reason == "budget"
    assert result.credits_used == result.fetch_attempts == 2
    assert result.fetch_outcomes == {
        ADDRESS: "reused",
        blocked: "refused",
        failed: "failed",
    }
    assert result.captures == []
    assert prior.search_ids == []
    fetch.assert_has_awaits([call(blocked), call(failed)])


@pytest.mark.asyncio
async def test_constrained_and_exhausted_paths_do_not_dispatch():
    search = AsyncMock()
    fetch = AsyncMock()
    constraints = (
        (BUDGET, SourceScope(mode="seeds_only", seed_urls=(ADDRESS,)), "scope"),
        (BUDGET.model_copy(update={"search_queries": 0}), SourceScope(), "budget"),
    )
    for budget, scope, reason in constraints:
        result = await retrieve_followup(
            ("query",),
            budget=budget,
            scope=scope,
            existing=(),
            search=search,
            fetch=fetch,
        )
        assert result.stop_reason == reason
    search.assert_not_awaited()
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_deadline_and_cooperative_cancellation_stop_followup():
    async def slow(*_args):
        await asyncio.Future()

    search = AsyncMock(side_effect=slow)
    fetch = AsyncMock()
    result = await retrieve_followup(
        ("query",),
        budget=BUDGET.model_copy(update={"elapsed_ms": 1}),
        scope=SourceScope(),
        existing=(),
        search=search,
        fetch=fetch,
    )
    assert result.stop_reason == "deadline"
    assert result.queries_started == 1
    search.assert_awaited_once()
    fetch.assert_not_awaited()

    token = asyncio.Event()
    token.set()
    with cancel_scope(token), pytest.raises(JobCancelledError):
        await retrieve_followup(
            ("query",),
            budget=BUDGET,
            scope=SourceScope(),
            existing=(),
            search=search,
            fetch=fetch,
        )
    search.assert_awaited_once()


@pytest.mark.asyncio
async def test_followup_overlaps_only_admitted_fetches_and_retains_rank_order():
    mirror = "https://mirror.example/copy"
    excess = "https://release.example/excess"
    mirror_completed = asyncio.Event()

    async def fetch(url):
        if url == ADDRESS:
            await mirror_completed.wait()
            return _done(RELEASE)
        assert url == mirror
        mirror_completed.set()
        return _done(RELEASE)

    search = AsyncMock(
        return_value=([{"url": u} for u in (ADDRESS, mirror, excess)], SearchHealth())
    )
    recorder = AsyncMock(side_effect=fetch)
    result = await retrieve_followup(
        ("query",),
        budget=BUDGET.model_copy(update={"fetch_attempts": 2}),
        scope=SourceScope(),
        existing=(),
        search=search,
        fetch=recorder,
    )

    assert result.stop_reason == "budget"
    assert result.fetch_attempts == result.credits_used == 2
    assert result.fetch_outcomes == {ADDRESS: "captured", mirror: "reused"}
    recorder.assert_has_awaits([call(ADDRESS), call(mirror)])
    (capture,) = result.captures
    assert capture.url == ADDRESS
    assert capture.discovered_urls == [ADDRESS, mirror]


@pytest.mark.asyncio
async def test_followup_deadline_drains_inflight_fetch_and_retains_completed_peer():
    fast = "https://release.example/fast"
    excess = "https://release.example/excess"
    drained = asyncio.Event()

    async def fetch(url):
        if url == ADDRESS:
            try:
                await asyncio.Future()
            finally:
                drained.set()
        assert url == fast
        return _done(RELEASE)

    search = AsyncMock(
        return_value=([{"url": u} for u in (ADDRESS, fast, excess)], SearchHealth())
    )
    recorder = AsyncMock(side_effect=fetch)
    result = await retrieve_followup(
        ("query",),
        budget=BUDGET.model_copy(update={"elapsed_ms": 50}),
        scope=SourceScope(),
        existing=(),
        search=search,
        fetch=recorder,
    )

    assert result.stop_reason == "deadline"
    assert drained.is_set()
    assert result.fetch_attempts == result.credits_used == 2
    assert result.fetch_outcomes == {ADDRESS: "failed", fast: "captured"}
    assert [capture.url for capture in result.captures] == [fast]
    assert recorder.await_args_list == [call(ADDRESS), call(fast)]


@pytest.mark.asyncio
async def test_shadow_fetch_suppresses_inherited_output_capture(monkeypatch):
    monkeypatch.setenv("M13_TEST_OUTPUT_KEY", "fixture")
    service = OutputService(
        "redis://fixture.invalid",
        '{"default_destinations":["fixture"],"destinations":[{"name":"fixture",'
        '"type":"lightrag","url":"http://fixture.invalid",'
        '"api_key_env":"M13_TEST_OUTPUT_KEY","content":{"synthesis":false,"sources":true}}]}',
    )

    async def fetch(_url):
        assert not captures_sources()
        return _done(RELEASE)

    search = AsyncMock(return_value=([{"url": ADDRESS}], SearchHealth()))
    try:
        with service.bind():
            assert captures_sources()
            result = await retrieve_followup(
                ("query",),
                budget=BUDGET,
                scope=SourceScope(),
                existing=(),
                search=search,
                fetch=fetch,
            )
            assert captures_sources()
        assert len(result.captures) == 1
    finally:
        await service.redis.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/owner/repo/issues/123", "github_issue"),
        ("https://github.com/owner/repo/pull/123", None),
        ("https://github.com.example/owner/repo/issues/123", None),
    ],
)
async def test_passage_keeps_issue_identity_when_excerpt_omits_header(
    monkeypatch, url, expected
):
    from agent.research import claim_retrieval

    text = "Issue metadata and unrelated context. The old release lacks filtering."
    quote = "The old release lacks filtering."
    start = text.index(quote)
    monkeypatch.setattr(
        claim_retrieval,
        "build_evidence_async",
        AsyncMock(
            return_value={
                "coverage": {
                    "sources": [
                        {
                            "spans": [
                                {
                                    "start": start,
                                    "end": start + len(quote),
                                    "quote_digest": text_digest(quote),
                                }
                            ]
                        }
                    ]
                }
            }
        ),
    )
    capture = FollowupCapture(
        url, text, "snapshot", text_digest(text), search_ids=["q"]
    )
    (evidence,) = await followup_passages(
        [capture], scope_id="fixture", research_id="run", query="filtering"
    )
    assert evidence.source_kind == expected
    assert evidence.passages[0].quote == quote
    assert url not in evidence.model_dump_json()
    evidence.verify_retained_text(text)
