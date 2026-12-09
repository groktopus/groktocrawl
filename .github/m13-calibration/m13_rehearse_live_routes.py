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
import socket
import sys
from urllib.parse import urlsplit

import httpx
from agent.scraper_client import ScraperClient

params = json.load(sys.stdin)
hosts = ["api.search.brave.com"]
if params["model_probe"]:
    hosts.append(urlsplit(params["raw_model_url"]).hostname)
for host in hosts:
    try:
        with socket.create_connection((host, 443), timeout=2):
            raise SystemExit("A private caller reached an upstream outside its meter")
    except OSError:
        pass

async def exercise():
    if params["model_probe"]:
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
    async with httpx.AsyncClient(timeout=7, follow_redirects=False, trust_env=False) as client:
        admitted = await client.get(
            params["search_meter_url"],
            headers={"X-Subscription-Token": params["search_meter_token"]},
        )
        if admitted.status_code != 400:
            raise SystemExit("Unexpected disposable Brave meter authentication result")
    async with httpx.AsyncClient(timeout=18, follow_redirects=False, trust_env=False) as client:
        response = await client.get(
            params["search_url"] + "/search",
            params={"q": "IANA example domains", "format": "json", "language": "en", "pageno": 1},
            headers={"User-Agent": "GroktoCrawl/0.1", "X-Forwarded-For": "127.0.0.1"},
        )
        payload = response.json()
    if response.status_code != 200:
        engine_rows = payload.get("unresponsive_engines") or []
        reasons = " ".join(str(row[1]).casefold() for row in engine_rows if len(row) >= 2)
        if "no engines" in reasons:
            raise SystemExit("PINNED_SEARCH_ENGINE_UNAVAILABLE")
        if "name or service" in reasons or "name resolution" in reasons:
            raise SystemExit("PINNED_SEARCH_ENGINE_DNS")
        if "connection" in reasons or "connect" in reasons:
            raise SystemExit("PINNED_SEARCH_ENGINE_CONNECT")
        if "timeout" in reasons or "timed out" in reasons:
            raise SystemExit("PINNED_SEARCH_ENGINE_TIMEOUT")
        if "401" in reasons:
            raise SystemExit("PINNED_SEARCH_ENGINE_AUTH")
        raise SystemExit(f"PINNED_SEARCH_HTTP_{response.status_code}")
    if not payload.get("results"):
        raise SystemExit("The production-key search fixture returned no evidence")
    if params["synthetic"]:
        return
    scraper = ScraperClient(params["scraper_url"])
    try:
        acquired = await scraper.scrape("https://www.iana.org/domains/reserved", lightweight_only=True)
        text = (acquired.get("data") or {}).get("markdown") or ""
        if not acquired.get("success") or "example" not in text.casefold():
            raise SystemExit("The pinned scraper did not retain the designated public fixture")
    finally:
        await scraper.close()

asyncio.run(exercise())
"""

SEARCH_ADMISSION = """
import asyncio
import json
import os
import sys

import httpx
from slopsearx.config import load_config

expected = json.load(sys.stdin)
settings = load_config()
engine = settings.engines["brave"]
if (settings.default_engines != ["brave"] or not engine.enabled
        or engine.base_url != expected["url"]
        or engine.api_key != os.environ["ENGINE_BRAVE_API_KEY"]):
    raise SystemExit("PINNED_SEARCH_CONFIG_MISMATCH")

async def inspect():
    try:
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            reply = await client.get(
                engine.base_url,
                headers={"X-Subscription-Token": os.environ["ENGINE_BRAVE_API_KEY"]},
            )
    except httpx.TimeoutException:
        raise SystemExit("PINNED_SEARCH_TO_METER_TIMEOUT")
    except httpx.HTTPError:
        raise SystemExit("PINNED_SEARCH_TO_METER_HTTP_ERROR")
    if reply.status_code != 400:
        raise SystemExit("PINNED_SEARCH_TO_METER_ADMISSION_ERROR")

