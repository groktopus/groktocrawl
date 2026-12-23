"""Rich/search extraction scans retained bodies while bounding selected evidence."""

from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agent.research.enrich import run_enrich_pipeline
from agent.research.search import run_rich_search, run_search_stream
from agent.research.sources import SourceArtifact
from agent.searxng_client import SearchHealth

MARKER = "Quasar omega revenue is 42 million. Ω late evidence."
BODY = "Unrelated introduction with background details.\n" * 1800 + MARKER
ROWS = [
    {"url": "https://example.test/first", "title": "First", "description": "snippet"},
    {"url": "https://example.test/second", "title": "Second", "description": "snippet"},
]


class FakeLLM:
    def __init__(self):
        self.prompts = []

    async def generate(self, **kwargs):
        self.prompts.append(kwargs["user_prompt"])
        return '{"revenue":{"value":"42 million"}}'

    async def generate_stream(self, **kwargs):
        self.prompts.append(kwargs["user_prompt"])
        yield {"type": "token", "content": "answer [1] [2]"}
        yield {"type": "done", "full_content": "answer [1] [2]"}

    async def close(self):
        pass


def assert_coverage(coverage, source_count=2):
    assert coverage["budget_chars"] == 32000
    assert coverage["selected_chars"] <= 32000
    assert coverage["source_chars"] == len(BODY) * source_count
    assert (
        coverage["omitted_chars"]
        == coverage["source_chars"] - coverage["selected_chars"]
    )
    assert coverage["coverage_complete"] is False
    assert coverage["complete"] is False
    assert all(
        row["content_sha256"] == hashlib.sha256(BODY.encode()).hexdigest()
        for row in coverage["sources"]
    )


