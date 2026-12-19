"""Measure the incumbent portal streams with the pinned answer-eval twins.

This diagnostic runs in-process and does not qualify deployment latency.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import platform
from collections import Counter
from contextlib import AsyncExitStack
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from agent.rate_limiter import DisabledRateLimiter
from agent.routes.agent import router
from fastapi import FastAPI

from evals.answer_evals import grading, harness, routing
from evals.answer_evals.provenance import get_commit_sha

CASES = (
    "positive-001-answer-grounded",
    "negative-006-answer-empty-search",
    "positive-003-research-grounded",
    "negative-008-research-contradictory",
)
REPEATS = 10
_PROGRESS = {"sources_pending", "source_scraped", "sources", "token"}
_HTTP_CLIENT = httpx.AsyncClient


def _watch_stream(app, timings: dict[str, float]):
    async def watched(scope, receive, send):
        async def observe(message):
            if message["type"] == "http.response.body":
                for line in message.get("body", b"").splitlines():
                    if not line.startswith(b"data: {"):
                        continue
                    event = json.loads(line[6:])
                    now = perf_counter()
                    if event["type"] in _PROGRESS:
                        timings.setdefault("first_progress", now)
                    if event["type"] in {"done", "error"}:
                        timings.setdefault("terminal", now)
            await send(message)

        await app(scope, receive, observe)

    return watched


def _count_calls(app, kind: str, counts: Counter[str]):
    async def counted(scope, receive, send):
        if scope["type"] == "http" and scope["path"] not in {"/ledger", "/diagnostics"}:
            counts[kind] += 1
        await app(scope, receive, send)

    return counted


def _agent_app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.state.rate_limiter = DisabledRateLimiter()
    app.state.max_searches_per_request = 5
    app.state.research_memory = None
    app.state.llm_base_url = routing.LLM_BASE_URL
    app.state.llm_api_key = ""
    app.state.llm_model = routing.FIXTURE_MODEL
    app.state.searxng_url = routing.SEARCH_BASE_URL
    app.state.scraper_url = routing.SCRAPER_BASE_URL
    app.state.semantic_url = "http://disabled-fixture"
    return app


def _stream_result(response: httpx.Response) -> dict[str, Any]:
    events = [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: {")
    ]
    done = [event for event in events if event["type"] == "done"]
    errors = [event for event in events if event["type"] == "error"]
    if len(done) != 1 or errors:
        return {
            "protocol": {"status": response.status_code, "success": False},
            "answer": "",
            "sources": [],
            "citations": [],
            "error": "terminal_error" if errors else "missing_or_multiple_done",
        }
    terminal = done[0]
    sources = terminal.get("source_details")
    if sources is None:
        sources = next(
            event["sources"] for event in events if event["type"] == "sources"
        )
    answer = terminal.get("answer", terminal.get("result", ""))
    citations = terminal.get("citations")
    if citations is None:
        citations = routing._parse_research_citations(answer, sources)
    return {
        "protocol": {"status": response.status_code, "success": True},
        "answer": answer,
        "sources": sources,
        "citations": citations,
        "error": None,
    }


async def _sample(case: dict, portal, *, original_twins: bool) -> dict[str, Any]:
    run_id = uuid4().hex
    runtime = routing.build_runtime(case, run_id)
    if not original_twins and runtime.llm_scenario in {
        "grounded-answer",
        "contradictory-evidence",
    }:
        runtime.llm_scenario = f"portal-{runtime.llm_scenario}"
    counts: Counter[str] = Counter()
    runtime.search_app = _count_calls(runtime.search_app, "search_http", counts)
    runtime.scraper_app = _count_calls(runtime.scraper_app, "scrape_http", counts)
    runtime.llm_app = _count_calls(runtime.llm_app, "model_http", counts)
    agent_timings: dict[str, float] = {}
    portal_timings: dict[str, float] = {}
    apps = {
        "agent-fixture": _watch_stream(_agent_app(), agent_timings),
        "llm-fixture": runtime.llm_app,
    }

    def isolated_client(*args, **kwargs):
        # Client factories used by the twins already pass explicit ASGI transports.
        # All other destinations, redirects and environment proxies fail closed.
        if not kwargs.get("transport"):

            async def dispatch(scope, receive, send):
                host = scope["server"][0]
                if host not in apps:
                    raise AssertionError("Unexpected fixture HTTP destination")
                await apps[host](scope, receive, send)

            kwargs["transport"] = httpx.ASGITransport(app=dispatch)
        kwargs["trust_env"] = False
        return _HTTP_CLIENT(*args, **kwargs)

    ask = case["target"] == "answer"
    route = "/ask" if ask else "/ask/deep"
    recovery = AsyncMock(side_effect=lambda result, **kwargs: result)
    async with AsyncExitStack() as cleanup:
        client = await cleanup.enter_async_context(
            _HTTP_CLIENT(
                transport=httpx.ASGITransport(
                    app=_watch_stream(portal.app, portal_timings)
                ),
                base_url="http://portal-fixture",
            )
        )

        def fixture_client(factory):
            def create(*args, **kwargs):
                backend = factory()
                cleanup.push_async_callback(backend.close)
                return backend

            return create

        with (
            patch.dict(
                "os.environ", {"TWIN_RUN_ID": run_id, "PORTAL_AGENT_API_KEY_FILE": ""}
            ),
            patch.object(httpx, "AsyncClient", isolated_client),
            patch.object(portal, "BASE", "http://agent-fixture"),
            patch.object(portal, "ANSWER_URL", "http://agent-fixture/v2/answer"),
            patch(
                "agent.research.loop.SearXNGClient",
                side_effect=fixture_client(runtime.search_client),
            ),
            patch(
                "agent.research.loop.ScraperClient",
                side_effect=fixture_client(runtime.scraper_client),
            ),
            patch(
                "agent.research.loop.LLMClient",
                side_effect=fixture_client(runtime.llm_client),
            ),
            patch(
                "agent.llm.LLMClient", side_effect=fixture_client(runtime.llm_client)
            ),
            patch("agent.research.evidence_recovery.retain_result_evidence", recovery),
        ):
            started = perf_counter()
            response = await asyncio.wait_for(
                client.post(route, data={"query": case["query"]}),
                timeout=case["timeout_seconds"],
            )
            received = perf_counter()
            usage = await routing.scenario_usage(runtime)

    observed = _stream_result(response)
    passes = {
        name: grading.GRADERS[name](observed, case)["pass"]
        for name in grading.applicable_graders(case)
    }
    expected_llm = (
        []
        if case["id"] == "negative-006-answer-empty-search"
        else [runtime.llm_scenario]
    )
    scenarios_match = (
        usage["search_observed_scenarios"] == [case["search_fixture"]["scenario"]]
        and usage["llm_observed_scenarios"] == expected_llm
    )
    return {
        "case_id": case["id"],
        "mode": "ask" if ask else "deep",
        "http_status": response.status_code,
        "completed": observed["protocol"]["success"],
        "error": observed["error"],
        "scenario_match": scenarios_match,
        "graders": passes,
        "calls": dict(counts),
        "evidence_recovery_attempts": recovery.await_count,
        "agent_first_progress_ms": _elapsed(
            started, agent_timings.get("first_progress")
        ),
        "portal_terminal_ms": _elapsed(started, portal_timings.get("terminal")),
        "portal_received_ms": _elapsed(started, received),
    }


def _elapsed(started: float, observed: float | None) -> float | None:
    return None if observed is None else round((observed - started) * 1000, 3)


def _percentiles(values: list[float]) -> dict[str, float | int | None]:
    ordered = sorted(values)
    return {
        "n": len(values),
        **{
            name: ordered[math.ceil(q * len(values)) - 1] if values else None
            for name, q in (("p50", 0.5), ("p95", 0.95))
        },
    }


async def _run(*, original_twins: bool) -> dict:
    import portal.app as portal

    manifest, corpus = harness.validate_corpus()
    cases = {case["id"]: case for case in corpus}
    groups: dict[str, list] = {case_id: [] for case_id in CASES}
    for _ in range(REPEATS):
        for case_id in CASES:
            try:
                sample = await _sample(
                    cases[case_id], portal, original_twins=original_twins
                )
            except Exception as exc:
                sample = {"error_type": type(exc).__name__}
            groups[case_id].append(sample)

    by_case = {}
    timing_keys = (
        "agent_first_progress_ms",
        "portal_terminal_ms",
        "portal_received_ms",
    )
    for case_id, samples in groups.items():
        by_case[case_id] = {
            **{
                name: _percentiles(
                    [s[name] for s in samples if s.get(name) is not None]
                )
                for name in timing_keys
            },
            "case_content_hash": cases[case_id]["content_hash"],
            "outcomes": [
                {"count": count, **json.loads(outcome)}
                for outcome, count in Counter(
                    json.dumps(
                        {
                            key: value
                            for key, value in sample.items()
                            if key not in timing_keys
                        },
                        sort_keys=True,
                    )
                    for sample in samples
                ).items()
            ],
        }
    return {
        "suite_version": manifest["suite_version"],
        "runtime_revision": get_commit_sha(),
        "python_version": platform.python_version(),
        "platform": f"{platform.system()}-{platform.machine()}",
        "profile": "portal-incumbent-asgi-fixture-v1",
        "original_twins": original_twins,
        "repeats_per_case": REPEATS,
        "cases": by_case,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--original-twins", action="store_true")
    args = parser.parse_args()
    # The retained report is allowlisted; fixture transport logs may contain inputs.
    logging.disable(logging.CRITICAL)
    report = asyncio.run(_run(original_twins=args.original_twins))
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    outcomes = (
        outcome for item in report["cases"].values() for outcome in item["outcomes"]
    )
    return int(
        not all(
            sample.get("completed")
            and sample.get("scenario_match")
            and all(sample["graders"].values())
            for sample in outcomes
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
