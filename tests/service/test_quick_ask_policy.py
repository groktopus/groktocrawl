"""Isolated parity and interruption checks for the admission-versioned Ask path."""

import asyncio
from collections import Counter
from typing import cast

import httpx
import pytest
from agent.exceptions import CitationValidationError, RetryableRateLimitError
from agent.experimental.durable_research import (
    DurableResearchLedger,
    OutcomeUnknownError,
)
from agent.experimental.live_policy import QUICK_ASK_POLICY
from agent.experimental.quick_ask import (
    ASK_CANDIDATES,
    ASK_MODEL_CALLS,
    ASK_SOURCES,
    QuickAskAdapters,
    QuickAskBudgetError,
    QuickAskRecorder,
    run_quick_ask,
)
from agent.experimental.source_scope import SourceScope
from agent.research.loop import run_answer_stream

from evals.answer_evals import grading, harness, routing

SOURCES = tuple(f"https://example.test/{i}" for i in range(ASK_CANDIDATES + 1))


class MemoryLedger:
    """Model the begin/receipt/replay protocol without a shared store."""

    def __init__(self):
        self.operations = {}
        self.exclusions = {}

    def exclude_capture(self, run_id, owner, generation, identity, digest, reason):
        key = run_id, identity
        assert self.operations[key] == (digest, None)
        self.exclusions[key] = reason

    def step(
        self,
        run_id,
        owner,
        generation,
        identity,
        digest,
        *,
        complete=False,
        skip_browser=False,
        output=None,
    ):
        key = (run_id, identity)
        if complete:
            assert self.operations[key] == (digest, None)
            self.operations[key] = (digest, output)
            return False, None
        if key in self.operations:
            previous, known = self.operations[key]
            assert previous == digest
            if key in self.exclusions:
                return True, {"ask_excluded": self.exclusions[key]}
            if known is None:
                raise OutcomeUnknownError("unacknowledged dispatch")
            return True, known
        self.operations[key] = (digest, None)
        if skip_browser:
            self.exclusions[key] = "skipped"
            return True, {"ask_excluded": "skipped"}
        return False, None


@pytest.fixture
def ledger():
    return MemoryLedger()


def _recorder(ledger):
    return QuickAskRecorder(cast(DurableResearchLedger, ledger), "run", "worker", 1)


async def _run(
    ledger,
    adapters,
    *,
    objective="Fixture question",
    scope=None,
    policy=QUICK_ASK_POLICY,
):
    return await run_quick_ask(
        objective,
        model="fixture-model",
        policy_version=policy,
        source_scope=scope or SourceScope(),
        recorder=_recorder(ledger),
        adapters=adapters,
    )


