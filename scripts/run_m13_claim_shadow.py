#!/usr/bin/env python3
"""Run one approved claim-challenge trial from retained first-pass evidence."""

import argparse
import asyncio
import logging
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from pydantic import TypeAdapter

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "agent-svc"), str(ROOT)]

from agent.experimental.source_scope import canonical_source_url
from agent.llm import LLMClient
from agent.research.claim_shadow import ShadowAdapters, ShadowJob, run_shadow_challenge
from agent.research.claim_shadow_store import (
    read_shadow_receipt,
    reserve_shadow_dispatch,
    write_shadow_receipt,
)
from agent.research.claim_verifier import VerifierRoute
from agent.scraper_client import ScraperClient
from agent.searxng_client import SearXNGClient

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


def _read_case(path: Path) -> ShadowJob:
    with path.open("rb") as handle:
        raw = handle.read(_MAX_CASE_BYTES + 1)
    if len(raw) > _MAX_CASE_BYTES:
        raise ValueError("trial input exceeds its size allowance")
    return TypeAdapter(ShadowJob).validate_json(raw)


async def _run(args: argparse.Namespace) -> str:
    job = _read_case(args.case)
    route = VerifierRoute(
        name=_required("VERIFIER_ROUTE"),
        expected_model=_required("VERIFIER_RESOLVED_MODEL"),
    )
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

        # Never dispatch twice for an identity, including after an interrupted
        # or ambiguous run. A new arm or trial must have its own allocation.
        reserve_shadow_dispatch(args.receipt_dir, job)
        result = await run_shadow_challenge(
            job,
            ShadowAdapters(planner, verifier, route, search, fetch),
            shared_plan=shared_plan,
        )
        write_shadow_receipt(args.receipt_dir, job, result)
    return result.outcome


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case", required=True, type=Path, help="Approved JSON trial input"
    )
    parser.add_argument(
        "--receipt-dir", required=True, type=Path, help="Owner-private trial directory"
    )
    parser.add_argument(
        "--reuse-plan-from",
        choices=("fixed_packet", "ordinary_followup", "targeted_followup"),
    )
    args = parser.parse_args()

    # These clients log ordinary URL and failure diagnostics. In this dedicated
    # process suppress raw transport diagnostics and emit only bounded status.
    for name in ("httpx", "httpcore", "agent.scraper_client", "agent.searxng_client"):
        logging.getLogger(name).disabled = True
    try:
        outcome = asyncio.run(_run(args))
    except (ValueError, OSError) as error:
        sys.stderr.write(
            f"Shadow trial could not be recorded ({type(error).__name__}).\n"
        )
        return 2
    sys.stdout.write(f"Shadow trial recorded ({outcome}).\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
