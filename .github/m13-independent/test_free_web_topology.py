"""Rehearse the actual Yahoo relay across two Docker bridges with a local backend."""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from m13_execute_live_trial import verify_alternate_relay, wait_services
from m13_execute_work_order import alternate_campaign
from m13_live_docker import RESTRICTIONS, Window, docker

BACKEND = """
from fastapi import FastAPI
from fastapi.responses import JSONResponse
import uvicorn

app = FastAPI()

@app.get("/search")
async def search(q: str, engines: str, format: str):
    assert engines == "yahoo" and format == "json"
    if q == "synthetic unavailable upstream":
        return JSONResponse({"results": [], "unresponsive_engines": [["yahoo", "throttled"]]})
    return {
        "results": [{"url": "https://fixture.example/docs", "title": "Fixture", "engines": ["yahoo"], "engine": "yahoo"}],
        "unresponsive_engines": [],
    }

uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False)
"""

CLIENT = """
import asyncio
import socket
import sys
import httpx

from agent.searxng_client import SearXNGClient

async def run():
    relay, backend = sys.argv[1:]
    try:
        socket.create_connection((backend, 8080), timeout=2)
    except OSError:
        pass
    else:
        raise AssertionError("The benchmark worker bypassed the Yahoo meter")
    client = SearXNGClient(relay)
    try:
        results, health = await client.search("synthetic public docs")
        assert health.engines_responding == 1
        assert results[0]["url"] == "https://fixture.example/docs"
    finally:
        await client.close()
    async with httpx.AsyncClient(base_url=relay, trust_env=False) as http:
        response = await http.get("/search", params={"q": "synthetic unavailable upstream", "format": "json"})
        assert response.status_code == 502
        retry = await http.get("/search", params={"q": "must not dispatch", "format": "json"})
        assert retry.status_code == 429

asyncio.run(run())
"""


def main():
    candidate, meter = sys.argv[1:]
    owner = f"m13-yahoo-offline-{os.environ['GITHUB_RUN_ID']}"
    launch = "a" * 64
    trial = "m13-000000000000-01"
    manifest = {
        "trials": [{"case_id": f"m13-{i:012x}", "repetition": 1} for i in range(46)],
    }
    with (
        patch.dict(os.environ, {"M13_METER_IMAGE": meter}),
        TemporaryDirectory(prefix=owner) as temporary,
        alternate_campaign(manifest, launch, free_web=True) as budget,
        Window(owner, "control", Path(temporary)) as window,
    ):
        ledger, keeper = window.seed_volume("receipts", meter)
        backend = window.reserve_container("backend")
        docker(
            "run",
            "-d",
            "--name",
            backend,
            "--network",
            window.egress,
            *RESTRICTIONS,
            "--entrypoint",
            "python",
            meter,
            "-c",
            BACKEND,
        )
        address = (
            docker(
                "inspect",
                "--format",
                f'{{{{(index .NetworkSettings.Networks "{window.egress}").IPAddress}}}}',
                backend,
            )
            .decode()
            .strip()
        )
        wait_services(candidate, window.egress, {address: 8080})
        window.broker(
            "free-web",
            meter,
            "scripts.m13_free_web_search",
            {},
            (
                "--ledger",
                "/proof",
                "--launch",
                launch,
                "--backend",
                address,
                "--window",
                f"{trial}:control",
            ),
            ledger,
            alternate_budget=budget,
        )
        verify_alternate_relay(window, "free-web", {"/proof", "/alternate-budget"})
        relay = window.name("free-web")
        wait_services(candidate, window.private, {relay: 8080})
        docker(
            "run",
            "--rm",
            "--network",
            window.private,
            *RESTRICTIONS,
            "--entrypoint",
            "python",
            candidate,
            "-c",
            CLIENT,
            f"http://{relay}:8080",
            address,
        )
        assert len(docker("exec", keeper, "ls", "-1", "/proof").splitlines()) == 4
    sys.stdout.write(
        "The real client reached Yahoo only through the metered bridge and stopped after a simulated upstream failure.\n"
    )


if __name__ == "__main__":
    main()