def _response(text):
    return {"success": True, "data": {"markdown": text, "source": "fixture"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_id",
    [
        "positive-001-answer-grounded",
        "negative-006-answer-empty-search",
        "negative-007-answer-contradictory",
    ],
)
async def test_incumbent_stream_parity_on_pinned_cases(case_id, ledger, monkeypatch):
    _, corpus = harness.validate_corpus()
    case = next(case for case in corpus if case["id"] == case_id)
    twin = routing.build_runtime(case, "quick-ask-parity")
    twin.llm_scenario = f"portal-{twin.llm_scenario}"
    search, scraper, llm = (
        twin.search_client(),
        twin.scraper_client(),
        twin.llm_client(),
    )

    http_client = httpx.AsyncClient

    def in_process_client(*args, **kwargs):
        if "transport" not in kwargs:
            kwargs["transport"] = httpx.ASGITransport(app=twin.llm_app)
        return http_client(*args, **kwargs)

    async def search_once(query, limit):
        rows, _ = await search.search(query, limit=limit, raise_on_rate_limit=True)
        return {"rows": rows}

    async def scrape_once(url, force_browser):
        return await scraper.scrape(
            url, force_browser=force_browser, lightweight_only=not force_browser
        )

    async def model_once(model, system_prompt, user_prompt, context, stream):
        assert model == routing.FIXTURE_MODEL and stream
        events = [
            event
            async for event in llm.generate_stream(
                system_prompt, user_prompt, context, stage="answer"
            )
        ]
        assert events[-1]["type"] == "done"
        assert events[-1]["full_content"] == "".join(
            event["content"] for event in events if event["type"] == "token"
        )
        return {"content": events[-1]["full_content"]}

    monkeypatch.setenv("TWIN_RUN_ID", twin.run_id)
    monkeypatch.setattr(httpx, "AsyncClient", in_process_client)
    monkeypatch.setattr(
        "agent.research.loop.SearXNGClient", lambda *_args, **_kwargs: search
    )
    monkeypatch.setattr(
        "agent.research.loop.ScraperClient", lambda *_args, **_kwargs: scraper
    )
    monkeypatch.setattr("agent.research.loop.LLMClient", lambda *_args, **_kwargs: llm)
    try:
        quick = await _run(
            ledger,
            QuickAskAdapters(search_once, scrape_once, model_once),
            objective=case["query"],
        )
        incumbent = [
            event
            async for event in run_answer_stream(
                query=case["query"],
                searxng_url=routing.SEARCH_BASE_URL,
                scraper_url=routing.SCRAPER_BASE_URL,
                llm_base_url=routing.LLM_BASE_URL,
                llm_model=routing.FIXTURE_MODEL,
                include_source_content=True,
            )
        ]
    finally:
        await search.close()
        await scraper.close()
        await llm.close()

    complete = next(event for event in incumbent if event["type"] == "done")
    assert quick["sources"] == next(
        event["sources"] for event in incumbent if event["type"] == "sources"
    )
    for key in ("answer", "citations", "source_contents"):
        assert quick[key] == complete[key]
    observed = {"protocol": {"status": 200, "success": True}, **quick}
    assert all(
        grading.GRADERS[name](observed, case)["pass"]
        for name in grading.applicable_graders(case)
    )


@pytest.mark.asyncio
async def test_fallback_is_bounded_and_accepted_sources_keep_rank(ledger):
    calls = Counter()

    async def search(query, limit):
        assert limit == ASK_CANDIDATES
        return {
            "rows": [
                {"url": url, "title": f"Source {i}"} for i, url in enumerate(SOURCES)
            ]
        }

    async def scrape(url, force_browser):
        calls[(url, force_browser)] += 1
        if url == SOURCES[0]:
            return {"success": False, "error_code": "ROBOTS_BLOCKED"}
        if url == SOURCES[1] and force_browser:
            return _response("Browser captured [exact] source.\n")
        if url in SOURCES[5:9] and not force_browser:
            return _response(f"Captured content for {url}.")
        return {"success": False, "error_code": "NO_CONTENT"}

    async def model(**kwargs):
        calls["model"] += 1
        assert kwargs["context"].index(SOURCES[1]) < kwargs["context"].index(SOURCES[5])
        return {"content": "Ordered result. [1] [2]"}

    adapters = QuickAskAdapters(search, scrape, model)
    result = await _run(ledger, adapters)
    assert [source["url"] for source in result["sources"]] == [
        SOURCES[1],
        *SOURCES[5:9],
    ]
    assert result["source_contents"][SOURCES[1]] == "Browser captured [exact] source.\n"
    assert result["citations"] == [
        {"index": 1, "url": SOURCES[1]},
        {"index": 2, "url": SOURCES[5]},
    ]
    assert (SOURCES[0], True) not in calls
    assert all(call[0] != SOURCES[-1] for call in calls if isinstance(call, tuple))
    assert (
        sum(1 for _, receipt in ledger.operations.values() if receipt)
        == sum(calls.values()) + 1
    )
    calls_before = calls.copy()
    assert await _run(ledger, adapters) == result
    assert calls == calls_before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "interrupted_stage", ["search", "lightweight", "browser", "model"]
)
async def test_unknown_dispatch_is_never_replayed(interrupted_stage, ledger):
    calls = Counter()

    async def dispatch(stage):
        calls[stage] += 1
        assert any(receipt is None for _, receipt in ledger.operations.values())
        if stage == interrupted_stage:
            raise TimeoutError("missing acknowledgement")

    async def search(query, limit):
        await dispatch("search")
        return {"rows": [{"url": SOURCES[0]}]}

    async def scrape(url, force_browser):
        await dispatch("browser" if force_browser else "lightweight")
        if interrupted_stage == "browser" and not force_browser:
            return {"success": False}
        return _response("Recorded source.")

    async def model(**kwargs):
        await dispatch("model")
        return {"content": "Recorded fact. [1]"}

    adapters = QuickAskAdapters(search, scrape, model)

    async def attempt():
        if interrupted_stage in ("lightweight", "browser"):
            result = await _run(ledger, adapters)
            assert result["evidence_outcome"] == "insufficient"
            assert result["evidence_coverage"]["acquisition"]["unconfirmed"] == 1
            assert calls["model"] == 0
            assert calls["browser"] == int(interrupted_stage == "browser")
        else:
            with pytest.raises(OutcomeUnknownError):
                await _run(ledger, adapters)

    await attempt()
    observed = calls.copy()
    await attempt()
    assert calls == observed


