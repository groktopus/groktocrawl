"""Verify the enabled presentation extension before serving or publishing it."""

import asyncio
import logging
import os
from contextlib import suppress
from typing import Any

from common.features import is_enabled

from .artifact_authority import ArtifactAuthority
from .migration_runner import migrate
from .portal_presentation import FEATURE, portal_retention_days
from .portal_schema import PORTAL_PRESENTATION_V1

logger = logging.getLogger(__name__)

_REQUIRED_FLAGS = (
    "experimental_research",
    "experimental_research_runs",
    "experimental_research_durable",
    "experimental_research_postgres_artifacts",
)


async def _sweep(authority: ArtifactAuthority, shutdown: asyncio.Event) -> None:
    while not shutdown.is_set():
        try:
            async with asyncio.timeout(30):
                await authority.expire_portal_presentations()
        except Exception as exc:
            logger.warning(
                "Portal result cleanup deferred, error=%s", type(exc).__name__
            )
        with suppress(TimeoutError):
            await asyncio.wait_for(shutdown.wait(), timeout=60)


async def start_portal_presentation(app: Any) -> None:
    if not is_enabled(FEATURE):
        return

    state = app.state
    state.portal_presentation_ready = False
    dsn = getattr(state, "research_postgres_dsn", None) or os.environ.get(
        "DURABLE_RESEARCH_POSTGRES_DSN"
    )
    mode = os.environ.get("GROKTOCRAWL_MIGRATIONS", "verify")
    if (
        not dsn
        or mode not in {"auto", "verify"}
        or not all(is_enabled(flag) for flag in _REQUIRED_FLAGS)
    ):
        state.portal_presentation_detail = (
            "Configure durable research and migration mode auto or verify, then restart"
        )
        return

    try:
        portal_retention_days()
    except ValueError as exc:
        state.portal_presentation_detail = str(exc)
        return
    authority = ArtifactAuthority(dsn)
    try:
        async with asyncio.timeout(30):
            applied = await migrate(
                authority, PORTAL_PRESENTATION_V1, auto=mode == "auto"
            )
    except Exception as exc:
        state.portal_presentation_detail = (
            "Verify PostgreSQL core 16 and portal presentation v1, then restart"
        )
        logger.warning(
            "Portal presentation schema unavailable, mode=%s error=%s",
            mode,
            type(exc).__name__,
        )
        return

    state.portal_presentation_ready = True
    state.portal_presentation_detail = "Portal presentation v1 verified"
    logger.info("Portal presentation schema ready, mode=%s applied=%s", mode, applied)
    tracker = state.task_tracker
    tracker.create_background_task(_sweep(authority, tracker.shutdown_event))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Install or verify portal presentation v1 on PostgreSQL core 16"
    )
    parser.add_argument("--verify", action="store_true", help="Check schema read-only")
    args = parser.parse_args()
    db = ArtifactAuthority(os.environ["DURABLE_RESEARCH_POSTGRES_DSN"])
    installed = asyncio.run(migrate(db, PORTAL_PRESENTATION_V1, auto=not args.verify))
    print(  # noqa: T201
        "Portal presentation v1 installed"
        if installed
        else "Portal presentation v1 verified"
    )
