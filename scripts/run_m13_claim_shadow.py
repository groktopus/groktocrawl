#!/usr/bin/env python3
"""Run one approved claim-challenge trial from retained first-pass evidence."""

import argparse
import asyncio
import logging
import os
import subprocess
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path

from pydantic import TypeAdapter

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "agent-svc"), str(ROOT)]

from agent.experimental.source_scope import canonical_source_url
from agent.llm import LLMClient
from agent.research.claim_baseline import (
    BaselineAllocation,
    BaselineProviders,
    prepare_shadow_baseline,
)
from agent.research.claim_shadow import ShadowAdapters, ShadowJob, run_shadow_challenge
from agent.research.claim_shadow_store import (
    read_baseline_preparation,
    read_shadow_receipt,
    reserve_baseline_dispatch,
    reserve_shadow_dispatch,
    write_baseline_preparation,
    write_shadow_receipt,
)
from agent.research.claim_verifier import VerifierRoute
from agent.scraper_client import ScraperClient
from agent.searxng_client import SearXNGClient

from scripts.m13_fixed_control import run_fixed_control
from scripts.prepare_m13_work_order import read_launch_step

_MAX_CASE_BYTES = 20 * 1024 * 1024


def _required(name: str) -> str:
    value = os.environ.get(f"GROKTOCRAWL_SHADOW_{name}", "").strip()
    if not value:
        raise ValueError(f"missing required environment field {name}")
    return value


def _endpoint(name: str) -> str:
    return canonical_source_url(_required(name))


def _model(role: str) -> LLMClient:
    return LLMClient(
        base_url=_endpoint(f"{role}_URL"),
        model=_required(f"{role}_MODEL"),
        api_key=os.environ.get(f"GROKTOCRAWL_SHADOW_{role}_KEY", ""),
    )


def _read_case(path: Path) -> bytes:
    with path.open("rb") as handle:
        raw = handle.read(_MAX_CASE_BYTES + 1)
    if len(raw) > _MAX_CASE_BYTES:
        raise ValueError("trial input exceeds its size allowance")
    return raw


@asynccontextmanager
async def open_shadow_adapters():
    route = VerifierRoute(
        name=_required("VERIFIER_ROUTE"),
        expected_model=_required("VERIFIER_RESOLVED_MODEL"),
    )
    async with AsyncExitStack() as clients:
        planner = _model("PLANNER")
        clients.push_async_callback(planner.close)
        verifier = _model("VERIFIER")
        clients.push_async_callback(verifier.close)
        search_client = SearXNGClient(_endpoint("SEARCH_URL"))
        clients.push_async_callback(search_client.close)
        scraper_client = ScraperClient(_endpoint("SCRAPER_URL"))
        clients.push_async_callback(scraper_client.close)

        async def search(query: str, limit: int):
            return await search_client.search(
                query, limit=limit, raise_on_rate_limit=True
            )

        async def fetch(url: str):
            return await scraper_client.scrape(url, lightweight_only=True)

        yield ShadowAdapters(planner, verifier, route, search, fetch)


