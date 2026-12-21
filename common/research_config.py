"""Research deployment defaults and compatibility aliases for operator stops."""

import os
from typing import Literal

from .features import is_enabled

_CORE_ALIASES = (
    "experimental_research",
    "experimental_research_runs",
    "experimental_research_durable",
    "experimental_research_postgres_artifacts",
)
_PORTAL_DEFAULTS = frozenset(
    {
        "portal_retained_research_owners",
        "portal_retained_research_presentation",
        "portal_retained_research_ask",
        "portal_retained_research_deep",
        "portal_retained_research_ask_stream",
        "portal_ask_background_save",
        "portal_retained_research_whole_run_exports",
    }
)


def bundled_research() -> bool:
    return os.getenv("GROKTOCRAWL_BUNDLED_RESEARCH") == "1"


def research_enabled(name: str) -> bool:
    if bundled_research():
        if name == "experimental_research_fixture_runs":
            return False
        if name in _CORE_ALIASES:
            # A legacy execution disable must preserve retained reads and recovery.
            return True
        if name in _PORTAL_DEFAULTS and f"FEATURE_{name.upper()}" not in os.environ:
            return True
    return is_enabled(name)


def legacy_admission_restrictions() -> tuple[str, ...]:
    if not bundled_research():
        return ()
    restrictions = tuple(
        f"FEATURE_{name.upper()}"
        for name in _CORE_ALIASES
        if f"FEATURE_{name.upper()}" in os.environ and not is_enabled(name)
    )
    fixture = "FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS"
    if os.getenv(fixture, "false").strip().lower() not in {"false", "0"}:
        # A deployment that selected fixtures must not start dispatching live calls.
        restrictions += (fixture,)
    return restrictions


def _stopped(operation: str) -> bool:
    return os.getenv(
        f"GROKTOCRAWL_STOP_RESEARCH{operation}", "false"
    ).strip().lower() not in {"false", "0"}


def research_admission_stopped(profile: Literal["ask", "deep"] | None = None) -> bool:
    return bool(
        _stopped("")
        or legacy_admission_restrictions()
        or (profile is not None and _stopped(f"_{profile.upper()}"))
    )


def legacy_portal_admission_stopped() -> bool:
    return (
        bundled_research()
        and "FEATURE_PORTAL_RETAINED_RESEARCH" in os.environ
        and not is_enabled("portal_retained_research")
    )


def research_exports_stopped() -> bool:
    return _stopped("_EXPORTS")
