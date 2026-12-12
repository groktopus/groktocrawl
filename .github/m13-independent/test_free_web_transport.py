"""Test the Yahoo relay and all-free campaign ledger without external traffic."""

import asyncio
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from m13_free_web_search import ENGINE, FreeWebBudget, create_app


def test_yahoo_search_has_no_fallback():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        asyncio.run(exercise(root, known_unavailable=True))


def test_ambiguous_yahoo_response_stops_dispatch_globally():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        asyncio.run(exercise(root, known_unavailable=False))


async def exercise(root, *, known_unavailable):
    launch = "a" * 64
    windows = {
        f"m13-{index:012x}-01:{arm}": 3 if arm == "components" else 2
        for index in range(46)
        for arm in ("control", "treatment", "components")
    }
    window, _, components = list(windows)[:3]
    path = root / "budget.sqlite3"
    budget = FreeWebBudget.initialize(path, launch, windows)
    with closing(budget.connect()) as db:
        assert db.execute(
            "SELECT COUNT(*), SUM(allowance) FROM windows"
        ).fetchone() == (138, 322)
    calls = []

    async def upstream(request):
        assert request.url.host == "172.30.0.5"
        assert request.url.path == "/search"
        assert dict(request.url.params) == {
            "engines": "yahoo",
            "format": "json",
            "q": "public fixture",
        }
        assert (
            "authorization" not in request.headers and "cookie" not in request.headers
        )
        calls.append(request.url)
        if len(calls) == 2:
            if not known_unavailable:
                raise httpx.ReadTimeout("fixture timeout", request=request)
            return httpx.Response(
                200, json={"unresponsive_engines": [["yahoo", "access denied"]]}
            )
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": "https://fixture.example/doc", "engines": ["yahoo"]}
                ],
                "unresponsive_engines": [],
            },
        )

    ledger = root / "receipts"
    ledger.mkdir()
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as mock:
        app = create_app(mock, ledger, budget, backend="172.30.0.5", window=window)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (
                await client.get("/search?q=public+fixture&format=json&engines=brave")
            ).status_code == 400
            reply = await client.get("/search?q=public+fixture&format=json")
            assert reply.status_code == 200
            assert reply.json()["engines"] == [{"name": "yahoo", "results": 1}]
            assert (
                await client.get("/search?q=public+fixture&format=json")
            ).status_code == 502
        reopened = FreeWebBudget(path, launch)
        assert not reopened.reserve(window, "same-window-retry")
        if known_unavailable:
            closed_receipts = {
                path.stem: json.loads(path.read_bytes())["delivered"]
                for path in ledger.glob("*.json")
                if not path.name.endswith(".intent.json")
            }
            reopened.close_settled({window: closed_receipts})
            component_ledger = root / "component-receipts"
            component_ledger.mkdir()
            component = create_app(
                mock,
                component_ledger,
                reopened,
                backend="172.30.0.5",
                window=components,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=component), base_url="http://test"
            ) as client:
                reply = await client.get("/search?q=public+fixture&format=json")
                assert reply.status_code == 200
            assert len(calls) == 3
        else:
            assert not reopened.reserve(components, "blocked-after-ambiguous-result")
            assert len(calls) == 2
    records = sorted(
        json.loads(file.read_bytes()).get("endpoint", "")
        for file in ledger.glob("*.intent.json")
    )
    assert records == [ENGINE, ENGINE]
    assert all(
        "public fixture" not in receipt.read_text() for receipt in ledger.iterdir()
    )
