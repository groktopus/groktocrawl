"""Compare the v2 Ask API and the retained portal on frozen provider twins."""

import asyncio
import json
import os
import sys
from importlib import import_module
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

import httpx
import pytest
from agent.rate_limiter import DisabledRateLimiter
from agent.routes.agent import router as v2_router
from playwright.async_api import async_playwright
from portal import retained_proxy

from common.portal_owner import PROXY_TOKEN_HEADER, SUBJECT_HEADER
from evals.answer_evals import grading, harness, portal_baseline
from evals.answer_evals.provenance import get_commit_sha
from tests.browser import native_portal_journey as journey
from tests.browser import portal_browser_timing as timing
from tests.browser import portal_profile_qualification as qualification

durable_apps = qualification.durable_apps
provider_twin = qualification.provider_twin

FIXTURE_DEADLINE_SECONDS = 18


async def measure_v2(origin, case, twin):
    twin.select(case)
    started = perf_counter()
    citation_digest = None
    first = None
    usable = None
    failure = None
    try:
        async with (
            asyncio.timeout(FIXTURE_DEADLINE_SECONDS),
            httpx.AsyncClient(
                base_url=origin,
                headers={
                    "Origin": origin,
                    PROXY_TOKEN_HEADER: journey.PROOF,
                    SUBJECT_HEADER: "fast-ask-comparison",
                },
                trust_env=False,
            ) as client,
        ):
            result, first = await qualification._stream_incumbent(
                client, case, "ask", started
            )
            assert result["protocol"]["success"]
            assert all(
                grading.GRADERS[grader](result, case)["pass"]
                for grader in grading.applicable_graders(case)
            )
            usable = qualification._milliseconds(started)
            citation_digest = timing.citation_mapping_digest(result["citations"])
    except Exception as exc:
        failure = type(exc).__name__
    return {
        "http_ms": {"first_content": first, "usable_answer": usable},
        "citation_mapping_digest": citation_digest,
        "provider_calls": dict(twin.calls),
        "failure": failure,
        "elapsed_ms": qualification._milliseconds(started),
    }


def summarize(pairs):
    first = ("first_content", "usable_answer")
    save_lag = qualification._percentiles(
        [pair["fast_ask"]["save_lag_ms"] for pair in pairs]
    )
    invariants = all(
        not any(pair[arm]["failure"] for arm in pair)
        and pair["fresh_v2"]["citation_mapping_digest"]
        == pair["fast_ask"]["citation_mapping_digest"]
        and pair["fresh_v2"]["provider_calls"] == pair["fast_ask"]["provider_calls"]
        and pair["fast_ask"]["direct_stream_status"] == [200]
        for pair in pairs
    )
    return {
        "trials": pairs,
        "fresh_v2_http_ms": {
            stage: qualification._percentiles(
                [pair["fresh_v2"]["http_ms"][stage] for pair in pairs]
            )
            for stage in first
        },
        "fast_ask_browser_ms": {
            stage: qualification._percentiles(
                [pair["fast_ask"]["browser_ms"][stage] for pair in pairs]
            )
            for stage in timing.STAGES
        },
        "save_lag_ms": save_lag,
        "invariants_pass": invariants,
    }


async def measure_contention(browser, origin, case, twin, caplog, state):
    # Occupy both actual save permits before starting the timed attempt. The
    # watchdog lets a regressed path finish so it can still emit its evidence.
    slots = state.ask_save_slots = asyncio.Semaphore(2)
    await slots.acquire()
    await slots.acquire()
    released = False
    copied_while_queued = False

    def release():
        nonlocal released
        if not released:
            released = True
            slots.release()
            slots.release()

    def after_copy():
        nonlocal copied_while_queued
        copied_while_queued = not released
        release()

    watchdog = asyncio.get_running_loop().call_later(10, release)
    try:
        attempt = await timing.measure(
            browser,
            origin,
            case,
            twin,
            caplog,
            on_usable=after_copy,
            deadline=FIXTURE_DEADLINE_SECONDS,
        )
        return {**attempt, "copied_while_queued": copied_while_queued}
    finally:
        watchdog.cancel()
        release()