@pytest.mark.asyncio
async def test_receipted_rate_limit_and_unsupported_scope_never_dispatch_more(ledger):
    async def search(**kwargs):
        return {"error_code": "RATE_LIMITED", "retry_after_seconds": 3}

    async def unexpected(**kwargs):
        pytest.fail("inadmissible work dispatched")

    adapters = QuickAskAdapters(search, unexpected, unexpected)
    for _ in range(2):
        with pytest.raises(RetryableRateLimitError) as error:
            await _run(ledger, adapters)
        assert error.value.retry_after_seconds == 3
    assert list(ledger.operations) == [("run", "ask:search")]
    with pytest.raises(ValueError, match="Unsupported Ask"):
        await _run(
            ledger,
            QuickAskAdapters(unexpected, unexpected, unexpected),
            scope=SourceScope(mode="seeds_only", seed_urls=(SOURCES[0],)),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_correction", [True, False])
async def test_citation_correction_reuses_same_context(valid_correction, ledger):
    requests = []

    async def search(**kwargs):
        return {"rows": [{"url": SOURCES[0]}]}

    async def scrape(**kwargs):
        return _response("Evidence.")

    async def model(**request):
        requests.append(request)
        if len(requests) == 2 and valid_correction:
            return {"content": "Corrected [1]"}
        return {"content": "Invalid [2]"}

    adapters = QuickAskAdapters(search, scrape, model)
    if valid_correction:
        result = await _run(ledger, adapters)
        assert result["answer"] == "Corrected [1]"
    else:
        with pytest.raises(CitationValidationError):
            await _run(ledger, adapters)
    assert len(requests) == 2
    assert requests[0]["context"] == requests[1]["context"]
    assert requests[0]["user_prompt"] != requests[1]["user_prompt"]


@pytest.mark.asyncio
async def test_oversized_receipt_fails_without_truncation_or_replayed_work(ledger):
    calls = Counter()

    async def search(**kwargs):
        return {"rows": [{"url": SOURCES[0]}]}

    async def scrape(**kwargs):
        calls["scrape"] += 1
        return _response("x" * 512_000)

    async def model(**kwargs):
        pytest.fail("model dispatched against an oversized receipt")

    for _ in range(2):
        with pytest.raises(QuickAskBudgetError):
            await _run(ledger, QuickAskAdapters(search, scrape, model))
    assert calls == {"scrape": 1}


@pytest.mark.asyncio
async def test_model_dispatch_budget_bounds_reduction_attempts(ledger):
    calls = Counter()

    async def search(**kwargs):
        return {"rows": [{"url": url} for url in SOURCES[:ASK_SOURCES]]}

    async def scrape(url, **kwargs):
        return _response(f"Source {url}. " * 40)

    async def model(**kwargs):
        calls["model"] += 1
        return {
            "error": {
                "classification": "non_retryable",
                "error_code": "MODEL_CONTEXT_LIMIT",
                "content": "Fixture context limit",
            }
        }

    with pytest.raises(QuickAskBudgetError):
        await _run(ledger, QuickAskAdapters(search, scrape, model))
    assert calls == {"model": ASK_MODEL_CALLS}


@pytest.mark.asyncio
async def test_exhausted_acquisition_stops_at_candidate_bound_and_abstains(ledger):
    attempts = Counter()

    async def search(**kwargs):
        return {"rows": [{"url": url} for url in SOURCES]}

    async def scrape(url, force_browser):
        attempts[(url, force_browser)] += 1
        return {"success": False, "error_code": "NO_CONTENT"}

    async def model(**kwargs):
        pytest.fail("no evidence supports a model call")

    result = await _run(ledger, QuickAskAdapters(search, scrape, model))
    assert result["answer"] == "No relevant web pages found."
    assert result["evidence_outcome"] == "insufficient"
    assert result["citations"] == result["sources"] == []
    assert attempts == {
        (url, browser): 1
        for url in SOURCES[:ASK_CANDIDATES]
        for browser in (False, True)
    }


@pytest.mark.asyncio
async def test_cancelled_model_remains_unresolved_across_worker_restart(ledger):
    started = asyncio.Event()
    never = asyncio.Event()

    async def search(**kwargs):
        return {"rows": [{"url": SOURCES[0]}]}

    async def scrape(**kwargs):
        return _response("Retained evidence.")

    async def model(**kwargs):
        started.set()
        await never.wait()
        pytest.fail("cancelled completion must not finish")

    adapters = QuickAskAdapters(search, scrape, model)
    task = asyncio.create_task(_run(ledger, adapters))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ledger.operations[("run", "ask:model:1")][1] is None
    with pytest.raises(OutcomeUnknownError):
        await asyncio.wait_for(_run(ledger, adapters), timeout=2)


@pytest.mark.asyncio
async def test_incomplete_model_stream_cannot_become_a_known_receipt(ledger):
    calls = Counter()

    async def search(**kwargs):
        return {"rows": [{"url": SOURCES[0]}]}

    async def scrape(**kwargs):
        return _response("Retained evidence.")

    async def model(**kwargs):
        calls["model"] += 1
        return {
            "content": "Partial answer [1]",
            "error": {
                "classification": "truncated",
                "error_code": "LLM_STREAM_INCOMPLETE",
                "content": "Missing terminal provider frame",
            },
        }

    for _ in range(2):
        with pytest.raises(OutcomeUnknownError):
            await _run(ledger, QuickAskAdapters(search, scrape, model))
    assert calls == {"model": 1}
    assert ledger.operations[("run", "ask:model:1")][1] is None


@pytest.mark.asyncio
async def test_empty_search_receipt_can_replay_valkey_lua_array_representation(ledger):
    calls = Counter()

    async def search(**kwargs):
        calls["search"] += 1
        return {"rows": []}

    async def unexpected(**kwargs):
        pytest.fail("abstention should not dispatch another operation")

    adapters = QuickAskAdapters(search, unexpected, unexpected)
    original = await _run(ledger, adapters)
    digest, _ = ledger.operations[("run", "ask:search")]
    ledger.operations[("run", "ask:search")] = (digest, {"rows": {}})
    assert await _run(ledger, adapters) == original
    assert calls == {"search": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "disconnect", "held", "success"])
