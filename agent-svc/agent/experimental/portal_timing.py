"""Correlated timings for the retained portal's research critical path."""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter

logger = logging.getLogger(__name__)


def record_portal_timing(run_id: str, stage: str, elapsed_ms: float) -> None:
    if os.environ.get("GROKTOCRAWL_PORTAL_TIMING_FIXTURE") != "1":
        return
    logger.info(
        "portal_research_timing",
        extra={
            "portal_run_id": run_id,
            "portal_stage": stage,
            "portal_elapsed_ms": elapsed_ms,
        },
    )


@contextmanager
def portal_stage(run_id: str, stage: str) -> Iterator[None]:
    started = perf_counter()
    try:
        yield
    finally:
        record_portal_timing(run_id, stage, (perf_counter() - started) * 1000)
