"""Exercise the alternate search adapter without a network or a provider account."""

import asyncio
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from m13_exa_discovery import ExaBudget, create_app

LAUNCH = "f" * 64
WINDOW = "m13-000000000000-01:control"
OTHER = "m13-000000000000-01:treatment"


def windows():
    return {
        f"m13-{index:012x}-01:{arm}": 3 if arm == "components" else 2
        for index in range(46)
        for arm in (
            ("control", "treatment", "components") if index < 44 else ("components",)
        )
    }


def test_exact_ceiling_and_unknown_reservation():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        path = root / "meter.sqlite3"
        allocation = windows()
        invalid = allocation.copy()
        del invalid[OTHER]
        try:
            ExaBudget.initialize(path, LAUNCH, invalid)
        except ValueError:
            assert not path.exists()
        else:
            raise AssertionError("Asymmetric alternate routing was admitted")
        budget = ExaBudget.initialize(path, LAUNCH, allocation)
        assert not budget.reserve("unknown-window", "bad")
        assert budget.reserve(WINDOW, "interrupted")
        restarted = ExaBudget(path, LAUNCH)
        assert not restarted.reserve(OTHER, "late")
        budget.finish(WINDOW, "interrupted", delivered=True)
        assert budget.reserve(WINDOW, "second")
        budget.finish(WINDOW, "second", delivered=True)
        assert not budget.reserve(WINDOW, "third")
        for window, allowance in allocation.items():
            if window == WINDOW:
                continue
            for index in range(allowance):
                key = f"{window}/{index}"
                assert budget.reserve(window, key)
                budget.finish(window, key, delivered=True)
            assert not budget.reserve(window, f"{window}/overflow")
        with closing(budget.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM dispatches").fetchone() == (314,)


async def exercise_http(root):
    allocation = windows()
    path = root / "meter.sqlite3"
    budget = ExaBudget.initialize(path, LAUNCH, allocation)
    records = []
    upstream_responses = 0

    async def upstream(request):
        nonlocal upstream_responses
        assert request.url.host == "mcp.exa.ai"
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        req = json.loads(request.content)
        if req["method"] == "notifications/initialized":
            return httpx.Response(202)
        if req["method"] == "initialize":
            return httpx.Response(
                200, json={"id": req["id"], "result": {"protocolVersion": "2025-03-26"}}
            )
        assert req["method"] == "tools/call"
        await asyncio.sleep(0)
        query = req["params"]["arguments"]["query"]
        records.append(query)
        upstream_responses += 1
        if upstream_responses == 3:
            return httpx.Response(429)
        return httpx.Response(
            200,
            json={
                "id": req["id"],
                "result": {
                    "structuredContent": {
                        "results": [
                            {
                                "url": "https://public.example/manual",
                                "text": "Public snippet",
                            },
                            {
                                "url": "https://user:bad@public.example/private",
                                "text": "Rejected",
                            },
                        ]
                    }
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as fixture:
        app = create_app(fixture, root, budget, window=WINDOW)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as client:
            params = {
                "q": "synthetic public lookup",
                "pageno": "1",
                "language": "en",
                "format": "json",
            }
            for extra in (
                {"pageno": "2"},
                {"date_from": "2026-01-01"},
                {"q": "x" * 301},
            ):
                rejected = await client.get("/search", params=params | extra)
                assert rejected.status_code == 400 and not records
            deliveries = await asyncio.gather(
                client.get(
                    "/search",
                    params=params,
                    headers={"Authorization": "private-caller"},
                ),
                client.get(
                    "/search", params=params | {"q": "synthetic second public lookup"}
                ),
            )
            assert all(
                reply.status_code == 200 and len(reply.json()["results"]) == 1
                for reply in deliveries
            )
            exhausted = await client.get("/search", params=params)
            assert exhausted.status_code == 429 and len(records) == 2
        other = create_app(fixture, root, budget, window=OTHER)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=other), base_url="http://fixture"
        ) as client:
            limited = await client.get(
                "/search", params=params | {"q": "synthetic limit control"}
            )
            assert limited.status_code == 429
        restarted = create_app(
            fixture,
            root,
            ExaBudget(path, LAUNCH),
            window="m13-000000000001-01:components",
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=restarted), base_url="http://fixture"
        ) as client:
            stopped = await client.get("/search", params=params)
            assert stopped.status_code == 429
    assert set(records[:2]) == {
        "synthetic public lookup",
        "synthetic second public lookup",
    }
    assert records[2:] == ["synthetic limit control"]
    receipts = [file.read_text() for file in root.glob("*.json")]
    assert len(receipts) == 6
    assert all(
        "synthetic" not in receipt and "private-caller" not in receipt
        for receipt in receipts
    )


def test_http_receipts_and_no_retry_after_throttle():
    with TemporaryDirectory() as directory:
        asyncio.run(exercise_http(Path(directory)))


if __name__ == "__main__":
    test_exact_ceiling_and_unknown_reservation()
    test_http_receipts_and_no_retry_after_throttle()