async def test_one_optional_browser_preserves_order_and_replay(ledger, failure):
    browser_started = asyncio.Event()
    closed = asyncio.Event()
    calls = Counter()

    async def search(**kwargs):
        calls["search"] += 1
        return {"rows": [{"url": url} for url in SOURCES[:6]]}

    async def scrape(url, force_browser):
        calls[url, force_browser] += 1
        if url != SOURCES[4]:
            await browser_started.wait()
            return _response("Confirmed source text.")
        if not force_browser:
            return {"success": False, "error_code": "UPSTREAM_ERROR"}
        browser_started.set()
        try:
            if failure == "held":
                await asyncio.Event().wait()
            if failure == "timeout":
                raise TimeoutError()
            if failure == "disconnect":
                raise httpx.ReadError("missing receipt")
            return _response("Unique fifth fact.")
        finally:
            closed.set()

    async def model(**kwargs):
        calls["model"] += 1
        assert closed.is_set()
        assert (SOURCES[4] in kwargs["context"]) == (failure == "success")
        assert ("Unique fifth fact." in kwargs["context"]) == (failure == "success")
        return {"content": "Confirmed source text. [1]"}

    adapters = QuickAskAdapters(search, scrape, model)
    result = await asyncio.wait_for(_run(ledger, adapters), timeout=3)
    expected = 5 if failure == "success" else 4
    assert [row["url"] for row in result["sources"]] == list(SOURCES[:expected])
    assert result["evidence_coverage"]["acquisition"]["unconfirmed"] == 5 - expected
    assert await _run(ledger, adapters) == result
    assert calls == Counter(
        {
            "search": 1,
            "model": 1,
            (SOURCES[4], True): 1,
            **{(url, False): 1 for url in SOURCES[:5]},
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["legacy", "malformed", "ledger", "model", "cancel"]
)
async def test_exclusion_never_masks_fatal_failures(ledger, failure, monkeypatch):
    calls = Counter()

    cancelled = asyncio.Event()
    if failure == "cancel":
        # Make the earlier ranked page observe the sibling failure first.
        perform = QuickAskRecorder.perform

        async def ordered(self, identity, request, dispatch):
            if request.get("url") == SOURCES[0]:
                await asyncio.wait_for(cancelled.wait(), timeout=2)
            return await perform(self, identity, request, dispatch)

        monkeypatch.setattr(QuickAskRecorder, "perform", ordered)

    async def search(**kwargs):
        return {"rows": [{"url": url} for url in SOURCES[:2]]}

    async def scrape(url, **kwargs):
        if url == SOURCES[0]:
            return _response("Confirmed evidence.")
        if failure == "malformed":
            raise ValueError("Invalid scraper response")
        if failure == "cancel":
            cancelled.set()
            raise asyncio.CancelledError()
        raise TimeoutError("Unconfirmed capture")

    def unavailable(*args):
        raise ConnectionError("Cannot persist exclusion")

    if failure == "ledger":
        monkeypatch.setattr(ledger, "exclude_capture", unavailable)

    async def model(**kwargs):
        calls["model"] += 1
        raise TimeoutError("Unknown model dispatch")

    adapters = QuickAskAdapters(search, scrape, model)
    policy = "durable-ask/1" if failure == "legacy" else QUICK_ASK_POLICY
    expected = {"ledger": ConnectionError, "cancel": asyncio.CancelledError}.get(
        failure, OutcomeUnknownError
    )
    with pytest.raises(expected):
        await _run(ledger, adapters, policy=policy)
    if failure == "model":
        with pytest.raises(OutcomeUnknownError):
            await _run(ledger, adapters)
    assert calls["model"] == int(failure == "model")
    assert len(ledger.exclusions) == int(failure == "model")


@pytest.mark.asyncio
async def test_optional_browser_not_started_after_four_sources(ledger):
    recorder = _recorder(ledger)
    calls = Counter()

    async def search(**kwargs):
        return {"rows": [{"url": url} for url in SOURCES[:5]]}

    async def scrape(url, force_browser):
        calls[url, force_browser] += 1
        if url == SOURCES[4]:
            await recorder.optional.wait()
            return {"success": False}
        return _response("Confirmed context.")

    async def model(**kwargs):
        return {"content": "Confirmed context. [1]"}

    adapters = QuickAskAdapters(search, scrape, model)
    result = await asyncio.wait_for(
        run_quick_ask(
            "Fixture question",
            model="fixture-model",
            policy_version=QUICK_ASK_POLICY,
            source_scope=SourceScope(),
            recorder=recorder,
            adapters=adapters,
        ),
        timeout=2,
    )
    assert result["evidence_coverage"]["acquisition"] == {
        "candidates": 5,
        "captured": 4,
        "unconfirmed": 0,
        "skipped": 1,
    }
    assert await _run(ledger, adapters) == result
    assert calls == Counter((url, False) for url in SOURCES[:5])


@pytest.mark.asyncio
async def test_lost_lightweight_ack_does_not_skip_next_ranked_page(ledger):
    calls = Counter()

    async def search(**kwargs):
        return {"rows": [{"url": url} for url in SOURCES[:6]]}

    async def scrape(url, force_browser):
        calls[url, force_browser] += 1
        if url == SOURCES[4]:
            raise TimeoutError()
        return _response(
            "Decisive sixth fact." if url == SOURCES[5] else "Other facts."
        )

    async def model(**kwargs):
        assert "Decisive sixth fact." in kwargs["context"]
        return {"content": "Decisive sixth fact. [5]"}

    adapters = QuickAskAdapters(search, scrape, model)
    result = await _run(ledger, adapters)
    assert result["citations"] == [{"index": 5, "url": SOURCES[5]}]
    assert await _run(ledger, adapters) == result
    assert calls == Counter((url, False) for url in SOURCES[:6])