asyncio.run(inspect())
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
    stage = os.environ.get("M13_ROUTE_STAGE")
    synthetic = stage == "offline_fixture"
    model_probe = stage not in ("search_only", "offline_fixture")
    base = os.environ.get("M13_MODEL_BASE", "")
    model = os.environ.get("M13_MODEL_ALIAS", "")
    prefix = f"m13-route-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    required = ("M13_BRAVE_KEY", "M13_MODEL_KEY", "M13_MODEL_BASE", "M13_MODEL_ALIAS") if model_probe else ("M13_BRAVE_KEY",)
    if not synthetic and not all(os.environ.get(name) for name in required):
        raise SystemExit("Preflight provider configuration incomplete")
    with TemporaryDirectory(prefix="m13-route-") as path:
        scratch = Path(path)
        config = scratch / "slopsearx" / "config.yaml"
        config.parent.mkdir(mode=0o755)
        config.write_bytes(docker(
            "run", "--rm", "--network", "none", "--entrypoint", "python", SEARCH, "-c",
            (
                "import json; from slopsearx.config import load_config; "
                "print(json.dumps({'engines': {k: {'enabled': k == 'brave'} "
                "for k in load_config().engines}, 'default_engines': ['brave'], "
                "'enable_suggestions': False, 'routing': {'enabled': False}}))"
            ),
        ))
        config.parent.chmod(0o755)
        config.chmod(0o644)
        with Window(prefix, "fixture", scratch) as arm:
            brave_volume, _ = arm.seed_volume("brave-ledger", meter)
            if model_probe:
                model_volume, _ = arm.seed_volume("model-ledger", meter)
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
                "brave-meter", meter,
                "scripts.m13_brave_fixture_meter" if synthetic else "scripts.m13_brave_meter",
                {
                    "GROKTOCRAWL_M13_BRAVE_KEY": os.environ.get("M13_BRAVE_KEY", ""),
                    "GROKTOCRAWL_M13_BRAVE_METER_KEY": arm.search_key,
                },
                ("serve", "--ledger", "/proof", "--bind-host", "0.0.0.0", "--port", "19102",
                 "--max-calls", "1"),
                brave_volume,
            )
            worker = arm.acquisition(config)
            targets = (arm.name("store"), "6379", arm.name("brave-meter"), "19102", arm.name("search"), "8080",
                       arm.name("scraper"), "8001")
            if model_probe:
                targets += (arm.name("model-meter"), "19101")
            docker(
                "run", "--rm", "--network", arm.private, *RESTRICTIONS,
                "--entrypoint", "python", image, "-c", READY, *targets,
            )
            try:
                docker(
                    "exec", "-i", arm.name("search"), "python", "-c", SEARCH_ADMISSION,
                    stdin=json.dumps({"url": arm.brave_meter_url}).encode(),
                    fixture_errors=("PINNED_SEARCH_CONFIG_MISMATCH", "PINNED_SEARCH_TO_METER_TIMEOUT",
                                    "PINNED_SEARCH_TO_METER_HTTP_ERROR",
                                    "PINNED_SEARCH_TO_METER_ADMISSION_ERROR"),
                )
                docker(
                    "run", "--rm", "-i", "--network", arm.private, *RESTRICTIONS,
                    "--env", "NO_PROXY=*", "--entrypoint", "python", image, "-c", PROBE,
                    fixture_errors=(
                        "A private caller reached an upstream outside its meter",
                        "Unexpected disposable Brave meter authentication result",
                        "The pinned search API timed out before returning evidence",
                        "The pinned search API returned an HTTP error",
                        "The production-key search fixture returned no evidence",
                        "The pinned scraper did not retain the designated public fixture",
                        *(f"PINNED_SEARCH_HTTP_{code}" for code in range(400, 600)),
                        *(f"PINNED_SEARCH_ENGINE_{kind}" for kind in
                          ("UNAVAILABLE", "DNS", "CONNECT", "TIMEOUT", "AUTH")),
                    ),
                    stdin=json.dumps({
                        "raw_model_url": base,
                        "model_probe": model_probe,
                        "synthetic": synthetic,
                        "model_url": worker["LLM_BASE_URL"],
                        "search_url": worker["SEARXNG_URL"],
                        "search_meter_url": arm.brave_meter_url,
                        "search_meter_token": arm.search_key,
                        "scraper_url": worker["SCRAPER_URL"],
                        "model_token": worker["LLM_API_KEY"],
                        "model_alias": model,
                    }).encode(),
                )
            finally:
                # A stopped ledger detects any upstream attempt with uncertain
                # disposition. The preflight workflow never retries the fixture.
                docker("stop", "--time", "15", arm.name("brave-meter"))
                model_receipt = None
                if model_probe:
                    docker("stop", "--time", "15", arm.name("model-meter"))
                    model_receipt = summarize(meter, "scripts.run_m13_provider_meter", model_volume)
                brave_receipt = summarize(
                    meter, "scripts.m13_brave_meter", brave_volume,
                    flags=() if synthetic else ("--unit-microusd", "5000"),
                )
                receipt = {
                    "schema_version": "m13-metered-route-rehearsal/1",
                    "candidate_revision": os.environ["M13_CANDIDATE_REVISION"],
                    "search": brave_receipt,
                    "model": model_receipt,
                    "held_out_cases": 0,
                    "provider_calls_mocked": synthetic,
                }
                receipt_path = Path(os.environ["RUNNER_TEMP"]) / "m13-live-route-receipt.json"
                receipt_path.write_text(json.dumps(receipt, sort_keys=True) + "\n")
            if model_probe:
                assert model_receipt["attempted_calls"] == model_receipt["reconciled_calls"] == 1
            assert brave_receipt["attempted"] == brave_receipt["billable_successes"] == 1
    print("The bounded route rehearsal passed.")


if __name__ == "__main__":
    run()
