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
from scripts.m13_exa_public_discovery import PUBLIC_SUITES


async def main():
    address = sys.argv[1]
    suite = sys.argv[3]
    lookups = PUBLIC_SUITES[suite]
    assert len(lookups) == int(sys.argv[2])
    client = SearXNGClient(address)
    outcomes = []
    try:
        async with httpx.AsyncClient(base_url=address, trust_env=False) as transport:
            denied = await transport.get(
                "/search", params={"q": "unallocated rehearsal input", "format": "json"}
            )
            assert denied.status_code == 400
        for index, (case, arm, query, reference) in enumerate(lookups):
            if suite == "cadence" and index:
                await asyncio.sleep(30 if index == 7 else 2)
            records, health = await client.search(query)
            exact_rank = None
            for rank, row in enumerate(records, start=1):
                url = urlsplit(row["url"])
                host = (url.hostname or "").removeprefix("www.")
                if (host, url.path.rstrip("/")) == reference:
                    exact_rank = rank
                    break
            outcomes.append({
                "case": case,
                "arm": arm,
                "results": len(records),
                "engine_responded": health.engines_responding == 1,
                "exact_page_rank": exact_rank,
                "within_fetch_ceiling": exact_rank is not None and exact_rank <= 3,
            })
            if not outcomes[-1]["engine_responded"]:
                break
        if len(outcomes) == len(lookups):
            async with httpx.AsyncClient(base_url=address, trust_env=False) as transport:
                exhausted = await transport.get(
                    "/search", params={"q": lookups[0][2], "format": "json"}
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
    suite = os.environ.get("M13_EXA_PUBLIC_SUITE", "ranking")
    max_calls = {"ranking": 4, "cadence": 14}[suite]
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
            ("--ledger", "/proof", "--max-calls", str(max_calls), "--suite", suite),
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
                str(max_calls),
                suite,
                timeout=180,
            )
        )
        docker("stop", "--time", "15", broker)
        process.wait(timeout=20)
        entries = docker("exec", keeper, "ls", "-A", "/proof").decode().splitlines()
        intents = [name for name in entries if name.endswith(".intent.json")]
        assert len(entries) == 2 * len(intents) and 0 < len(intents) <= len(rows)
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
        "suite": suite,
        "public_cases": rows,
        "component_receipts": receipts,
        "search_attempt_ceiling": max_calls,
        "brave_attempts": 0,
        "model_attempts": 0,
        "held_out_cases": 0,
    }
    target = Path(os.environ["RUNNER_TEMP"]) / f"{owner}.json"
    target.write_text(json.dumps(result, sort_keys=True) + "\n")
    if len(rows) != max_calls or not all(row["engine_responded"] for row in rows):
        raise RuntimeError("One or more public Exa searches failed")


if __name__ == "__main__":
    main()
