import asyncio

import pytest
from agent.research import claim_baseline
from agent.research.claim_baseline import (
    BaselineAllocation,
    BaselineProviders,
    prepare_shadow_baseline,
)
from agent.research.claim_challenge import ChallengeBudget
from agent.research.claim_shadow_store import (
    read_baseline_preparation,
    reserve_baseline_dispatch,
    write_baseline_preparation,
)

from .test_issue621_final_synthesis import clients
from .test_issue624_source_registry import _patch_research_clients


@pytest.fixture
def allocation():
    return BaselineAllocation(
        schema_version="claim-baseline-allocation/1",
        objective="What changed?",
        scope_id="disposable-fixture",
        research_id="baseline-fixture",
        policy_version="frozen-policy",
        total_searches=3,
        total_credits=2,
        deadline_ms=2000,
        followup=ChallengeBudget(
            search_queries=2,
            fetch_attempts=2,
            scrape_credits=2,
            model_attempts=2,
            elapsed_ms=2000,
        ),
    )


PROVIDERS = BaselineProviders(
    llm_url="http://llm-fixture/v1",
    llm_key="",
    llm_model="fixture",
    search_url="http://search-fixture",
    scraper_url="http://scraper-fixture",
)


@pytest.mark.asyncio
async def test_preparation_captures_first_pass_and_actual_gap_plan(
    allocation, tmp_path
):
    directory = tmp_path / "baseline"
    directory.mkdir(mode=0o700)
    reserve_baseline_dispatch(directory, allocation)

    all_clients = clients()
    all_clients[0].search_attempts = 2
    with _patch_research_clients(*all_clients, gaps=True):
        result = await prepare_shadow_baseline(allocation, PROVIDERS)

    assert result.outcome == "complete"
    assert result.ordinary_job is not None and result.control is not None
    assert result.ordinary_job.arm == "ordinary_followup"
    assert result.ordinary_job.ordinary_queries == ("gap",)
    assert [c.url for c in result.ordinary_job.baseline_captures] == [
        "https://example.com/first"
    ]
    assert result.control["sources"] == [
        "https://example.com/first",
        "https://example.com/second",
    ]
    assert result.ordinary_job.budget.search_queries == 1
    assert result.ordinary_job.budget.fetch_attempts == 1
    assert result.ordinary_job.budget.scrape_credits == 1
    write_baseline_preparation(directory, result)
    restored = read_baseline_preparation(directory, allocation)
    assert restored.ordinary_job == result.ordinary_job
    assert restored.control == result.control
    with pytest.raises(FileExistsError):
        reserve_baseline_dispatch(directory, allocation)
    with pytest.raises(ValueError, match="different allocation"):
        read_baseline_preparation(
            directory, allocation.model_copy(update={"total_searches": 4})
        )


@pytest.mark.asyncio
async def test_sealed_preparation_search_limit_keeps_live_followup_allowance(
    allocation, monkeypatch
):
    parameters = []
    run_research = claim_baseline.run_research

    async def record(*args, **kwargs):
        parameters.append(kwargs["max_searches_per_request"])
        return await run_research(*args, **kwargs)

    monkeypatch.setattr(claim_baseline, "run_research", record)
    all_clients = clients()
    all_clients[0].search_attempts = 1
    with _patch_research_clients(*all_clients, gaps=True):
        result = await prepare_shadow_baseline(
            allocation.model_copy(update={"preparation_search_limit": 1}), PROVIDERS
        )

    assert parameters == [1]
    assert result.outcome == "complete"
    assert result.first_pass is not None
    assert result.first_pass.search_attempts == 1
    assert result.ordinary_job is not None
    assert result.ordinary_job.budget.search_queries == 2
    assert result.ordinary_job.ordinary_queries == ("gap",)


@pytest.mark.asyncio
async def test_preparation_timeout_records_unavailable_control(allocation, monkeypatch):
    async def stall(*_args, **_kwargs):
        await asyncio.Future()

    monkeypatch.setattr("agent.research.claim_baseline.run_research", stall)
    result = await prepare_shadow_baseline(
        allocation.model_copy(update={"deadline_ms": 1}), PROVIDERS
    )
    assert result.outcome == "deadline"
    assert result.ordinary_job is None
    assert result.control is None
