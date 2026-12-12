"""Check the real search request across a private Docker network and relay restart."""

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_execute_live_trial import wait_services
from m13_live_docker import RESTRICTIONS, Window, docker

METER_IMPORTS = """
import sys
from pathlib import Path

import m13_exa_public_discovery

sys.modules["scripts.m13_exa_public_discovery"] = m13_exa_public_discovery
from m13_exa_discovery import ExaBudget, create_app
from test_exa_discovery import LAUNCH, WINDOW, windows

campaign = Path("/budget/search.sqlite3")
"""

START = (
    METER_IMPORTS
    + """
import asyncio
import json

import httpx
import uvicorn


async def mock_provider(request):
    if request.url.host != "mcp.exa.ai":
        raise RuntimeError("Unexpected fake search route")
    message = json.loads(request.content)
    method = message["method"]
    if method == "notifications/initialized":
        return httpx.Response(202)
    if method == "initialize":
        result = {"protocolVersion": "2025-03-26"}
    elif method == "tools/call":
        assert message["params"]["arguments"]["query"].startswith("Synthetic client lookup")
        result = {"structuredContent": {"results": [{
            "url": "https://fixture.example/public-manual",
            "title": "Synthetic public manual",
            "text": "Fixture excerpt",
        }]}}
    else:
        raise RuntimeError("Unexpected fake provider method")
    return httpx.Response(200, json={"id": message["id"], "result": result})


async def run():
    budget = ExaBudget(campaign, LAUNCH)
    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_provider)) as upstream:
        app = create_app(upstream, Path("/proof"), budget, window=WINDOW)
        config = uvicorn.Config(app, host="0.0.0.0", port=8080, access_log=False)
        await uvicorn.Server(config).serve()


asyncio.run(run())
"""
)

CLIENT = """
import asyncio
import sys

from agent.exceptions import RetryableRateLimitError
from agent.searxng_client import SearXNGClient


async def run():
    client = SearXNGClient(sys.argv[1])
    try:
        rows, health = await client.search(
            "Synthetic client lookup for " + sys.argv[2], limit=8,
            raise_on_rate_limit=True,
        )
        assert health.engines_responding == 1
        assert len(rows) == 1 and rows[0]["url"] == "https://fixture.example/public-manual"
        if sys.argv[2] == "after-restart":
            try:
                await client.search("Synthetic client lookup beyond the cap", raise_on_rate_limit=True)
            except RetryableRateLimitError:
                pass
            else:
                raise AssertionError("Search client did not observe the restored cap")
    finally:
        await client.close()


asyncio.run(run())
"""

CHECK = (
    METER_IMPORTS
    + """
import json
from contextlib import closing

with closing(ExaBudget(campaign, LAUNCH).connect()) as connection:
    assert connection.execute("SELECT window, delivered FROM dispatches").fetchall() == [(WINDOW, 1), (WINDOW, 1)]
files = list(Path("/proof").glob("*.json"))
assert len(files) == 4
for path in files:
    raw = path.read_text()
    assert "Synthetic client lookup" not in raw and "https://" not in raw
    receipt = json.loads(raw)
    if path.name.endswith(".intent.json"):
        assert receipt == {"endpoint": "exa-mcp-lite"}
    else:
        assert receipt == {"upstream_status": 200, "delivered": True, "results": 1, "failure_kind": None}
"""
)


def main():
    image = sys.argv[1]
    owner = f"m13-exa-client-offline-{os.environ['GITHUB_RUN_ID']}"
    source = Path(__file__).resolve().parent
    files = (
        source / "m13_exa_discovery.py",
        source / "test_exa_discovery.py",
        source.parent / "m13-calibration" / "m13_exa_public_discovery.py",
    )
    python_env = ("-e", "PYTHONPATH=/tmp:/benchmark/agent-svc:/benchmark")
    with (
        TemporaryDirectory(prefix=owner) as temporary,
        Window(owner, "client", Path(temporary)) as window,
    ):
        campaign, _ = window.seed_volume("campaign", image)
        receipts, _ = window.seed_volume("receipts", image)
        mounts = (
            "--mount",
            f"type=volume,source={campaign},target=/budget",
            "--mount",
            f"type=volume,source={receipts},target=/proof",
        )
        (internal,) = json.loads(docker("network", "inspect", window.private))
        assert internal["Internal"] is True

        def create_fixture(leaf, network, program):
            name = window.reserve_container(leaf)
            docker(
                "create",
                "--name",
                name,
                "--network",
                network,
                "--user",
                "0:0",
                *RESTRICTIONS,
                *mounts,
                *python_env,
                "--entrypoint",
                "python",
                image,
                "-c",
                program,
            )
            for path in files:
                docker("cp", str(path), f"{name}:/tmp/{path.name}")
            return name

        initialize = create_fixture(
            "initialize",
            "none",
            METER_IMPORTS + "\nExaBudget.initialize(campaign, LAUNCH, windows())",
        )
        docker("start", "-a", initialize)
        for stage in ("before-restart", "after-restart"):
            broker = create_fixture(stage, window.private, START)
            docker("start", broker)
            (details,) = json.loads(docker("inspect", broker))
            assert set(details["NetworkSettings"]["Networks"]) == {window.private}
            assert not details["HostConfig"]["PortBindings"]
            wait_services(image, window.private, {broker: 8080})
            worker = window.reserve_container(f"{stage}-worker")
            docker(
                "run",
                "--rm",
                "--name",
                worker,
                "--network",
                window.private,
                *RESTRICTIONS,
                "--entrypoint",
                "python",
                image,
                "-c",
                CLIENT,
                f"http://{broker}:8080",
                stage,
            )
            docker("stop", "--time", "10", broker)
        check = create_fixture("verify", "none", CHECK)
        docker("start", "-a", check)
    sys.stdout.write(
        "Real search client used two synthetic search slots across a relay restart and saw the restored cap.\n"
    )


if __name__ == "__main__":
    main()
