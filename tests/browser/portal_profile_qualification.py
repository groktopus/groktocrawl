"""Pair portal v2 and retained HTTP paths over isolated, recorded fixtures."""

from __future__ import annotations

import asyncio
import json
import math
import os
import platform
import sys
from collections import Counter
from datetime import datetime
from importlib import import_module
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from agent.rate_limiter import DisabledRateLimiter
from agent.routes.agent import router as v2_router
from portal import retained_proxy

from common.portal_owner import PROXY_TOKEN_HEADER, SUBJECT_HEADER
from evals.answer_evals import grading, harness, portal_baseline
from evals.answer_evals.provenance import get_commit_sha
from tests.browser import native_portal_journey as journey
from tests.browser.portal_qualification_fixture import (
    MODEL,
    PairedProviderTwin,
    require_loopback_store,
)
from tests.integration import test_live_research_http_adapters as live_http

durable_apps = live_http.durable_apps
_REPEATS = 5
# Mirror the client scheduling in portal/templates/retained_home.js.
_REPLAY_WAIT_MS = 800
_POLL_MS = {"ask": (120, 250, 500, 900, 1500), "deep": (350, 700, 1400, 2500, 5000)}
_TERMINAL = {"failed", "cancelled", "completed"}
_DEADLINE = {"ask": 180, "deep": 300}


@pytest_asyncio.fixture
async def provider_twin():
    require_loopback_store(
        os.environ.get("DURABLE_RESEARCH_REDIS_URL", ""),
        os.environ.get("DURABLE_RESEARCH_POSTGRES_DSN", ""),
    )
    twin = PairedProviderTwin()
    async with live_http.local_http_api(twin.app) as origin:
        twin.base_url = origin
        yield twin


def _milliseconds(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


def _percentiles(values: list[float | None]) -> dict:
    present = sorted(value for value in values if value is not None)

    def quantile(level: float) -> float | None:
        # Missing or censored observations rank after every usable sample.
        position = math.ceil(len(values) * level) - 1
        return present[position] if 0 <= position < len(present) else None

    return {"observed": len(present), "p50": quantile(0.50), "p95": quantile(0.95)}


def _read_events(text: str) -> list[dict]:
    return [
        json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")
    ]


async def _stream_incumbent(
    client: httpx.AsyncClient, case: dict, mode: str, start: float
):
    path = "/ask" if mode == "ask" else "/ask/deep"
    first = None
    events = []
    async with client.stream("POST", path, data={"query": case["query"]}) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line.startswith("data: {"):
                continue
            event = json.loads(line[6:])
            events.append(event)
            if first is None and (
                (
                    event["type"] in {"sources_pending", "sources"}
                    and event.get("sources")
                )
                or event["type"] in {"source_scraped", "token"}
            ):
                first = _milliseconds(start)
    transcript = httpx.Response(
        200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events)
    )
    return portal_baseline._stream_result(transcript), first


async def _portal_json(client: httpx.AsyncClient, path: str) -> dict:
    response = await client.get(path)
    response.raise_for_status()
    return response.json()


