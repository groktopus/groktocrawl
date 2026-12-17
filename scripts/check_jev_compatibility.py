"""Weekly synthetic-only compatibility gate for the current Jev stable alias."""

import asyncio
import os
import re
from pathlib import Path

import httpx
from agent.research.jev_filter import PINNED_JEV_MODEL, JevContributionFilter
from agent.research.sources import SourceArtifact

VERSION = re.compile(r"jev-(\d+)\.(\d+)\.(\d+)")
ALIAS = "jev-latest"
QUERY = "Did shade reduce summer electricity demand in the fictional Larch pilot?"
# Synthetic evidence only. Never send production queries or evidence to this job.
CASES = (
    ("finding", "Larch pilot: the shaded buildings used 12% less summer power.", True),
    (
        "contradiction",
        "A meter recalibration erased the Larch pilot's apparent savings.",
        True,
    ),
    (
        "limitation",
        "Only two Larch buildings were metered, both on the same block.",
        True,
    ),
    (
        "unrelated",
        "This recipe combines dried lentils, cumin, and chopped tomatoes.",
        False,
    ),
    ("error-page", "Service unavailable. Please try again later.", False),
)


def version_key(model: object) -> tuple[int, ...]:
    match = VERSION.fullmatch(model) if isinstance(model, str) else None
    if match is None:
        raise ValueError("Expected an exact Jev version in the provider response")
    return tuple(map(int, match.groups()))


async def probe(
    api_key: str, requested: str, case: tuple[str, str, bool], transport=None
) -> tuple[str, bool]:
    versions: list[str] = []

    async def record_version(response: httpx.Response) -> None:
        response.raise_for_status()
        await response.aread()
        model = response.json()["model"]
        version_key(model)
        if requested != ALIAS and model != requested:
            raise ValueError("Provider did not serve the requested exact Jev version")
        versions.append(model)

    async with httpx.AsyncClient(
        transport=transport, event_hooks={"response": [record_version]}
    ) as client:
        selector = JevContributionFilter(
            api_key, model=requested, timeout_seconds=12, client=client
        )
        source = SourceArtifact(url=f"https://example.org/{case[0]}", markdown=case[1])
        await selector.assess_all(QUERY, [source])
        # Production intentionally fails open; CI must never mistake that for a pass.
        if source.material_contribution_score is None or len(set(versions)) != 1:
            raise RuntimeError(f"Jev compatibility probe failed: {requested}/{case[0]}")
        return versions[0], selector.retain(source)


async def check(api_key: str, transport=None) -> str | None:
    candidate, _ = await probe(api_key, ALIAS, CASES[0], transport)
    print(f"Stable alias resolved to {candidate}; incumbent is {PINNED_JEV_MODEL}.")
    if version_key(candidate) <= version_key(PINNED_JEV_MODEL):
        return None
    for case in CASES:
        name, _, must_keep = case
        _, old_keep = await probe(api_key, PINNED_JEV_MODEL, case, transport)
        _, new_keep = await probe(api_key, candidate, case, transport)
        print(f"{name}: incumbent retains={old_keep}; candidate retains={new_keep}")
        if (must_keep and not new_keep) or (
            not must_keep and not old_keep and new_keep
        ):
            raise RuntimeError(f"Jev source-retention regression: {name}")
    return candidate


if __name__ == "__main__":
    key = os.environ.get("JEV_CI_API_KEY")
    if not key:
        raise SystemExit("Missing JEV_CI_API_KEY; no compatibility decision made.")
    candidate = asyncio.run(check(key))
    if candidate and (output := os.environ.get("GITHUB_OUTPUT")):
        with Path(output).open("a", encoding="utf-8") as handle:
            handle.write(f"candidate={candidate}\n")
