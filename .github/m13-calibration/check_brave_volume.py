"""Check that a new meter container honors the same exhausted budget volume."""

import argparse
import asyncio
import json
from pathlib import Path

import httpx

from check_brave_budget import exercise_routes
from scripts.m13_brave_budget import BraveBudget, REQUEST_LIMIT
from scripts.m13_brave_meter import PATH, create_app


async def verify_exhausted(volume):
    def unexpected_provider(_request):
        raise AssertionError("Exhausted budget forwarded a request")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(unexpected_provider), base_url="https://brave.invalid"
    ) as upstream:
        ledger = volume / "separate-container"
        ledger.mkdir(mode=0o700)
        app = create_app(upstream, ledger, "fixture", 1, milestone_budget=BraveBudget(volume / "brave.sqlite3"))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://meter.invalid"
        ) as caller:
            response = await caller.get(
                PATH, headers={"X-Subscription-Token": "fixture"}, params={"q": "blocked"}
            )
        assert response.status_code == 429
        assert response.json() == {"error": "Milestone Brave ceiling reached"}
        assert not list(ledger.iterdir())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("reserve", "verify"))
    args = parser.parse_args()
    volume = Path("/milestone-budget")
    if args.phase == "reserve":
        volume.chmod(0o700)
        asyncio.run(exercise_routes(volume / "brave.sqlite3", volume))
    else:
        asyncio.run(verify_exhausted(volume))
        print(json.dumps({
            "container_restart_with_shared_volume": True,
            "billable_request_limit": REQUEST_LIMIT,
            "paid_provider_calls": 0,
            "schema_version": "m13-brave-cap-rehearsal/1",
        }, sort_keys=True))


if __name__ == "__main__":
    main()
