"""Test shared admission through the real meter with synthetic upstream responses."""

import asyncio
import json
import multiprocessing
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from scripts.m13_brave_budget import BraveBudget, REQUEST_LIMIT
from scripts.m13_brave_meter import PATH, create_app


def forbid_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("Unexpected network access")


def reserve_batch(path):
    budget = BraveBudget(path)
    return sum(budget.reserve(uuid4().hex) for _ in range(100))


async def exercise_routes(path, root):
    budget = BraveBudget.initialize(path)
    for _ in range(REQUEST_LIMIT - 2):
        assert budget.reserve(uuid4().hex)
    try:
        BraveBudget.initialize(path)
    except FileExistsError:
        pass
    else:
        raise RuntimeError("Initialization replaced the existing balance")
    dispatched = []

    def respond(request):
        outcome = request.url.params["q"]
        dispatched.append(outcome)
        if outcome == "ambiguous":
            raise httpx.ReadTimeout("Synthetic lost reply", request=request)
        return httpx.Response(429 if outcome == "nonbillable" else 200, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="https://brave.invalid"
    ) as upstream:
        async def send(arm, *queries):
            ledger = root / arm
            ledger.mkdir(mode=0o700)
            app = create_app(
                upstream, ledger, "disposable-fixture-key", 10,
                milestone_budget=BraveBudget(path),
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://meter.invalid",
                headers={"X-Subscription-Token": "disposable-fixture-key"},
            ) as caller:
                return [(await caller.get(PATH, params={"q": query})).status_code
                        for query in queries]

        assert await send("control", "nonbillable", "ambiguous") == [429, 502]
        assert await send("treatment", "success", "disallowed") == [200, 429]
        assert await send("restarted", "retry") == [429]
    assert dispatched == ["nonbillable", "ambiguous", "success"]


def main():
    sys.addaudithook(forbid_network)
    with TemporaryDirectory(prefix="m13-budget-fixture-") as name:
        root = Path(name)
        path = root / "route.sqlite3"
        asyncio.run(exercise_routes(path, root))
        concurrent = root / "concurrent.sqlite3"
        BraveBudget.initialize(concurrent)
        with multiprocessing.get_context("spawn").Pool(4) as pool:
            admitted = sum(pool.map(reserve_batch, [concurrent] * 4))
        assert admitted == REQUEST_LIMIT
        assert not BraveBudget(concurrent).reserve(uuid4().hex)
    print(json.dumps({
        "confirmed_billable_limit": REQUEST_LIMIT,
        "parallel_attempts": 400,
        "parallel_attempts_admitted": admitted,
        "shared_across_arms_and_restart": True,
        "ambiguous_response_kept_reserved": True,
        "nonbillable_response_released": True,
        "live_provider_calls": 0,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