async def _run(args: argparse.Namespace) -> str:
    if args.launch_dir is None:
        raw = _read_case(args.case)
    else:
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        clean = subprocess.run(
            ["git", "diff-index", "--quiet", "HEAD", "--"], cwd=ROOT, check=False
        )
        if clean.returncode:
            raise ValueError("approved launch requires an unchanged candidate checkout")
        raw, step = read_launch_step(
            args.launch_dir,
            manifest_sha256=args.launch_sha256,
            candidate_revision=revision,
            trial_id=args.trial,
            step_number=args.step,
        )
        args.receipt_dir = args.launch_dir / "receipts"
        args.prepare_baseline = step.mode == "prepare_baseline"
        args.prepared_arm = None if args.prepare_baseline else step.mode
        args.reuse_plan_from = step.reuse_plan_from

    if args.fixed_control:
        allocation = BaselineAllocation.model_validate_json(raw)
        fixed = read_shadow_receipt(
            args.receipt_dir,
            scope_id=allocation.scope_id,
            research_id=allocation.research_id,
            arm="fixed_packet",
        )
        if (
            fixed.job.objective != allocation.objective
            or fixed.job.policy_version != allocation.policy_version
        ):
            raise ValueError("fixed packet does not match the frozen trial")
        llm = _model("BASELINE")
        try:
            return await run_fixed_control(
                fixed, llm, args.receipt_dir / f"fixed-control-{args.trial}"
            )
        finally:
            await llm.close()

    if args.prepare_baseline:
        allocation = BaselineAllocation.model_validate_json(raw)
        providers = BaselineProviders(
            llm_url=_endpoint("BASELINE_URL"),
            llm_key=os.environ.get("GROKTOCRAWL_SHADOW_BASELINE_KEY", ""),
            llm_model=_required("BASELINE_MODEL"),
            search_url=_endpoint("SEARCH_URL"),
            scraper_url=_endpoint("SCRAPER_URL"),
        )
        reserve_baseline_dispatch(args.receipt_dir, allocation)
        baseline = await prepare_shadow_baseline(allocation, providers)
        write_baseline_preparation(args.receipt_dir, baseline)
        return baseline.outcome
    if args.prepared_arm:
        allocation = BaselineAllocation.model_validate_json(raw)
        prepared = read_baseline_preparation(args.receipt_dir, allocation)
        if prepared.ordinary_job is None:
            raise ValueError("baseline preparation has no eligible first-pass captures")
        job = replace(prepared.ordinary_job, arm=args.prepared_arm)
    else:
        job = TypeAdapter(ShadowJob).validate_json(raw)
    shared_plan = None
    if args.reuse_plan_from:
        shared = read_shadow_receipt(
            args.receipt_dir,
            scope_id=job.scope_id,
            research_id=job.research_id,
            arm=args.reuse_plan_from,
        )
        if shared.result.plan is None:
            raise ValueError("selected receipt has no plan")
        shared_plan = shared.result.plan

    async with open_shadow_adapters() as adapters:
        # An ambiguous dispatch keeps its reservation across retries.
        reserve_shadow_dispatch(args.receipt_dir, job)
        result = await run_shadow_challenge(job, adapters, shared_plan=shared_plan)
        write_shadow_receipt(args.receipt_dir, job, result)
    return result.outcome


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--case", type=Path, help="Approved JSON trial input")
    inputs.add_argument(
        "--launch-dir", type=Path, help="Private materialized trial directory"
    )
    parser.add_argument("--launch-sha256")
    parser.add_argument("--trial")
    parser.add_argument("--step", type=int)
    parser.add_argument("--fixed-control", action="store_true")
    parser.add_argument(
        "--receipt-dir", type=Path, help="Owner-private trial directory"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-baseline", action="store_true")
    mode.add_argument(
        "--prepared-arm",
        choices=("fixed_packet", "ordinary_followup", "targeted_followup"),
    )
    parser.add_argument(
        "--reuse-plan-from",
        choices=("fixed_packet", "ordinary_followup", "targeted_followup"),
    )
    args = parser.parse_args()
    if args.fixed_control and (args.launch_dir is None or args.step != 2):
        parser.error("--fixed-control uses step 2 of an approved launch")
    if args.prepare_baseline and args.reuse_plan_from:
        parser.error("--reuse-plan-from applies only to a shadow arm")
    launch_parameters = (args.launch_sha256, args.trial, args.step)
    if args.launch_dir is not None:
        if not all(value is not None for value in launch_parameters):
            parser.error("--launch-dir requires --launch-sha256, --trial and --step")
        if args.receipt_dir is not None:
            parser.error("the approved launch owns its receipt directory")
        if args.prepare_baseline or args.prepared_arm or args.reuse_plan_from:
            parser.error("the approved launch selects the arm and shared plan")
    elif any(value is not None for value in launch_parameters):
        parser.error("launch selection requires --launch-dir")
    elif args.receipt_dir is None:
        parser.error("--case requires --receipt-dir")

    # These clients log ordinary URL and failure diagnostics. In this dedicated
    # process suppress raw transport diagnostics and emit only bounded status.
    for name in (
        "httpx",
        "httpcore",
        "agent.llm",
        "agent.research.discovery",
        "agent.scraper_client",
        "agent.searxng_client",
    ):
        logging.getLogger(name).disabled = True
    try:
        outcome = asyncio.run(_run(args))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.stderr.write(
            f"Shadow trial could not be recorded ({type(error).__name__}).\n"
        )
        return 2
    sys.stdout.write(f"Shadow trial recorded ({outcome}).\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
