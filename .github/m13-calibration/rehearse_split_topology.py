"""Check the isolated component search route on the existing Saru runner."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_execute_live_trial import verify_bing_relay, wait_services
from m13_live_docker import RESTRICTIONS, Window, docker

PROBE = """
import asyncio
import json
import sys
from urllib.parse import urlsplit

from agent.searxng_client import SearXNGClient

async def main():
    client = SearXNGClient(sys.argv[1])
    try:
        rows, health = await client.search("git worktree prune git-scm documentation")
    finally:
        await client.close()
    assert health.engines_total == health.engines_responding == 1
    assert any(urlsplit(row["url"]).hostname == "git-scm.com" for row in rows)
    print(json.dumps({"results": len(rows), "found_official_reference": True}))

asyncio.run(main())
"""


def main():
    if os.environ.get("RUNNER_NAME") not in {"saru-groktopus-1", "saru-groktopus-2"}:
        raise ValueError("Unexpected split-route rehearsal runner")
    expected = {"M13_BRAVE_KEY", "M13_MODEL_KEY", "M13_TRIAL_CAPSULE"}
    if expected & set(os.environ):
        raise ValueError("Split-route rehearsal has live benchmark inputs")
    image = os.environ["M13_CANDIDATE_IMAGE"]
    meter = os.environ["M13_METER_IMAGE"]
    owner = f"m13-live-{os.environ['GITHUB_RUN_ID']}-m13-000000000001-01"
    with TemporaryDirectory(prefix=owner) as path:
        with Window(owner, "components", Path(path)) as arm:
            volume, keeper = arm.seed_volume("search-ledger", meter)
            leaf = "bing"
            assert len(arm.name(leaf)) <= 63
            arm.broker(
                leaf,
                meter,
                "scripts.m13_bing_discovery",
                {},
                ("--ledger", "/proof"),
                volume,
            )
            verify_bing_relay(arm, leaf)
            acquisition = arm.acquisition(None, bing=True)
            assert acquisition["SEARXNG_URL"] == f"http://{arm.name(leaf)}:8080"
            wait_services(image, arm.private, {arm.name(leaf): 8080})
            result = json.loads(
                docker(
                    "run",
                    "--rm",
                    "--network",
                    arm.private,
                    *RESTRICTIONS,
                    "--entrypoint",
                    "python",
                    image,
                    "-c",
                    PROBE,
                    acquisition["SEARXNG_URL"],
                )
            )
            docker("stop", "--time", "15", arm.name(leaf))
            volumes = json.loads(docker("inspect", keeper))[0]["Mounts"]
            assert [entry["Name"] for entry in volumes] == [volume]
            entries = docker("exec", keeper, "ls", "-A", "/proof").decode().splitlines()
            assert (
                len(entries) == 2
                and sum(name.endswith(".intent.json") for name in entries) == 1
            )
    result.update(
        candidate_revision=os.environ["M13_CANDIDATE_REVISION"],
        component_engine="bing-rss",
        isolated_component_route=True,
        component_attempts=1,
        brave_attempts=0,
        model_attempts=0,
        held_out_cases=0,
    )
    target = Path(os.environ["RUNNER_TEMP"]) / "m13-split-route-receipt.json"
    target.write_text(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
