"""Exercise the production gateway with bounded acquisition twins at 1/2/4 replicas.

This validates DNS/load balancing and configured topology, not real-browser
speedup. Run in an isolated Compose project; never point at a production stack.
"""

from __future__ import annotations

import concurrent.futures
import http.client
import json
import os
import re
import shlex
import statistics
import subprocess
import time
from itertools import repeat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUTH_HEADER = "X-GroktoCrawl-Service-Token"
COMPOSE = [
    "docker",
    "compose",
    "-p",
    os.environ.get("SCALEOUT_PROJECT_NAME", "groktocrawl-scaleout-smoke"),
    "-f",
    "docker-compose.yml",
    "-f",
    "docker-compose.scaleout.yml",
    "-f",
    "tests/fixtures/compose.scaleout.yml",
]


def compose(*args):
    return subprocess.check_output([*COMPOSE, *args], cwd=ROOT, text=True)


def fixture_credential():
    credential = compose(
        "exec",
        "-T",
        "--index",
        "1",
        "scraper-svc",
        "python",
        "-c",
        "from common.service_auth import service_token; print(service_token('scraper') or '')",
    ).strip()
    if re.fullmatch(r"[a-f0-9]{64}", credential) is None:
        raise RuntimeError("Scale-out fixture credential is unavailable")
    return credential


def request(credential, headers=None):
    start = time.monotonic()
    port = int(os.environ.get("SCRAPER_HOST_PORT", "18091"))
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request(
            "POST",
            "/scrape",
            body=b"{}",
            headers={
                "Content-Type": "application/json",
                AUTH_HEADER: credential,
                **(headers or {}),
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Scale-out fixture response status {response.status}")
        body = json.load(response)
    finally:
        conn.close()
    return time.monotonic() - start, body["backend"]


def gateway_runtime(command):
    """Run one admin command against HAProxy's container-local socket."""
    container = compose("ps", "-q", "scraper-gateway").strip()
    return subprocess.check_output(
        [
            "docker",
            "exec",
            "-i",
            container,
            "sh",
            "-c",
            f"printf '%s\\n' {shlex.quote(command)} | nc 127.0.0.1 9999",
        ],
        text=True,
    )


def cancel_client_request(credential):
    """Close a client while its bounded fixture acquisition is still active."""
    port = int(os.environ.get("SCRAPER_HOST_PORT", "18091"))
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.connect()
        connection.putrequest("POST", "/scrape")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", "2")
        connection.putheader(AUTH_HEADER, credential)
        connection.putheader("X-Test-Delay", "0.5")
        connection.endheaders()
        connection.send(b"{}")
    finally:
        connection.close()


def graceful_drain_probe(credential):
    """Drain one slot during an active request, then restore it for reuse."""
    command = "set server scrapers/scraper1 state drain"
    restore = "set server scrapers/scraper1 state ready"
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            active = pool.submit(request, credential, {"X-Test-Delay": "0.5"})
            time.sleep(0.05)
            gateway_runtime(command)
            active.result(timeout=10)
        request(credential)
    finally:
        gateway_runtime(restore)


def main():
    os.environ.setdefault("SCRAPER_HOST_PORT", "18091")
    report = {
        "workload": "100ms acquisition twin, 16 slots per one-CPU replica",
        "results": [],
    }
    try:
        for count in (1, 2, 4):
            os.environ["ADMISSION_BROWSER_LIMIT"] = str(count * 16 * 8)
            config = json.loads(compose("config", "--format", "json"))
            scraper = config["services"]["scraper-svc"]
            scraper_env = scraper["environment"]
            agent_env = config["services"]["agent-svc"]["environment"]
            assert float(scraper["cpus"]) == 1.0
            assert scraper_env["SCRAPER_MAX_BROWSER_CONCURRENCY"] == "16"
            assert scraper_env["SCRAPER_BROWSER_POOL_ENABLED"] == "true"
            assert agent_env["ADMISSION_BROWSER_LIMIT"] == str(count * 16 * 8)
            compose(
                "up",
                "-d",
                "--pull",
                "missing",
                "--scale",
                f"scraper-svc={count}",
                "scraper-gateway",
            )
            credential = fixture_credential()
            deadline = time.monotonic() + 60
            seen = set()
            while time.monotonic() < deadline:
                try:
                    with concurrent.futures.ThreadPoolExecutor(
                        max_workers=16 * count
                    ) as pool:
                        samples = list(
                            pool.map(request, repeat(credential, 16 * count))
                        )
                    seen = {backend for _, backend in samples}
                    if len(seen) == count:
                        break
                except Exception:
                    pass
                time.sleep(1)
            assert len(seen) == count, (
                f"Expected {count} healthy backends, got {len(seen)}"
            )
            single = [request(credential)[0] for _ in range(5)]
            started = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=16 * count) as pool:
                samples = list(pool.map(request, repeat(credential, 64 * count)))
            elapsed = time.monotonic() - started
            latencies = sorted(t for t, _ in samples)
            report["results"].append(
                {
                    "replicas": count,
                    "single_request_p50_seconds": statistics.median(single),
                    "requests": len(samples),
                    "distinct_backends": len({b for _, b in samples}),
                    "p50_seconds": statistics.median(latencies),
                    "p95_seconds": latencies[int(0.95 * (len(latencies) - 1))],
                    "requests_per_second": len(samples) / elapsed,
                }
            )
        cancel_client_request(credential)
        time.sleep(0.1)
        request(credential)
        report["client_cancellation_recovered"] = True

        graceful_drain_probe(credential)
        report["graceful_drain_completed_active_request"] = True
        # Fail one replica abruptly: health checks must withdraw it, and the
        # surviving backends must still serve requests after convergence.
        victim = compose("ps", "-q", "scraper-svc").splitlines()[0]
        subprocess.check_output(["docker", "stop", "--time", "0", victim])
        time.sleep(5)
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            survivors = list(pool.map(request, repeat(credential, 24)))
        assert 1 <= len({b for _, b in survivors}) <= 3
        report["backend_failure_recovered"] = True
        print(json.dumps(report, indent=2))
    finally:
        compose("down", "--remove-orphans", "--timeout", "5")


if __name__ == "__main__":
    main()