@pytest.mark.asyncio
async def test_rich_sync_selects_late_evidence_with_aggregate_budget_and_citation_order(
    monkeypatch,
):
    llm = FakeLLM()
    scraper = SimpleNamespace(scrape=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr("agent.research.search.ScraperClient", lambda *_a: scraper)
    monkeypatch.setattr("agent.research.search.LLMClient", lambda *_a: llm)
    artifacts = [SourceArtifact(url=row["url"], markdown=BODY) for row in ROWS]
    result = await run_rich_search(
        ROWS, "quasar omega revenue", llm_model="fixture", artifacts=artifacts
    )
    assert result is not None
    assert_coverage(result["evidence_coverage"])
    assert MARKER in llm.prompts[0]
    assert llm.prompts[0].index("[1] URL: " + ROWS[0]["url"]) < llm.prompts[0].index(
        "[2] URL: " + ROWS[1]["url"]
    )
    assert [row["url"] for row in result["grounding"]] == [row["url"] for row in ROWS]
    assert [row["url"] for row in result["evidence_coverage"]["sources"]] == [
        row["url"] for row in ROWS
    ]
    assert all(artifact.markdown == BODY for artifact in artifacts)
    scraper.scrape.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("schema", [None, {"type": "object"}])
async def test_rich_stream_reports_preview_omissions_and_full_body_evidence(
    monkeypatch, schema
):
    llm = FakeLLM()
    searcher = SimpleNamespace(
        search=AsyncMock(return_value=(ROWS, SearchHealth())), close=AsyncMock()
    )

    class Scraper:
        async def scrape(self, url, **kwargs):
            # Reverse fetch completion cannot reorder numbered citations.
            if url == ROWS[0]["url"]:
                await asyncio.sleep(0.01)
            return {"success": True, "data": {"markdown": BODY}}

        async def close(self):
            pass

    monkeypatch.setattr(
        "agent.research.search.SearXNGClient", lambda *_a, **_kw: searcher
    )
    monkeypatch.setattr("agent.research.search.ScraperClient", lambda *_a: Scraper())
    monkeypatch.setattr("agent.research.search.LLMClient", lambda *_a: llm)
    events = [
        event
        async for event in run_search_stream(
            "quasar omega revenue",
            search_type="rich",
            output_schema=schema,
            llm_model="fixture",
        )
    ]
    previews = [event for event in events if event["type"] == "scrape_result"]
    assert len(previews) == 2
    for preview in previews:
        assert preview["contents"]["markdown"] == BODY[:3000]
        assert preview["source_chars"] == len(BODY)
        assert preview["preview_chars"] == 3000
        assert preview["omitted_chars"] == len(BODY) - 3000
    done = next(event for event in events if event["type"] == "done")
    assert_coverage(done["evidence_coverage"])
    assert done["evidence_coverage"] == done["output"]["evidence_coverage"]
    assert MARKER in llm.prompts[0]
    assert [row["url"] for row in done["output"]["grounding"]] == [
        row["url"] for row in ROWS
    ]
    assert llm.prompts[0].index("[1] URL: " + ROWS[0]["url"]) < llm.prompts[0].index(
        "[2] URL: " + ROWS[1]["url"]
    )


@pytest.mark.asyncio
async def test_enrichment_selects_late_field_evidence_and_returns_coverage(monkeypatch):
    llm = FakeLLM()
    searcher = SimpleNamespace(
        search=AsyncMock(return_value=([ROWS[0]], SearchHealth())), close=AsyncMock()
    )
    scraper = SimpleNamespace(
        scrape=AsyncMock(return_value={"success": True, "data": {"markdown": BODY}}),
        close=AsyncMock(),
    )
    monkeypatch.setattr("agent.research.enrich.SearXNGClient", lambda *_a: searcher)
    monkeypatch.setattr("agent.research.enrich.ScraperClient", lambda *_a: scraper)
    monkeypatch.setattr("agent.research.enrich.LLMClient", lambda *_a: llm)
    result = await run_enrich_pipeline(
        [{"company": "Acme"}],
        {"revenue": SimpleNamespace(description="quasar omega revenue")},
        llm_model="fixture",
    )
    assert MARKER in llm.prompts[0]
    assert result[0]["enrichments"]["revenue"]["value"] == "42 million"
    assert_coverage(result[0]["evidence_coverage"], source_count=1)
    assert scraper.scrape.await_count == 1


@pytest.mark.asyncio
async def test_enrichment_bounds_scheduled_tasks_and_preserves_order(monkeypatch):
    items = [{"company": f"Entity-{index}"} for index in range(64)]
    fields = {
        "revenue": SimpleNamespace(description="Annual revenue"),
        "location": SimpleNamespace(description="Headquarters"),
    }
    first_wave = asyncio.Event()
    release_searches = asyncio.Event()
    row_four_completed = asyncio.Event()
    started = []

    async def search(query, *, limit):
        assert limit == 5
        index = int(query.split()[0].removeprefix("Entity-"))
        assert query.endswith(" company")
        started.append(index)
        if len(started) == 3:
            first_wave.set()
        await release_searches.wait()
        if index == 0:
            await row_four_completed.wait()
            return [], SearchHealth()
        return [
            {"url": f"https://example.test/{index}"},
            {"url": "https://example.test/unused"},
        ], SearchHealth()

    async def scrape(url):
        if url.endswith("/1"):
            return {"success": False}
        return {"success": True, "data": {"markdown": "Fixture evidence."}}

    async def generate(*, user_prompt, system_prompt, stage):
        assert stage == "enrich"
        assert "- revenue: Annual revenue\n- location: Headquarters" in user_prompt
        source = user_prompt.split("Source URL: ", 1)[1].splitlines()[0]
        assert source != "https://example.test/unused"
        if source.endswith("/2"):
            raise OSError("fixture LLM failed")
        if source.endswith("/3"):
            row_four_completed.set()
        return json.dumps({"revenue": {"value": source}, "location": "Fixture city"})

    searcher = SimpleNamespace(search=AsyncMock(side_effect=search), close=AsyncMock())
    scraper = SimpleNamespace(scrape=AsyncMock(side_effect=scrape), close=AsyncMock())
    llm = SimpleNamespace(generate=AsyncMock(side_effect=generate), close=AsyncMock())
    monkeypatch.setattr("agent.research.enrich.SearXNGClient", lambda *_a: searcher)
    monkeypatch.setattr("agent.research.enrich.ScraperClient", lambda *_a: scraper)
    monkeypatch.setattr("agent.research.enrich.LLMClient", lambda *_a: llm)
    task = asyncio.create_task(
        run_enrich_pipeline(items, fields, "company", "high", llm_model="fixture")
    )
    try:
        async with asyncio.timeout(5):
            await first_wave.wait()
            pending = [
                candidate
                for candidate in asyncio.all_tasks()
                if candidate.get_coro().__qualname__.startswith(
                    "run_enrich_pipeline.<locals>."
                )
            ]
            assert len(pending) == 3
            assert started == [0, 1, 2]
            release_searches.set()
            result = await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert sorted(started) == list(range(len(items)))
    assert [row["item"] for row in result] == items
    assert result[0]["enrichments"] == result[1]["enrichments"] == {}
    assert result[2]["enrichments"] == {
        name: {"value": None, "source": "https://example.test/2"} for name in fields
    }
    assert result[-1]["enrichments"] == {
        "revenue": {
            "value": "https://example.test/63",
            "source": "https://example.test/63",
        },
        "location": {"value": "Fixture city", "source": "https://example.test/63"},
    }
    assert scraper.scrape.await_count == len(items) - 1
    assert llm.generate.await_count == len(items) - 2
    assert all(
        client.close.await_count == len(items) for client in (searcher, scraper, llm)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_request", [True, False])
async def test_enrichment_drains_workers_before_propagating_failure(
    monkeypatch, cancel_request
):
    started = []
    first_wave = asyncio.Event()
    fail_search = asyncio.Event()

    async def search(query, *, limit):
        started.append(query)
        if len(started) == 3:
            first_wave.set()
        if query == "Entity-0":
            await fail_search.wait()
            raise OSError("fixture search failed")
        await asyncio.Future()

    async def close():
        # Exercise cleanup that yields after cancellation.
        await asyncio.sleep(0)

    searcher = SimpleNamespace(
        search=AsyncMock(side_effect=search), close=AsyncMock(side_effect=close)
    )
    scraper = SimpleNamespace(scrape=AsyncMock(), close=AsyncMock(side_effect=close))
    llm = SimpleNamespace(generate=AsyncMock(), close=AsyncMock(side_effect=close))
    monkeypatch.setattr("agent.research.enrich.SearXNGClient", lambda *_a: searcher)
    monkeypatch.setattr("agent.research.enrich.ScraperClient", lambda *_a: scraper)
    monkeypatch.setattr("agent.research.enrich.LLMClient", lambda *_a: llm)
    items = [{"company": f"Entity-{index}"} for index in range(12)]
    task = asyncio.create_task(run_enrich_pipeline(items, {}, llm_model="fixture"))
    try:
        async with asyncio.timeout(5):
            await first_wave.wait()
            if cancel_request:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                fail_search.set()
                with pytest.raises(OSError, match="fixture search failed"):
                    await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert started == ["Entity-0", "Entity-1", "Entity-2"]
    assert all(client.close.await_count == 3 for client in (searcher, scraper, llm))
    scraper.scrape.assert_not_awaited()
    llm.generate.assert_not_awaited()
