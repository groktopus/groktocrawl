#!/usr/bin/env python3
"""Serve one sealed combined benchmark trial through the normal job routes."""

import argparse
import asyncio
import os
import re
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "agent-svc"), str(ROOT)]

from agent.cancel import JobCancelledError
from agent.experimental.source_scope import SourceScope
from agent.llm import ProviderCall, collect_provider_calls
from agent.outputs.service import defer_source_capture
from agent.research.claim_baseline import BaselineAllocation, bind_shadow_baseline
from agent.research.claim_report import render_claim_findings
from agent.research.claim_retrieval import FirstPassSnapshot
from agent.research.claim_shadow import ShadowJob, ShadowRun, run_shadow_challenge
from agent.research.claim_shadow_store import (
    write_baseline_preparation,
    write_shadow_receipt,
)

from scripts.prepare_m13_work_order import read_launch_step, source_revision
from scripts.run_m13_claim_shadow import open_shadow_adapters
from scripts.run_m13_deep_pair import deep_request, write_receipt

Research = Callable[..., Awaitable[dict[str, Any]]]


def restrict_http(app: FastAPI, allocation: BaselineAllocation) -> None:
    expected = deep_request(allocation.objective, allocation.total_credits)

    @app.middleware("http")
    async def only_frozen_trial(request: Request, call_next):
        path = request.url.path
        if request.method == "GET" and (
            path == "/health" or re.fullmatch(r"/v2/agent/[0-9a-f-]{36}", path)
        ):
            return await call_next(request)
        if request.method == "POST" and path == "/v2/agent":
            try:
                body = await request.json()
            except ValueError:
                return JSONResponse({"error": "Malformed benchmark request"}, 400)
            if body == expected:
                return await call_next(request)
            return JSONResponse({"error": "Request differs from frozen trial"}, 422)
        return JSONResponse({"error": "Outside the benchmark surface"}, 404)


