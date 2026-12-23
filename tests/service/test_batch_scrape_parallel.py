"""Tests for parallel batch scrape scheduling (ADR-0051)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest


async def _run_batch(
    urls: list[str],
    scrape_side_effect,
    *,
    max_concurrency: int = 3,
    fetch_budget: int = 0,
    job_id: str = "batch-parallel",
):
    from agent.worker import _process_batch_scrape_async

    mock_store = MagicMock()
    mock_store.get_job.return_value = {"status": "processing"}
    mock_store.get_completed.return_value = len(urls)
    mock_scraper = MagicMock()
    mock_scraper.scrape = AsyncMock(side_effect=scrape_side_effect)
    mock_scraper.close = AsyncMock()
    mock_deliver_webhook = AsyncMock()
    mock_metrics = MagicMock()
    mock_metrics.counter.return_value.inc = MagicMock()
    mock_metrics.histogram.return_value.observe = MagicMock()

    with (
        patch("agent.worker.JobStore", return_value=mock_store),
        patch("agent.worker.ScraperClient", return_value=mock_scraper),
        patch(
            "agent.worker.get_admission",
            return_value=SimpleNamespace(budget_for=lambda _tier: fetch_budget),
        ),
        patch("agent.worker.deliver_webhook", mock_deliver_webhook),
        patch("agent.worker.METRICS", mock_metrics),
        patch(
            "agent.worker.load_settings",
            return_value=MagicMock(
                valkey_host="valkey",
                valkey_port=6379,
                valkey_db=0,
                crawl_max_duration_seconds=1800,
                crawl_idle_timeout_seconds=300,
            ),
        ),
        patch("agent.worker._index_batch_async", AsyncMock()),
    ):
        await _process_batch_scrape_async(
            job_id=job_id,
            urls=urls,
            scraper_url="http://scraper:8001",
            max_concurrency=max_concurrency,
        )

    return mock_store, mock_scraper


def _success(url: str, title: str = "T") -> dict:
    return {
        "success": True,
        "data": {"markdown": f"# {url}", "metadata": {"og": {"title": title}}},
    }


@pytest.mark.asyncio
async def test_pages_are_order_preserving_under_parallelism():
    """Results are index-keyed so pages stay in input URL order."""
    urls = [f"https://x.com/{i}" for i in range(4)]

    async def _scrape(url: str, **kwargs) -> dict:
        # Reverse-completion: later URLs finish first.
        await asyncio.sleep(0.04 - (int(url.rsplit("/", 1)[1]) * 0.01))
        return _success(url)

    store, _scraper = await _run_batch(urls, _scrape, max_concurrency=4)

    payload = store.complete_job.call_args[0][1]
    assert [p["url"] for p in payload["pages"]] == urls


@pytest.mark.asyncio
async def test_concurrency_is_bounded_by_max_concurrency():
    """Scheduling is bounded by min(max_concurrency, global fetch budget)."""
    urls = [f"https://x.com/{i}" for i in range(8)]
    active = 0
    peak = 0

    async def _scrape(url: str, **kwargs) -> dict:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return _success(url)

    _store, _scraper = await _run_batch(urls, _scrape, max_concurrency=2)
    assert peak == 2


@pytest.mark.asyncio
async def test_errors_are_order_preserving():
    """Error entries also follow input order under parallelism."""
    urls = ["https://x.com/a", "https://x.com/b", "https://x.com/c"]

    async def _scrape(url: str, **kwargs) -> dict:
        if url.endswith("/b"):
            raise ConnectionError("boom")
        await asyncio.sleep(0.01)
        return _success(url)

    store, _scraper = await _run_batch(urls, _scrape, max_concurrency=3)

    payload = store.complete_job.call_args[0][1]
    assert [p["url"] for p in payload["pages"]] == [
        "https://x.com/a",
        "https://x.com/c",
    ]
    assert [e["url"] for e in payload["errors"]] == ["https://x.com/b"]
    assert "boom" in payload["errors"][0]["error"]


@pytest.mark.asyncio
async def test_partial_results_still_complete_job():
    """A batch with failures still calls complete_job (not fail_job)."""
    urls = ["https://x.com/a", "https://x.com/b"]

    async def _scrape(url: str, **kwargs) -> dict:
        if url.endswith("/b"):
            raise ConnectionError("boom")
        return _success(url)

    store, _scraper = await _run_batch(urls, _scrape, max_concurrency=2)

    store.complete_job.assert_called_once()
    store.fail_job.assert_not_called()
    payload = store.complete_job.call_args[0][1]
    assert len(payload["pages"]) == 1
    assert len(payload["errors"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url_count", "requested", "fetch_budget", "workers"),
    [(0, 50, 0, 0), (1, 50, 0, 1), (4, 3, 2, 2), (40, 3, 0, 3), (51, 51, 0, 50)],
)
async def test_batch_bounds_number_of_workers(
    url_count, requested, fetch_budget, workers
):
    urls = [f"https://fixture.test/{index}" for index in range(url_count)]

    async def _scrape(url: str, **kwargs) -> dict:
        raise ConnectionError("boom")

    created = 0
    real_create_task = asyncio.create_task

    def _spy(coro, **kwargs):
        nonlocal created
        created += 1
        return real_create_task(coro, **kwargs)

    with patch("asyncio.create_task", side_effect=_spy):
        store, scraper = await _run_batch(
            urls, _scrape, max_concurrency=requested, fetch_budget=fetch_budget
        )

    # The fixture errors on each URL, leaving no background indexing tasks.
    assert created == workers
    payload = store.complete_job.call_args[0][1]
    assert payload["total"] == len(urls)
    assert len(payload["errors"]) == len(urls)
    scraper.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_batch_waits_for_workers_to_finish():
    started = asyncio.Event()
    released = asyncio.Event()

    async def _scrape(_url):
        started.set()
        try:
            await asyncio.Future()
        finally:
            released.set()

    task = asyncio.create_task(_run_batch(["https://fixture.test/"], _scrape))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert released.is_set()


@pytest.mark.asyncio
async def test_batch_completes_all_pages_above_requested_worker_ceiling():
    urls = [f"https://fixture.test/{index}" for index in range(53)]
    active = peak = 0

    async def _scrape(url):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0)
            return _success(url)
        finally:
            active -= 1

    store, scraper = await _run_batch(urls, _scrape, max_concurrency=53)
    result = store.complete_job.call_args.args[1]
    assert result["errors"] == []
    assert [page["url"] for page in result["pages"]] == urls
    assert result["completed"] == len(urls)
    assert peak == 50
    scraper.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, 3),
        ({"max_concurrency": 1}, 1),
        ({"maxConcurrency": 50}, 50),
        ({"max_concurrency": 0}, None),
        ({"max_concurrency": -1}, None),
        ({"maxConcurrency": 51}, 51),
        ({"max_concurrency": 1.5}, None),
        ({"max_concurrency": "3"}, 3),
    ],
)
async def test_batch_request_validates_concurrency_before_creating_job(
    monkeypatch, options, expected
):
    from agent import auth
    from agent.app import create_app

    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    app = create_app()
    store = MagicMock()
    store.create_job.return_value = "batch-fixture"
    app.state.job_store = store

    def close_job(_request, _job_id, job):
        job.close()

    with patch("agent.job_execution.submit_job", side_effect=close_job) as submit:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            response = await client.post(
                "/v2/batch/scrape", json={"urls": ["https://fixture.test/"], **options}
            )

    if expected is None:
        assert response.status_code == 422
        assert response.json()["error_code"] == "INVALID_REQUEST"
        store.create_job.assert_not_called()
        submit.assert_not_called()
    else:
        assert response.status_code == 200
        assert response.json()["id"] == "batch-fixture"
        assert (
            store.create_job.call_args.kwargs["payload"]["max_concurrency"] == expected
        )
        submit.assert_called_once()


@pytest.mark.asyncio
async def test_store_status_check_is_bounded_not_up_front_burst():
    """Per-URL store checks run inside bounded workers, not as an up-front burst."""
    from agent.worker import _process_batch_scrape_async

    urls = [f"https://x.com/{i}" for i in range(20)]
    max_concurrency = 3

    get_job_calls = 0
    scrape_started = asyncio.Event()
    release = asyncio.Event()

    def _count_get_job(_job_id: str) -> dict:
        nonlocal get_job_calls
        get_job_calls += 1
        return {"status": "processing"}

    mock_store = MagicMock()
    mock_store.get_job = MagicMock(side_effect=_count_get_job)
    mock_store.get_completed.return_value = len(urls)

    mock_scraper = MagicMock()

    async def _scrape(url: str, **kwargs) -> dict:
        scrape_started.set()
        await release.wait()
        return _success(url)

    mock_scraper.scrape = AsyncMock(side_effect=_scrape)
    mock_scraper.close = AsyncMock()
    mock_deliver_webhook = AsyncMock()
    mock_metrics = MagicMock()
    mock_metrics.counter.return_value.inc = MagicMock()
    mock_metrics.histogram.return_value.observe = MagicMock()

    with (
        patch("agent.worker.JobStore", return_value=mock_store),
        patch("agent.worker.ScraperClient", return_value=mock_scraper),
        patch("agent.worker.deliver_webhook", mock_deliver_webhook),
        patch("agent.worker.METRICS", mock_metrics),
        patch(
            "agent.worker.load_settings",
            return_value=MagicMock(
                valkey_host="valkey",
                valkey_port=6379,
                valkey_db=0,
                crawl_max_duration_seconds=1800,
                crawl_idle_timeout_seconds=300,
            ),
        ),
        patch("agent.worker._index_batch_async", AsyncMock()),
    ):
        task = asyncio.create_task(
            _process_batch_scrape_async(
                job_id="batch-burst",
                urls=urls,
                scraper_url="http://scraper:8001",
                max_concurrency=max_concurrency,
            )
        )
        await asyncio.wait_for(scrape_started.wait(), timeout=1.0)

        # At most the up-front check plus one check per running worker — never
        # one synchronous get_job per URL before the concurrency limit applies.
        assert get_job_calls <= max_concurrency + 1

        release.set()
        await task

    # Every URL still received its per-URL cancellation/status check.
    assert mock_store.get_job.call_count == len(urls) + 1
