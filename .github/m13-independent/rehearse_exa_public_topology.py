"""Exercise the real search client and the keyless Exa relay on public inputs."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_execute_live_trial import verify_bing_relay as verify_discovery_isolation
from m13_execute_live_trial import wait_services
from m13_live_docker import RESTRICTIONS, Window, docker

PROBE = """
import asyncio
import json
import sys
from urllib.parse import urlsplit

import httpx

from agent.searxng_client import SearXNGClient
from scripts.m13_exa_public_discovery import PUBLIC_LOOKUPS


async def main():
    address = sys.argv[1]
    client = SearXNGClient(address)
    outcomes = []
    try:
        async with httpx.AsyncClient(base_url=address, trust_env=False) as transport:
            denied = await transport.get(
                "/search", params={"q": "unallocated rehearsal input", "format": "json"}
            )
            assert denied.status_code == 400
        for query, official in PUBLIC_LOOKUPS.items():
            records, health = await client.search(query)
            outcomes.append({
                "results": len(records),
                "engine_responded": health.engines_responding == 1,
                "found_official_host": any(
                    urlsplit(row["url"]).hostname == official for row in records
                ),
            })
        async with httpx.AsyncClient(base_url=address, trust_env=False) as transport:
            exhausted = await transport.get(
                "/search", params={"q": next(iter(PUBLIC_LOOKUPS)), "format": "json"}
            )
            assert exhausted.status_code == 429
    finally:
        await client.close()
    print(json.dumps(outcomes, sort_keys=True))


asyncio.run(main())
"""


def main() -> None:
    if os.environ.get("RUNNER_NAME") not in {"saru-groktopus-1", "saru-groktopus-2"}:
        raise ValueError("Unexpected public Exa rehearsal runner")
    if {"M13_BRAVE_KEY", "M13_MODEL_KEY", "M13_TRIAL_CAPSULE"} & set(os.environ):
        raise ValueError("Public Exa rehearsal received live benchmark inputs")
    runner_image = os.environ["M13_METER_IMAGE"]
    owner = f"m13-exa-public-{os.environ['GITHUB_RUN_ID']}"
    with (
        TemporaryDirectory(prefix=owner) as path,
        Window(owner, "probe", Path(path)) as window,
    ):
        volume, keeper = window.seed_volume("search-ledger", runner_image)
        leaf = "exa"
        process = window.broker(
            leaf,
            runner_image,
            "scripts.m13_exa_public_discovery",
            {},
            ("--ledger", "/proof", "--max-calls", "3"),
            volume,
        )
        verify_discovery_isolation(window, leaf)
        broker = window.name(leaf)
        wait_services(runner_image, window.private, {broker: 8080})
        rows = json.loads(
            docker(
                "run",
                "--rm",
                "--network",
                window.private,
                *RESTRICTIONS,
                "--entrypoint",
                "python",
                runner_image,
                "-c",
                PROBE,
                f"http://{broker}:8080",
            )
        )
        docker("stop", "--time", "15", broker)
        process.wait(timeout=20)
        entries = docker("exec", keeper, "ls", "-A", "/proof").decode().splitlines()
        intents = [name for name in entries if name.endswith(".intent.json")]
        assert len(entries) == 6 and len(intents) == 3
        for name in intents:
            data = json.loads(docker("exec", keeper, "cat", f"/proof/{name}"))
            assert data == {"endpoint": "exa-mcp-lite"}
        receipts = [
            json.loads(docker("exec", keeper, "cat", f"/proof/{name}"))
            for name in entries
            if not name.endswith(".intent.json")
        ]
        assert all(
            set(row) == {"upstream_status", "delivered", "results", "failure_kind"}
            for row in receipts
        )
    result = {
        "image_source_revision": os.environ["M13_CANDIDATE_REVISION"],
        "engine": "exa-mcp-lite",
        "public_cases": rows,
        "component_receipts": receipts,
        "search_attempt_ceiling": 3,
        "brave_attempts": 0,
        "model_attempts": 0,
        "held_out_cases": 0,
    }
    target = Path(os.environ["RUNNER_TEMP"]) / f"{owner}.json"
    target.write_text(json.dumps(result, sort_keys=True) + "\n")
    if not all(row["engine_responded"] and row["found_official_host"] for row in rows):
        raise RuntimeError("One or more public Exa probes missed its official host")


if __name__ == "__main__":
    main()
