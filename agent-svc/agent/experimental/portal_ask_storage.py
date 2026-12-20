"""One short-lived warm PostgreSQL connection for opt-in portal Ask."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from .artifact_authority import ArtifactAuthority
from .source_store import Connection


class AskAuthority(ArtifactAuthority):
    """Keep one idle connection charged to the shared storage budget.

    No wait queue. Concurrent and nested transactions use normal admission.
    Each checkout has its own transaction. Never retry a failed statement.
    """

    _idle_seconds = 5.0

    def __init__(self, authority: ArtifactAuthority):
        super().__init__(authority._conninfo, admission=authority._admission)
        self._idle: tuple[Connection, AsyncExitStack, asyncio.TimerHandle] | None = None
        self._closed = False
        self._closing: set[asyncio.Task[None]] = set()

    def _expire(self) -> None:
        if self._idle is None:
            return
        _, stack, timer = self._idle
        self._idle = None
        timer.cancel()
        task = asyncio.create_task(stack.aclose())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def close(self) -> None:
        self._closed = True
        self._expire()
        await asyncio.gather(*self._closing)

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[Connection]:
        idle = self._idle
        self._idle = None
        if idle is not None:
            conn, stack, timer = idle
            timer.cancel()
        else:
            stack = AsyncExitStack()
        async with stack:
            if idle is None:
                conn = await stack.enter_async_context(super()._connection())
                await conn.set_autocommit(True)
                conn.prepare_threshold = None
            async with conn.transaction():
                yield conn
            if not self._closed and self._idle is None:
                # No state (settings, prepared statements, or advisory locks)
                # may escape a completed owner-scoped transaction.
                await conn.execute("DISCARD ALL")
                if not self._closed and self._idle is None:
                    timer = asyncio.get_running_loop().call_later(
                        self._idle_seconds, self._expire
                    )
                    self._idle = (conn, stack.pop_all(), timer)
