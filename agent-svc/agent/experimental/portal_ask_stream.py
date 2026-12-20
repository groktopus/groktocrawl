"""Process-local delivery for the bounded, owner-scoped Ask worker."""

import asyncio
import json
from typing import Any


def encode_ask_event(run_id: str, event: str, **data: Any) -> str:
    payload = json.dumps({"run_id": run_id, **data}, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


class AskStream:
    """Replay the active worker's bounded events without retaining subscribers."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.events: list[str] = []
        self.changed = asyncio.Event()

    def emit(self, event: str, **data: Any) -> None:
        self.events.append(encode_ask_event(self.run_id, event, **data))
        self.notify()

    def notify(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()

    async def wait(self, worker: asyncio.Task[None]) -> bool:
        """Wake on worker output/completion with a transport keepalive deadline."""
        change = asyncio.create_task(self.changed.wait())
        try:
            ready, _ = await asyncio.wait(
                (change, worker), timeout=10, return_when=asyncio.FIRST_COMPLETED
            )
            return bool(ready)
        finally:
            change.cancel()
            await asyncio.gather(change, return_exceptions=True)
