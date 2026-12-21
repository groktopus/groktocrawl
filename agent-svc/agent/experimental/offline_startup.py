"""Gate only private evidence work while its schema is unavailable."""

import asyncio
import logging
import os
import random
from time import monotonic
from typing import Any

import psycopg

from common.research_config import bundled_research

from .export_jobs import sweep_exports
from .migration_runner import migrate
from .offline_schema import OFFLINE_V1
from .offline_storage import OfflineStorage
from .source_store import StorageConflictError
from .storage_admission import StorageBusyError

logger = logging.getLogger(__name__)


def _failure(exc: Exception) -> tuple[str, bool]:
    if isinstance(exc, (PermissionError, psycopg.errors.InsufficientPrivilege)):
        return "Check migration and runtime grants, then restart", False
    if isinstance(
        exc,
        (
            StorageConflictError,
            psycopg.errors.UndefinedTable,
            psycopg.errors.InvalidSchemaName,
        ),
    ):
        return (
            "Verify core 16 and offline v1 with the operator guide, then restart",
            False,
        )
    if isinstance(exc, (TimeoutError, StorageBusyError, psycopg.OperationalError)):
        return "Database busy or unavailable, retry scheduled", True
    return "Check database configuration and schema, then restart", False


async def start_offline(app: Any, target: Any) -> None:
    """Attempt once before recovery. Only a transient failure starts a retry loop."""
    state = app.state
    mode = os.environ.get("GROKTOCRAWL_MIGRATIONS", "verify")
    dsn = getattr(state, "research_postgres_dsn", None) or os.environ.get(
        "DURABLE_RESEARCH_POSTGRES_DSN"
    )
    tracker = state.task_tracker
    shutdown = tracker.shutdown_event
    state.offline_ready = False
    if bundled_research():
        if not getattr(state, "research_core_ready", False):
            state.offline_detail = (
                "Verify the research database before opening private archives."
            )
            return
        try:
            await asyncio.to_thread(target.verify_directory)
        except OSError as exc:
            state.offline_detail = "Check write access and space in the private archive directory, then restart."
            logger.warning(
                "Archive directory unavailable, error=%s", type(exc).__name__
            )
            return
    if mode not in ("auto", "verify") or not dsn:
        state.offline_detail = (
            "Set a research DSN and migration mode auto or verify, then restart"
        )
        logger.error("Offline schema blocked, cleanup paused. %s", state.offline_detail)
        return

    db = OfflineStorage(dsn)

    async def attempt(number: int) -> bool:
        started = monotonic()
        try:
            async with asyncio.timeout(30):
                applied = await migrate(db, OFFLINE_V1, auto=mode == "auto")
        except Exception as exc:
            detail, retry = _failure(exc)
            state.offline_detail = detail
            logger.warning(
                "Offline schema blocked, cleanup paused. %s component=offline target=1 mode=%s attempt=%d elapsed_ms=%d error=%s",
                detail,
                mode,
                number,
                int((monotonic() - started) * 1000),
                type(exc).__name__,
            )
            return retry
        if not shutdown.is_set():
            state.offline_detail = "Offline v1 verified"
            state.offline_ready = True
            logger.info(
                "Schema ready component=offline target=1 mode=%s attempt=%d elapsed_ms=%d applied=%s",
                mode,
                number,
                int((monotonic() - started) * 1000),
                applied,
            )
            tracker.create_background_task(sweep_exports(dsn, target, shutdown))
        return False

    async def retry_loop() -> None:
        delay = 2
        number = 1
        while not shutdown.is_set():
            try:
                await asyncio.wait_for(
                    shutdown.wait(), random.uniform(delay / 2, delay)
                )
                return
            except TimeoutError:
                pass
            number += 1
            if shutdown.is_set() or not await attempt(number):
                return
            delay = min(300, delay * 2)

    if await attempt(1) and not shutdown.is_set():
        tracker.create_background_task(retry_loop())