async def _completed_portal_result(
    client: httpx.AsyncClient,
    case: dict,
    mode: str,
    start: float,
    twin: PairedProviderTwin,
    reads: Counter[str],
):
    admission = await client.post(
        journey.API + "runs",
        json={"profile": mode, "objective": case["query"]},
        headers={"Idempotency-Key": uuid4().hex},
    )
    admission.raise_for_status()
    admitted = admission.json()
    run = admitted["run_id"]
    root = admitted["research_id"]
    workspace_path = journey.API + f"workspace/{run}"
    status_path = journey.API + f"runs/{run}"
    poll = 0
    cursor = {}
    sequence = 0

    async def workspace():
        reads["workspace"] += 1
        return await _portal_json(client, workspace_path)

    try:
        item = await workspace()
        while item["state"] not in _TERMINAL:
            replay_started = perf_counter()
            ended = False
            for _ in range(2):
                started = perf_counter()
                reads["events"] += 1
                response = await client.get(
                    status_path + "/events",
                    headers=cursor,
                    params={"wait_ms": _REPLAY_WAIT_MS},
                )
                if response.status_code == 400:
                    cursor = {}
                    break
                response.raise_for_status()
                events = [
                    event
                    for event in _read_events(response.text)
                    if event["run_id"] == run and event["sequence"] > sequence
                ]
                if not events:
                    break
                sequence = events[-1]["sequence"]
                cursor = {"Last-Event-ID": f"{run}:{sequence}"}
                ended = events[-1]["state"] in _TERMINAL
                if ended or _milliseconds(started) >= _REPLAY_WAIT_MS / 2:
                    break
            if ended:
                item = await workspace()
                if item["state"] in _TERMINAL:
                    break
            intervals = _POLL_MS[mode]
            remaining = intervals[min(poll, len(intervals) - 1)] - _milliseconds(
                replay_started
            )
            if remaining > 0:
                await asyncio.sleep(remaining / 1000)
            poll += 1
            reads["status"] += 1
            state = (await _portal_json(client, status_path))["state"]
            if state in _TERMINAL:
                item = await workspace()
        if item["state"] != "completed":
            return (
                {
                    "protocol": {"status": 200, "success": False},
                    "error": (item.get("error") or {}).get("code", item["state"]),
                },
                None,
                None,
            )

        presentation = item["presentation"]
        completed = _milliseconds(start)
        elapsed = datetime.fromisoformat(
            presentation["completed_at"]
        ) - datetime.fromisoformat(presentation["admitted_at"])
        # Evidence validation is outside the timed delivery window.
        pre_read = twin.calls.copy()
        expected_content = case["source_content"]
        sources = presentation["sources"]
        assert {row["url"] for row in sources} == expected_content.keys()
        for source in sources:
            capture = await client.get(
                journey.API + f"research/{root}/evidence/{source['snapshot_id']}"
            )
            assert capture.status_code == 200
            assert capture.json()["body"] == expected_content[source["url"]]
        assert twin.calls == pre_read
        return (
            {
                "protocol": {"status": 200, "success": True},
                "answer": presentation["answer_markdown"],
                "sources": sources,
                "citations": presentation["citations"],
                "admission_to_publication_ms": elapsed.total_seconds() * 1000,
            },
            None,
            completed,
        )
    finally:
        drop = await client.delete(journey.API + f"research/{root}")
        assert drop.status_code == 202


async def _measure(client, case: dict, mode: str, arm: str, twin: PairedProviderTwin):
    result: dict = {}
    first = None
    complete = None
    failure = None
    reads: Counter[str] = Counter()
    twin.select(case)
    start = perf_counter()
    try:
        async with asyncio.timeout(_DEADLINE[mode]):
            if arm == "legacy":
                result, first = await _stream_incumbent(client, case, mode, start)
                complete = _milliseconds(start)
            else:
                result, first, complete = await _completed_portal_result(
                    client, case, mode, start, twin, reads
                )
            if result["protocol"]["success"] and all(
                grading.GRADERS[grader](result, case)["pass"]
                for grader in grading.applicable_graders(case)
            ):
                assert complete is not None
            else:
                complete = None
                failure = result.get("error") or "fixture_grade_failed"
    except Exception as exc:
        complete = None
        failure = type(exc).__name__
    return {
        "first_content_ms": first if first is not None else complete,
        "precompletion_progress_ms": first,
        "usable_answer_ms": complete,
        "admission_to_publication_ms": result.get("admission_to_publication_ms"),
        "attempt_elapsed_ms": _milliseconds(start),
        "outcome": failure
        or (
            "justified_abstention"
            if case["expected"]["abstain_qualifier"]
            else "answered"
        ),
        "provider_calls": dict(twin.calls),
        "portal_delivery_reads": dict(reads),
    }


