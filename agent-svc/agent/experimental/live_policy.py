"""Admission-versioned live execution bounds; older work keeps its deadline."""

from typing import Final

CURRENT_LIVE_POLICY = "durable-live/5"
SCOPED_LIVE_POLICY = "durable-live/6"
LEGACY_QUICK_ASK_POLICY: Final = "durable-ask/1"
QUICK_ASK_POLICY: Final = "durable-ask/2"


def execution_timeout_seconds(policy_version: str | None) -> int:
    """Select the immutable wall-clock allowance for an admitted policy."""
    return 300 if policy_version in {"durable-live/5", SCOPED_LIVE_POLICY} else 180
