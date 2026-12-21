"""A/A timing of real retained browser journeys with disposable stores."""

import asyncio
import json
import logging
import os
import sys
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import ZipFile

import pytest
from agent.experimental import portal_timing
from playwright.async_api import async_playwright, expect
from portal import retained_proxy

from evals.answer_evals import grading, harness, portal_baseline
from evals.answer_evals.provenance import get_commit_sha
from tests.browser import native_portal_journey as journey
from tests.browser import portal_profile_qualification as qualification

durable_apps = qualification.durable_apps
provider_twin = qualification.provider_twin

DEADLINE_SECONDS = 180
REPEATS = 5
STAGES = (
    "admitted",
    "first_content",
    "usable_answer",
    "saved_ack",
    "zip_eligible",
    "zip_available",
)
LOGGER = "agent.experimental.portal_timing"


def capture_stages(monkeypatch, caplog):
    # The loopback services configure their own root handlers. Keep the timing
    # sink local to this fixture, independent of application logging policy.
    logger = logging.Logger(LOGGER, level=logging.INFO)
    logger.addHandler(caplog.handler)
    monkeypatch.setattr(portal_timing, "logger", logger)


SOURCE_PAINT = """
document.addEventListener('DOMContentLoaded', () => {
    const sources = document.querySelector('#sources');
    new MutationObserver(() => {
        if (!sources.children.length || window.firstSourcePaint !== undefined) return;
        requestAnimationFrame(() => requestAnimationFrame(() => {
            if (sources.children.length && sources.getClientRects().length &&
                window.firstSourcePaint === undefined) window.firstSourcePaint = performance.now();
        }));
    }).observe(sources, {childList: true});
});
"""


def citation_mapping_digest(citations):
    pairs = sorted((citation["index"], citation["url"]) for citation in citations)
    return sha256(json.dumps(pairs).encode()).hexdigest()


async def measure(
    browser, origin, case, twin, caplog, *, on_usable=None, deadline=DEADLINE_SECONDS
):
    context, page = await journey.open_browser_owner(
        browser, origin, "timing-" + uuid4().hex
    )
    await page.add_init_script(SOURCE_PAINT)
    await page.add_init_script("""
        window.portalTiming = [];
        window.addEventListener('groktocrawl:portal-timing', event => {
            window.portalTiming.push(event.detail);
        });
    """)
    direct_stream = []

    def record_response(response):
        if urlsplit(response.url).path.endswith("/ask-stream"):
            direct_stream.append(response.status)

    page.on("response", record_response)
    caplog.clear()
    twin.select(case)
    started = perf_counter()
    metrics = dict.fromkeys(STAGES)
    run_id = None
    saved = None
    failure = None
    citation_digest = None
    export_started = None
    started_at = None
    try:
        async with asyncio.timeout(deadline):
            await page.goto(origin)
            await page.get_by_role("textbox", name="Research question").fill(
                case["query"]
            )
            submit = page.get_by_role("button", name="Ask", exact=True)
            await expect(submit).to_be_enabled()
            started = perf_counter()
            await submit.click()
            await page.wait_for_function(
                "window.portalTiming.some(event => event.stage === 'usable_answer')",
                timeout=0,
            )
            run_id = await page.evaluate(
                "window.portalTiming.find(event => event.stage === 'submit').runId"
            )
            copied = await journey.copy_result(page)
            if on_usable is not None:
                on_usable()
            await page.wait_for_function(
                "window.portalTiming.some(event => event.stage === 'saved_ack')",
                timeout=0,
            )
            before_reads = dict(twin.calls)
            saved_response = await context.request.get(
                origin + journey.API + "workspace/" + run_id
            )
            saved = await saved_response.json()
            presentation = saved["presentation"]
            result = {
                "protocol": {"status": saved_response.status, "success": True},
                "answer": presentation["answer_markdown"],
                "sources": presentation["sources"],
                "citations": presentation["citations"],
            }
            assert all(
                grading.GRADERS[grader](result, case)["pass"]
                for grader in grading.applicable_graders(case)
            )
            citation_digest = citation_mapping_digest(result["citations"])
            assert copied == presentation["copy_markdown"]
            export_started = await page.evaluate("performance.now()")
            _, archive = await journey.download_result(page)
            with ZipFile(BytesIO(archive)) as bundle:
                assert bundle.read("research.md") == copied.encode("utf-8")
            if presentation["citations"]:
                journey.assert_archive(archive, copied, run_id)
            assert twin.calls == before_reads
    except Exception as exc:
        failure = type(exc).__name__
    finally:
        elapsed_ms = round((perf_counter() - started) * 1000, 3)
        # Only stage names and relative durations leave the browser.
        for event in await page.evaluate("window.portalTiming || []"):
            if event["stage"] == "submit" and run_id is None:
                run_id = event["runId"]
            if event["runId"] != run_id:
                continue
            if event["stage"] == "submit":
                started_at = event["time"]
            elif (
                started_at is not None
                and event["stage"] in metrics
                and metrics[event["stage"]] is None
            ):
                metrics[event["stage"]] = round(event["time"] - started_at, 3)
        sources_painted = await page.evaluate("window.firstSourcePaint ?? null")
        metrics["first_sources"] = (
            round(sources_painted - started_at, 3)
            if sources_painted is not None and started_at is not None
            else None
        )
        transport = await page.evaluate("""() => performance.getEntriesByType('resource')
            .flatMap(entry => {
                const url = new URL(entry.name);
                if (url.origin !== location.origin) return [];
                const [, route, id, action] = url.pathname.split('/').slice(2);
                if (!id || !['runs', 'workspace'].includes(route)) return [];
                return [{kind: action === 'ask-stream' ? 'direct_stream' :
                    action === 'events' ? 'replay' :
                    route === 'runs' ? 'status' : 'workspace',
                    elapsed_ms: entry.duration}];
            })""")
        server = {
            row.portal_stage: round(row.portal_elapsed_ms, 3)
            for row in caplog.records
            if getattr(row, "portal_run_id", None) == run_id and row.name == LOGGER
        }
        if saved and saved.get("research_id"):
            await context.request.delete(
                origin + journey.API + "research/" + saved["research_id"],
                headers={"Origin": origin},
            )
        await context.close()
    if failure:
        metrics["usable_answer"] = None
    usable = metrics["usable_answer"]
    saved_ack = metrics["saved_ack"]
    return {
        "browser_ms": metrics,
        "citation_mapping_digest": citation_digest,
        "direct_stream_status": direct_stream,
        "combined_save_and_delivery_ms": (
            max(usable, saved_ack)
            if usable is not None and saved_ack is not None
            else None
        ),
        "save_lag_ms": (
            max(0, saved_ack - usable)
            if usable is not None and saved_ack is not None
            else None
        ),
        "export_requested_ms": export_started - started_at
        if export_started is not None and started_at is not None
        else None,
        "transport": transport,
        "server_ms": server,
        "provider_calls": dict(twin.calls),
        "failure": failure,
        "elapsed_ms": elapsed_ms,
    }