def _report(groups: dict[str, list[dict]]) -> dict:
    cases = {}
    for case_id, pairs in groups.items():
        cases[case_id] = {}
        for arm in ("legacy", "retained"):
            samples = [pair[arm] for pair in pairs]
            cases[case_id][arm] = {
                "attempts": len(samples),
                "outcomes": dict(Counter(sample["outcome"] for sample in samples)),
                **{
                    name: _percentiles([sample[name] for sample in samples])
                    for name in (
                        "first_content_ms",
                        "precompletion_progress_ms",
                        "usable_answer_ms",
                        "admission_to_publication_ms",
                        "attempt_elapsed_ms",
                    )
                },
                **{
                    name: dict(
                        sum((Counter(sample[name]) for sample in samples), Counter())
                    )
                    for name in ("provider_calls", "portal_delivery_reads")
                },
            }
        cases[case_id]["retention_added_model_calls"] = sum(
            pair["retained"]["provider_calls"].get("model", 0)
            > pair["legacy"]["provider_calls"].get("model", 0)
            for pair in pairs
        )
    return {
        "fixture_profile": "portal-http-native-stores-paired-v1",
        "runtime_revision": get_commit_sha(),
        "pairs_per_case": _REPEATS,
        "poll_schedule_ms": _POLL_MS,
        "replay_wait_ms": _REPLAY_WAIT_MS,
        "platform": platform.system(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "model_fixture": MODEL,
        "cases": cases,
        "live_rollout": {
            "ask": "hold",
            "deep": "hold",
            "reason": "fixture_evidence_only",
        },
    }


@pytest.mark.asyncio
async def test_paired_portal_profile_qualification(
    durable_apps, provider_twin, monkeypatch, tmp_path
):
    _, corpus = harness.validate_corpus()
    cases = {case["id"]: case for case in corpus}
    apps, _, _, _, _, _, _ = durable_apps
    native = apps[0]
    native.include_router(v2_router)
    native.state.rate_limiter = DisabledRateLimiter()
    native.state.max_searches_per_request = 5
    native.state.semantic_url = "http://semantic-disabled.invalid"
    native.state.research_memory = None
    journey.configure_sign_in(monkeypatch, tmp_path, native.state.valkey_url, "proxy")
    portal_module = import_module("portal.app")
    groups = {}
    async with (
        journey.configured_agent(native, tmp_path / "private"),
        live_http.local_http_api(native) as destination,
        live_http.local_http_api(portal_module.app) as origin,
    ):
        monkeypatch.setenv("PORTAL_PUBLIC_ORIGIN", origin)
        monkeypatch.setattr(portal_module, "BASE", destination)
        monkeypatch.setattr(portal_module, "ANSWER_URL", destination + "/v2/answer")
        original_forward = retained_proxy._forward

        async def local_forward(method, url, *args):
            return await original_forward(
                method, destination + urlsplit(url).path, *args
            )

        monkeypatch.setattr(retained_proxy, "_forward", local_forward)
        async with httpx.AsyncClient(
            base_url=origin,
            trust_env=False,
            headers={
                "Origin": origin,
                PROXY_TOKEN_HEADER: journey.PROOF,
                SUBJECT_HEADER: "qualifier-" + uuid4().hex,
            },
        ) as client:
            for case_id in portal_baseline.CASES:
                case = cases[case_id]
                mode = "ask" if case["target"] == "answer" else "deep"
                pairs = []
                for repeat in range(_REPEATS):
                    order = (
                        ("legacy", "retained")
                        if repeat % 2 == 0
                        else ("retained", "legacy")
                    )
                    pairs.append(
                        {
                            arm: await _measure(client, case, mode, arm, provider_twin)
                            for arm in order
                        }
                    )
                groups[case_id] = pairs

    report = _report(groups)
    report["fixture_case_digests"] = {
        case_id: harness.canonical_case_hash(cases[case_id]) for case_id in groups
    }
    output = os.environ.get("PORTAL_QUALIFICATION_REPORT")
    if output:
        path = Path(output)
        path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    else:
        sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    for case_id, pairs in groups.items():
        expected = (
            "justified_abstention"
            if cases[case_id]["expected"]["abstain_qualifier"]
            else "answered"
        )
        assert all(
            pair[arm]["outcome"] == expected
            for pair in pairs
            for arm in ("legacy", "retained")
        ), report["cases"][case_id]
        if cases[case_id]["target"] == "answer":
            assert not report["cases"][case_id]["retention_added_model_calls"]
        else:
            assert all(
                0
                <= pair["retained"]["admission_to_publication_ms"]
                <= _DEADLINE["deep"] * 1000
                for pair in pairs
            )


def test_missing_usable_results_are_ranked_after_observations():
    assert _percentiles([40, 20, 30, 10, None]) == {
        "observed": 4,
        "p50": 30,
        "p95": None,
    }


def test_store_guard_requires_disposable_loopback_urls():
    valkey = "redis://127.0.0.1:6379/0"
    postgres = "postgresql://fixture@127.0.0.1:5432/portal_fixture"
    require_loopback_store(valkey, postgres)
    with pytest.raises(ValueError, match="qualification requires loopback stores"):
        require_loopback_store(valkey.replace("127.0.0.1", "outside.invalid"), postgres)
    with pytest.raises(ValueError, match="qualification requires loopback stores"):
        require_loopback_store(valkey, postgres.replace("portal_fixture", "other"))
