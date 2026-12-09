"""Verify the complete metered acquisition path with one public fixture."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from m13_live_docker import SEARCH, RESTRICTIONS, Window, docker

READY = """
import socket
import sys
import time

for target, value in zip(sys.argv[1::2], sys.argv[2::2], strict=True):
    deadline = time.monotonic() + 35
    while True:
        try:
            with socket.create_connection((target, int(value)), timeout=1):
                break
        except OSError:
            if time.monotonic() >= deadline:
                raise SystemExit("An admitted disposable service did not become ready")
            time.sleep(0.25)
"""
PROBE = """
import asyncio
import json
from pathlib import Path
import socket
import sys
from urllib.parse import urlsplit

import httpx
from agent.scraper_client import ScraperClient
from agent.searxng_client import SearXNGClient

params = json.load(sys.stdin)
for host in (urlsplit(params["raw_model_url"]).hostname, "api.search.brave.com"):
    try:
        with socket.create_connection((host, 443), timeout=2):
            raise SystemExit("A private caller reached an upstream outside its meter")
    except OSError:
        pass

async def exercise():
    async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            params["model_url"] + "/chat/completions",
            headers={"Authorization": "Bearer " + params["model_token"]},
            json={
                "model": params["model_alias"],
                "messages": [{"role": "user", "content": "Reply only OK. Synthetic fixture only."}],
                "max_tokens": 16,
            },
        )
        if response.status_code != 200:
            raise SystemExit("The metered synthetic model completion did not succeed")
    engine = SearXNGClient(params["search_url"])
    scraper = ScraperClient(params["scraper_url"])
    try:
        rows, _health = await engine.search(
            "site:iana.org/domains/reserved example domains",
            limit=2,
            raise_on_rate_limit=True,
        )
        if not rows:
            raise SystemExit("The production-key search fixture returned no evidence")
        url = "https://www.iana.org/domains/reserved"
        acquired = await scraper.scrape(url, lightweight_only=True)
        text = (acquired.get("data") or {}).get("markdown") or ""
        if not acquired.get("success") or "example" not in text.casefold():
            raise SystemExit("The pinned scraper did not retain the designated public fixture")
    finally:
        await engine.close()
        await scraper.close()

asyncio.run(exercise())
"""


def summarize(image, module, volume, *, flags=()):
    answer = docker(
        "run", "--rm", "--network", "none", "--user", "0:0", *RESTRICTIONS,
        "--mount", f"type=volume,source={volume},target=/proof,readonly",
        "--entrypoint", "python", image, "-m", module, "summarize",
        "--ledger", "/proof", *flags,
    )
    return json.loads(answer)


def run():
    image = os.environ["M13_CANDIDATE_IMAGE"]
    meter = os.environ["M13_METER_IMAGE"]
    base = os.environ["M13_MODEL_BASE"]
    model = os.environ["M13_MODEL_ALIAS"]
    prefix = f"m13-route-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    if not all(os.environ.get(name) for name in ("M13_MODEL_KEY", "M13_BRAVE_KEY", "M13_MODEL_BASE", "M13_MODEL_ALIAS")):
        raise SystemExit("Preflight provider configuration incomplete")
    with TemporaryDirectory(prefix="m13-route-") as path:
        scratch = Path(path)
        config = scratch / "slopsearx" / "config.yaml"
        config.parent.mkdir()
        config.write_bytes(docker(
            "run", "--rm", "--network", "none", "--entrypoint", "python", SEARCH, "-c",
            (
                "import json; from slopsearx.config import load_config; "
                "print(json.dumps({'engines': {k: {'enabled': k == 'brave'} "
                "for k in load_config().engines}, 'default_engines': ['brave'], "
                "'enable_suggestions': False, 'routing': {'enabled': False}}))"
            ),
        ))
        with Window(prefix, "fixture", scratch) as arm:
            model_volume, _ = arm.seed_volume("model-ledger", meter)
            brave_volume, _ = arm.seed_volume("brave-ledger", meter)
            arm.broker(
                "model-meter", meter, "scripts.run_m13_provider_meter",
                {
                    "GROKTOCRAWL_M13_PROVIDER_URL": base,
                    "GROKTOCRAWL_M13_PROVIDER_KEY": os.environ["M13_MODEL_KEY"],
                    "GROKTOCRAWL_M13_METER_KEY": arm.model_key,
                },
                ("serve", "--ledger", "/proof", "--bind-host", "0.0.0.0", "--port", "19101",
                 "--model", model, "--max-calls", "1"),
                model_volume,
            )
            arm.broker(
                "brave-meter", meter, "scripts.m13_brave_meter",
                {
                    "GROKTOCRAWL_M13_BRAVE_KEY": os.environ["M13_BRAVE_KEY"],
                    "GROKTOCRAWL_M13_BRAVE_METER_KEY": arm.search_key,
                },
                ("serve", "--ledger", "/proof", "--bind-host", "0.0.0.0", "--port", "19102",
                 "--max-calls", "1"),
                brave_volume,
            )
            worker = arm.acquisition(config)
            docker(
                "run", "--rm", "--network", arm.private, *RESTRICTIONS,
                "--entrypoint", "python", image, "-c", READY,
                arm.name("model-meter"), "19101", arm.name("search"), "8080",
                arm.name("scraper"), "8001",
            )
            try:
                docker(
                    "run", "--rm", "-i", "--network", arm.private, *RESTRICTIONS,
                    "--entrypoint", "python", image, "-c", PROBE,
                    stdin=json.dumps({
                        "raw_model_url": base,
                        "model_url": worker["LLM_BASE_URL"],
                        "search_url": worker["SEARXNG_URL"],
                        "scraper_url": worker["SCRAPER_URL"],
                        "model_token": worker["LLM_API_KEY"],
                        "model_alias": model,
                    }).encode(),
                )
            finally:
                # A stopped ledger detects any upstream attempt with uncertain
                # disposition. The preflight workflow never retries the fixture.
                for leaf in ("model-meter", "brave-meter"):
                    docker("stop", "--time", "15", arm.name(leaf))
                model_receipt = summarize(meter, "scripts.run_m13_provider_meter", model_volume)
                brave_receipt = summarize(
                    meter, "scripts.m13_brave_meter", brave_volume,
                    flags=("--unit-microusd", "5000"),
                )
                receipt = {
                    "schema_version": "m13-metered-route-rehearsal/1",
                    "candidate_revision": os.environ["M13_CANDIDATE_REVISION"],
                    "search": brave_receipt,
                    "model": model_receipt,
                    "held_out_cases": 0,
                }
                receipt_path = Path(os.environ["RUNNER_TEMP"]) / "m13-live-route-receipt.json"
                receipt_path.write_text(json.dumps(receipt, sort_keys=True) + "\n")
            assert model_receipt["attempted_calls"] == model_receipt["reconciled_calls"] == 1
            assert brave_receipt["attempted"] == brave_receipt["billable_successes"] == 1
    print("The isolated model, Brave and source acquisition routes completed their public fixture.")


if __name__ == "__main__":
    run()