@pytest.mark.parametrize("engine", ["chromium", "firefox"])
@pytest.mark.asyncio
async def test_browser_aa(
    engine, durable_apps, provider_twin, monkeypatch, tmp_path, caplog
):
    _, corpus = harness.validate_corpus()
    cases = {
        case["id"]: case
        for case in corpus
        if case["id"] in portal_baseline.CASES and case["target"] == "answer"
    }
    assert len(cases) == 2
    native = durable_apps[0][0]
    journey.configure_sign_in(monkeypatch, tmp_path, native.state.valkey_url, "proxy")
    monkeypatch.setenv("GROKTOCRAWL_PORTAL_TIMING_FIXTURE", "1")
    capture_stages(monkeypatch, caplog)
    original_forward = retained_proxy._forward

    async def local_forward(method, url, *args):
        return await original_forward(method, destination + urlsplit(url).path, *args)

    monkeypatch.setattr(retained_proxy, "_forward", local_forward)
    report = {"engine": engine, "revision": get_commit_sha(), "cases": {}}
    async with (
        journey.configured_agent(native, tmp_path / "private"),
        journey.live_http.local_http_api(native) as destination,
        journey.live_http.local_http_api(journey.portal) as origin,
        async_playwright() as playwright,
    ):
        monkeypatch.setenv("PORTAL_PUBLIC_ORIGIN", origin)
        browser = await getattr(playwright, engine).launch()
        try:
            for case_id, case in cases.items():
                arms = {"a": [], "a_repeat": []}
                for repeat in range(REPEATS):
                    order = list(arms) if repeat % 2 == 0 else list(reversed(arms))
                    for arm in order:
                        arms[arm].append(
                            await measure(browser, origin, case, provider_twin, caplog)
                        )
                report["cases"][case_id] = {
                    "fixture_digest": harness.canonical_case_hash(case),
                    "trials": arms,
                    "paired_delta_ms": {
                        stage: qualification._percentiles(
                            [
                                second["browser_ms"][stage] - first["browser_ms"][stage]
                                if first["browser_ms"][stage] is not None
                                and second["browser_ms"][stage] is not None
                                else None
                                for first, second in zip(
                                    arms["a"], arms["a_repeat"], strict=True
                                )
                            ]
                        )
                        for stage in STAGES
                    },
                    "retention_ms": {
                        arm: {
                            stage: qualification._percentiles(
                                [trial[stage] for trial in trials]
                            )
                            for stage in (
                                "combined_save_and_delivery_ms",
                                "save_lag_ms",
                            )
                        }
                        for arm, trials in arms.items()
                    },
                    "browser_ms": {
                        arm: {
                            stage: qualification._percentiles(
                                [trial["browser_ms"][stage] for trial in trials]
                            )
                            for stage in STAGES
                        }
                        for arm, trials in arms.items()
                    },
                }
        finally:
            await browser.close()

    output = os.environ.get("PORTAL_BROWSER_TIMING_REPORT")
    serialized = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if output:
        Path(f"{output}-{engine}.json").write_text(serialized)
    else:
        sys.stdout.write(serialized)
    for result in report["cases"].values():
        arms = result["trials"]
        for a, repeated in zip(arms["a"], arms["a_repeat"], strict=True):
            for attempt in (a, repeated):
                assert attempt["failure"] is None, attempt
                assert all(
                    attempt["browser_ms"][stage] is not None for stage in STAGES
                ), attempt
                assert {"admission", "provider", "publication", "durable_handoff"} <= (
                    attempt["server_ms"].keys()
                ), attempt
            assert a["provider_calls"] == repeated["provider_calls"]