def combined_research(
    ordinary: Research, allocation: BaselineAllocation, receipt_dir: Path
) -> Research:
    followup = allocation.followup
    first_searches = allocation.total_searches - followup.search_queries
    first_credits = allocation.total_credits - max(
        followup.fetch_attempts, followup.scrape_credits
    )
    if min(first_searches, first_credits) < 1 or followup.model_attempts > 3:
        raise ValueError(
            "combined job requires an ordinary allocation and at most three challenge calls"
        )

    async def wait_for_challenge(task: asyncio.Task[None]) -> None:
        try:
            await task
        except JobCancelledError:
            raise
        except Exception:
            raise RuntimeError("Unassessed combined benchmark job") from None

    async def run(**kwargs) -> dict[str, Any]:
        if (
            kwargs["prompt"] != allocation.objective
            or kwargs["search_type"] != "deep"
            or kwargs["max_credits"] != allocation.total_credits
        ):
            raise ValueError("worker received an unallocated trial")
        receipt_dir.mkdir(mode=0o700, exist_ok=False)
        fd = os.open(receipt_dir.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        started = time.monotonic()
        deadline = started + allocation.deadline_ms / 1000
        first_pass: FirstPassSnapshot | None = None
        first_pass_elapsed_ms = 0
        gap_queries: tuple[str, ...] | None = None

        async def retain_gap_plan(queries: tuple[str, ...]) -> None:
            nonlocal gap_queries
            gap_queries = queries

        checked: ShadowRun | None = None
        challenge_task: asyncio.Task[None] | None = None
        calls: list[ProviderCall] = []
        outcome = "failed"

        async def challenge(snapshot: FirstPassSnapshot) -> None:
            nonlocal checked
            if not snapshot.captures:
                return
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            job = ShadowJob(
                objective=allocation.objective,
                scope_id=allocation.scope_id,
                research_id=allocation.research_id,
                policy_version=allocation.policy_version,
                source_scope=SourceScope(),
                baseline_captures=snapshot.captures,
                budget=followup.model_copy(
                    update={"elapsed_ms": min(followup.elapsed_ms, remaining_ms)}
                ),
                arm="targeted_followup",
            )
            async with open_shadow_adapters() as adapters:
                result = await run_shadow_challenge(
                    job, adapters, parallel_verification=True
                )
            write_shadow_receipt(receipt_dir, job, result)
            checked = result

        async def start_challenge(snapshot: FirstPassSnapshot) -> None:
            nonlocal challenge_task, first_pass, first_pass_elapsed_ms
            if challenge_task is None:
                first_pass = snapshot
                first_pass_elapsed_ms = int((time.monotonic() - started) * 1000)
                challenge_task = asyncio.create_task(challenge(snapshot))

        try:
            async with asyncio.timeout_at(
                asyncio.get_running_loop().time() + allocation.deadline_ms / 1000
            ):
                with defer_source_capture(), collect_provider_calls() as calls:
                    ordinary_limit = kwargs.get("max_searches_per_request", 0)
                    kwargs.update(
                        max_searches_per_request=min(first_searches, ordinary_limit)
                        if ordinary_limit
                        else first_searches,
                        max_credits=first_credits,
                        first_pass_observer=start_challenge,
                    )
                    if allocation.reuse_combined_first_pass:
                        kwargs["gap_plan_observer"] = retain_gap_plan
                    # The observer owns only its frozen first-pass snapshot and
                    # separate allowance. The ordinary path can finish concurrently.
                    try:
                        result = await ordinary(**kwargs)
                        ordinary_elapsed_ms = int((time.monotonic() - started) * 1000)
                        if (
                            allocation.reuse_combined_claim_plan
                            and challenge_task is not None
                        ):
                            await wait_for_challenge(challenge_task)
                        # The ordinary loop records budget exhaustion before it
                        # can call the gap observer. Preserve the fact that no
                        # gap queries ran; this does not assert adequate coverage.
                        coverage = result.get("coverage")
                        gap_check = (
                            coverage.get("gap_check")
                            if isinstance(coverage, dict)
                            else None
                        )
                        if (
                            gap_queries is None
                            and isinstance(gap_check, dict)
                            and gap_check.get("status") == "budget_exhausted"
                        ):
                            gap_queries = ()
                        if (
                            allocation.reuse_combined_first_pass
                            and first_pass is not None
                            and first_pass.captures
                            and gap_queries is not None
                        ):
                            shared = receipt_dir / "component-baseline"
                            shared.mkdir(mode=0o700)
                            write_baseline_preparation(
                                shared,
                                bind_shadow_baseline(
                                    allocation,
                                    first_pass,
                                    gap_queries,
                                    first_pass_elapsed_ms=first_pass_elapsed_ms,
                                    elapsed_ms=ordinary_elapsed_ms,
                                    control=result,
                                    combined_claim_plan=(
                                        checked.plan
                                        if allocation.reuse_combined_claim_plan
                                        and checked is not None
                                        else None
                                    ),
                                ),
                            )
                        if (
                            challenge_task is not None
                            and not allocation.reuse_combined_claim_plan
                        ):
                            await wait_for_challenge(challenge_task)
                    finally:
                        if challenge_task is not None:
                            challenge_task.cancel()
                            await asyncio.gather(challenge_task, return_exceptions=True)
            synthesis = result.get("result")
            if not isinstance(synthesis, str) or not synthesis.strip():
                raise ValueError(
                    "Combined benchmark requires a completed Markdown synthesis"
                )
            # An empty plan is a recorded abstention, not a verified answer.
            # Preserve the ordinary result and say explicitly that no check ran.
            if (
                checked is not None
                and checked.outcome == "unavailable_plan"
                and checked.plan is not None
                and checked.plan.status == "no_consequential_claim"
                and not checked.plan.proposals
                and not checked.assessments
            ):
                outcome = "unverified_no_claim"
                return {
                    **result,
                    "result": (
                        f"{synthesis}\n\n"
                        "Claim checking did not identify a claim to assess. "
                        "No claims in this answer were verified by this check."
                    ),
                }
            if (
                checked is None
                or checked.outcome != "complete"
                or not checked.assessments
                or any(
                    item.attempt.status != "assessed" for item in checked.assessments
                )
            ):
                raise RuntimeError("Unassessed combined benchmark job")
            report = render_claim_findings(
                tuple(item.finding for item in checked.assessments)
            )
            outcome = "complete"
            return {
                **result,
                "result": (
                    f"{synthesis}\n\n"
                    "The checks below assess individual claims against their cited passages. "
                    "Treat any disagreement with the synthesis as unresolved.\n\n"
                    f"{report}"
                ),
            }
        finally:
            write_receipt(
                receipt_dir / "provider-calls.json",
                {
                    "research_id": allocation.research_id,
                    "outcome": outcome,
                    "calls": [asdict(call) for call in calls],
                },
            )

    return run


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch-dir", required=True, type=Path)
    parser.add_argument("--launch-sha256", required=True)
    parser.add_argument("--trial", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument(
        "--bind-host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1"
    )
    parser.add_argument(
        "--image",
        action="store_true",
        help="Use the source revision embedded in the verified disposable image",
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("the disposable API requires a valid port")
    if not os.environ.get("API_KEY"):
        parser.error("set the disposable API credential")
    if os.path.lexists(args.launch_dir / "component-proposals"):
        parser.error("component-only inputs must not be mounted in the combined worker")
    try:
        revision = source_revision(ROOT, image=args.image)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    raw, _ = read_launch_step(
        args.launch_dir,
        manifest_sha256=args.launch_sha256,
        candidate_revision=revision,
        trial_id=args.trial,
        step_number=1,
    )
    allocation = BaselineAllocation.model_validate_json(raw)
    os.environ["GROKTOCRAWL_REVISION"] = revision
    from agent import worker
    from agent.app import app

    if app.state.output_service is not None:
        parser.error(
            "the disposable benchmark cannot have output destinations configured"
        )
    # This standalone process owns the replacement. The normal app factory
    # and production entry point do not install it.
    candidate = combined_research(
        worker.run_research,
        allocation,
        args.launch_dir / "receipts" / f"combined-{args.trial}",
    )
    worker.run_research = candidate
    restrict_http(app, allocation)
    uvicorn.run(app, host=args.bind_host, port=args.port, access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