@pytest.mark.parametrize("engine", ["chromium", "firefox"])
@pytest.mark.asyncio
async def test_fast_ask_comparison(
    engine, durable_apps, provider_twin, monkeypatch, tmp_path, caplog
):
    _, corpus = harness.validate_corpus()
    cases = [
        case
        for case in corpus
        if case["id"] in portal_baseline.CASES and case["target"] == "answer"
    ]
    assert len(cases) == 2
    native = durable_apps[0][0]
    native.include_router(v2_router)
    native.state.rate_limiter = DisabledRateLimiter()
    native.state.max_searches_per_request = 5
    native.state.semantic_url = "http://semantic-disabled.invalid"
    native.state.research_memory = None
    portal_module = import_module("portal.app")
    journey.configure_sign_in(monkeypatch, tmp_path, native.state.valkey_url, "proxy")
    monkeypatch.setenv("GROKTOCRAWL_PORTAL_TIMING_FIXTURE", "1")
    timing.capture_stages(monkeypatch, caplog)
    original_forward = retained_proxy._forward

    async def local_forward(method, url, *args):
        return await original_forward(method, destination + urlsplit(url).path, *args)

    monkeypatch.setattr(retained_proxy, "_forward", local_forward)
    report = {
        "engine": engine,
        "revision": get_commit_sha(),
        "fixture_deadline_seconds": FIXTURE_DEADLINE_SECONDS,
        "cases": {},
    }
    async with (
        journey.configured_agent(native, tmp_path / "private"),
        journey.live_http.local_http_api(native) as destination,
        journey.live_http.local_http_api(journey.portal) as origin,
        async_playwright() as playwright,
    ):
        monkeypatch.setenv("PORTAL_PUBLIC_ORIGIN", origin)
        monkeypatch.setattr(portal_module, "ANSWER_URL", destination + "/v2/answer")
        browser = await getattr(playwright, engine).launch()
        try:
            for case in cases:
                pairs = []
                for repeat in range(timing.REPEATS):
                    pair = {}
                    order = ("fresh_v2", "fast_ask")
                    for arm in order if repeat % 2 == 0 else reversed(order):
                        retained = arm == "fast_ask"
                        pair[arm] = (
                            await timing.measure(
                                browser,
                                origin,
                                case,
                                provider_twin,
                                caplog,
                                deadline=FIXTURE_DEADLINE_SECONDS,
                            )
                            if retained
                            else await measure_v2(origin, case, provider_twin)
                        )
                    pairs.append(pair)
                entry = summarize(pairs)
                entry["fixture_digest"] = harness.canonical_case_hash(case)
                report["cases"][case["id"]] = entry

                entry["save_contention"] = await measure_contention(
                    browser, origin, case, provider_twin, caplog, native.state
                )
        finally:
            await browser.close()
    output = os.environ.get("PORTAL_FAST_ASK_COMPARISON_REPORT")
    serialized = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if output:
        Path(f"{output}-{engine}.json").write_text(serialized)
    else:
        sys.stdout.write(serialized)
    for entry in report["cases"].values():
        assert entry["invariants_pass"], entry
        assert entry["save_contention"]["failure"] is None, entry
        assert entry["save_contention"]["copied_while_queued"], entry
        assert entry["save_contention"]["direct_stream_status"] == [200], entry
        assert (
            entry["save_contention"]["provider_calls"]
            == entry["trials"][0]["fast_ask"]["provider_calls"]
        ), entry


@pytest.mark.asyncio
async def test_ask_connection_isolation_and_slot_cleanup():
    from agent.experimental.artifact_authority import ArtifactAuthority
    from agent.experimental.portal_ask_storage import AskAuthority
    from agent.experimental.storage_admission import StorageAdmission, StorageBusyError

    dsn = os.environ["DURABLE_RESEARCH_POSTGRES_DSN"]
    qualification.require_loopback_store(os.environ["DURABLE_RESEARCH_REDIS_URL"], dsn)
    authority = ArtifactAuthority(dsn, admission=StorageAdmission(1))
    warm = AskAuthority(authority)
    try:
        async with warm._transaction() as first:
            pid = first.info.backend_pid
            await first.execute("SET application_name = 'previous_owner'")
            with pytest.raises(StorageBusyError):
                async with warm._transaction():
                    pytest.fail("nested checkout must obey the shared limit")
        async with warm._transaction(read=True) as second:
            assert second.info.backend_pid == pid
            row = await (await second.execute("SHOW application_name")).fetchone()
            assert row["application_name"] != "previous_owner"
        with pytest.raises(asyncio.CancelledError):
            async with warm._transaction():
                raise asyncio.CancelledError
        assert first.closed
        warm._idle_seconds = 0.01
        async with warm._transaction() as third:
            assert not third.closed
        async with asyncio.timeout(5):
            while not third.closed:
                await asyncio.sleep(0.01)
        async with authority._transaction() as fourth:
            assert not fourth.closed
    finally:
        await warm.close()
