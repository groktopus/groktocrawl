#!/usr/bin/env python3
"""Rehearse a prior Compose upgrade and image rollback on a disposable project."""

import argparse
import io
import json
import os
import re
import secrets
import subprocess
import tarfile
import tempfile
import time
from contextlib import ExitStack
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPCookieProcessor,
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

ROOT = Path(__file__).resolve().parents[1]
PRIOR = "v1.2.1"
NATIVE = "/experimental/research/v1"
PORTAL = "/research/api"
APPLICATIONS = ("agent-svc", "portal-svc")
REGISTRY = {
    "agent-svc": "ghcr.io/groktopus/groktocrawl-agent",
    "portal-svc": "ghcr.io/groktopus/groktocrawl-portal",
}
MIGRATIONS = "agent-svc/agent/experimental/migrations"
QUESTION = "When does the demonstration library open on weekdays?"
FAILURE_CODES = {
    "ask_save_failed",
    "evidence_not_verified",
    "fixture_run_failed",
    "historical_validity_unestablished",
    "model_output_limit",
    "outcome_unknown",
    "research_run_failed",
    "source_scope_unavailable",
}
PROVIDER_COUNTS = ("search", "capture", "model", "invalid_model_request")


def run(*args, capture=False, env=None, timeout=600):
    return subprocess.run(
        args,
        cwd=ROOT,
        env=env,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        timeout=timeout,
    ).stdout


def resolve_candidate(indexes):
    selected = {}
    for service, repository in REGISTRY.items():
        index = (indexes / service).read_text().strip()
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", index):
            raise ValueError(f"Invalid release index for {service}")
        selected[service] = f"{repository}@{index}"
    return selected


def image_set(project, indexes, docker):
    previous = {}
    prior_revision = run(
        "git", "rev-parse", f"{PRIOR}^{{commit}}", capture=True
    ).strip()
    for service, repository in REGISTRY.items():
        tag = f"{repository}:{PRIOR.removeprefix('v')}"
        docker("pull", tag)
        inspected = json.loads(docker("image", "inspect", tag, capture=True))[0]
        labels = inspected["Config"]["Labels"] or {}
        if labels.get("org.opencontainers.image.revision") != prior_revision:
            raise RuntimeError(f"{service} prior image revision does not match {PRIOR}")
        previous[service] = next(
            digest
            for digest in inspected["RepoDigests"]
            if digest.startswith(repository + "@sha256:")
        )
    candidate = (
        resolve_candidate(indexes)
        if indexes is not None
        else {service: f"{project}-{service}:candidate" for service in APPLICATIONS}
    )
    return previous, candidate


def provider_environment(populated, prior, password):
    values = {
        "SEARXNG_URL": "http://upgrade-provider:8090",
        "SCRAPER_URL": "http://upgrade-provider:8090",
        "LLM_BASE_URL": "http://upgrade-provider:8090/v1",
        "LLM_MODEL": "upgrade-rehearsal",
    }
    if populated:
        values["DURABLE_RESEARCH_POSTGRES_PASSWORD_FILE"] = str(password)
        # Preserve an operator-enabled prior durable installation exactly.
        for suffix in ("", "_RUNS", "_DURABLE", "_POSTGRES_ARTIFACTS"):
            values["FEATURE_EXPERIMENTAL_RESEARCH" + suffix] = "true"
        if prior:
            # v1.2.1 emits an Authorization header even when this setting is empty.
            values["LLM_API_KEY"] = "upgrade-rehearsal"
        else:
            values["PORTAL_AGENT_API_KEY_FILE"] = "/run/upgrade-fixtures/agent-api-key"
    return values


def overlay(images, prior, key_file):
    provider_file = ROOT / "scripts/portal_upgrade_provider.py"
    text = f"""services:
  upgrade-provider:
    image: python:3.13-slim
    command: [python, /upgrade-provider.py]
    volumes:
      - {json.dumps(str(provider_file) + ":/upgrade-provider.py:ro")}
    healthcheck:
      test: [CMD, python, -c, "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health')"]
      interval: 2s
      timeout: 2s
      retries: 10
  agent-svc:
    image: {images["agent-svc"]}
    build:
      context: {json.dumps(str(ROOT))}
    ports: !override ["127.0.0.1::8080"]
  portal-svc:
    image: {images["portal-svc"]}
    build:
      context: {json.dumps(str(ROOT))}
    ports: !override ["127.0.0.1::8081"]
"""
    if not prior and key_file is not None:
        text += f"    volumes:\n      - {json.dumps(str(key_file) + ':/run/upgrade-fixtures/agent-api-key:ro')}\n"
    return text


def prepare_stage(base, images, *, prior, password, key_file):
    directory = base / ("prior" if prior else "candidate")
    directory.mkdir()
    if prior:
        stock = run("git", "show", f"{PRIOR}:docker-compose.yml", capture=True)
        archive = subprocess.check_output(
            ["git", "archive", PRIOR, MIGRATIONS], cwd=ROOT, timeout=30
        )
        with tarfile.open(fileobj=io.BytesIO(archive)) as migration_files:
            migration_files.extractall(directory, filter="data")
    else:
        stock = (ROOT / "docker-compose.yml").read_text()
        mount = directory / MIGRATIONS
        mount.parent.mkdir(parents=True)
        mount.symlink_to(ROOT / MIGRATIONS, target_is_directory=True)
    (directory / "docker-compose.yml").write_text(stock)
    (directory / "rehearsal.yml").write_text(overlay(images, prior, key_file))
    values = provider_environment(password is not None, prior, password)
    if key_file:
        values["API_KEY"] = key_file.read_text()
    env_file = directory / ".env"
    env_file.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    env_file.chmod(0o600)
    return directory


class Compose:
    def __init__(self, project, directory, docker):
        self.docker = docker
        self.command = (
            "compose",
            "-p",
            project,
            "--project-directory",
            str(directory),
            "--env-file",
            str(directory / ".env"),
            "-f",
            str(directory / "docker-compose.yml"),
            "-f",
            str(directory / "rehearsal.yml"),
        )

    def __call__(self, *args, **kwargs):
        return self.docker(*self.command, *args, **kwargs)

    def up(self, *services):
        self(
            "up",
            "-d",
            "--no-build",
            "--no-deps",
            "--wait",
            "--wait-timeout",
            "180",
            *services,
        )

    def port(self, service, target):
        port = self("port", service, str(target), capture=True).strip()
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", port):
            raise RuntimeError(f"Unexpected published address for {service}")
        return f"http://{port}"

    def scalar(self, query):
        output = self(
            "exec",
            "-T",
            "research-postgres",
            "psql",
            "-X",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "groktocrawl",
            "-d",
            "groktocrawl",
            "-c",
            query,
            capture=True,
        )
        return int(output.strip())


class Browser:
    def __init__(self, origin, api_key=None):
        self.origin = origin
        self.key = api_key
        self.client = build_opener(
            ProxyHandler({}), RejectRedirect(), HTTPCookieProcessor(CookieJar())
        )

    def request(self, path, *, expected=200, method="GET", data=None, idem=None):
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError(
                "Rehearsal requests must stay at the published local origin"
            )
        headers = {}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        if method != "GET":
            headers["Origin"] = self.origin
        if data is not None:
            headers["Content-Type"] = "application/json"
        if idem:
            headers["Idempotency-Key"] = idem
        request = Request(
            self.origin + path,
            data=json.dumps(data).encode() if data is not None else None,
            headers=headers,
            method=method,
        )
        try:
            response = self.client.open(request, timeout=30)
        except HTTPError as exc:
            response = exc
        with response:
            if response.status != expected:
                raise RuntimeError(
                    f"{method} {path} returned {response.status}, expected {expected}"
                )
            return response.read()

    def json(self, path, **kwargs):
        return json.loads(self.request(path, **kwargs))


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def wait_for(check, ready, description, *, seconds=180):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if ready(value):
            return value
        time.sleep(1)
    raise RuntimeError(f"Rehearsal did not reach {description} in {seconds}s")


def complete(browser, prefix, key, *, profile=None):
    body = {"objective": QUESTION}
    if profile is not None:
        body["profile"] = profile
    run = browser.json(
        prefix + "/runs", expected=202, method="POST", data=body, idem=key
    )
    identity = run["run_id"]
    status = wait_for(
        lambda: browser.json(f"{prefix}/runs/{identity}"),
        lambda result: result["state"] in {"completed", "failed", "cancelled"},
        "a terminal research result",
    )
    if status["state"] != "completed":
        error = status.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        reason = (
            code if isinstance(code, str) and code in FAILURE_CODES else "unclassified"
        )
        raise RuntimeError(
            f"The isolated {profile or 'legacy'} research run reached "
            f"{status['state']} ({reason})"
        )
    return run


def legacy_check(compose, key):
    browser = Browser(compose.port("agent-svc", 8080), key)
    results = browser.json(
        "/v2/search", method="POST", data={"query": QUESTION, "limit": 1}
    )
    assert results["success"] and "portal-rehearsal.example" in json.dumps(results)
    return browser


def provider_counts(compose):
    return json.loads(
        compose(
            "exec",
            "-T",
            "upgrade-provider",
            "python",
            "-c",
            "import urllib.request; print(urllib.request.urlopen('http://localhost:8090/counts', timeout=3).read().decode())",
            capture=True,
            timeout=20,
        )
    )


def failure_diagnostics(compose, report):
    try:
        counts = provider_counts(compose)
        report["provider_requests_at_failure"] = {
            name: counts.get(name, 0)
            for name in PROVIDER_COUNTS
            if type(counts.get(name, 0)) is int
        }
    except (subprocess.SubprocessError, ValueError, OSError):
        report["provider_requests_at_failure"] = "unavailable"
    try:
        output = compose(
            "ps", "--all", "--format", "json", capture=True, timeout=20
        ).strip()
        rows = (
            json.loads(output)
            if output.startswith("[")
            else [json.loads(line) for line in output.splitlines()]
        )
        services = set(APPLICATIONS) | {
            "portal-sessions",
            "research-postgres",
            "upgrade-provider",
            "valkey",
        }
        report["services_at_failure"] = {
            row["Service"]: {
                "state": row["State"]
                if row.get("State")
                in {"created", "dead", "exited", "restarting", "running"}
                else "unknown",
                "health": row["Health"]
                if row.get("Health") in {"healthy", "starting", "unhealthy"}
                else "unknown",
                "exit_code": row["ExitCode"]
                if type(row.get("ExitCode")) is int
                else None,
            }
            for row in rows
            if row.get("Service") in services
        }
    except (subprocess.SubprocessError, ValueError, OSError):
        report["services_at_failure"] = "unavailable"


def seconds_since(start):
    return round(time.monotonic() - start, 3)


def rehearse(prior, candidate, key, report):
    report["phase"] = "prior"
    prior.up("valkey", "upgrade-provider")
    if PRIOR == "v1.2.2":
        prior.up("research-postgres", "portal-sessions")
    elif key:
        prior.up("research-postgres")
    prior.up(*APPLICATIONS)
    native = legacy_check(prior, key)
    prior_portal = Browser(prior.port("portal-svc", 8081))
    prior_portal.request("/")
    saved = None
    if PRIOR == "v1.2.2":
        prior_portal.request(PORTAL + "/session", method="POST")
        saved = complete(prior_portal, PORTAL, "old-ask", profile="ask")
        path = f"{PORTAL}/workspace/{saved['run_id']}"
        original = prior_portal.json(path)["presentation"]
        assert original["copy_markdown"]
    else:
        prior_portal.request(PORTAL + "/session", expected=404, method="POST")

    legacy = None
    if key:
        legacy = complete(native, NATIVE, "v121-operator-result")
        assert (
            prior.scalar("SELECT count(*) FROM research_staging.research_artifact_sets")
            >= 1
        )
    report["prior_legacy_search"] = True
    report["prior_database_populated"] = legacy is not None or saved is not None

    report["phase"] = "upgrade"
    started = time.monotonic()
    candidate.up("research-postgres", "portal-sessions")
    candidate.up(*APPLICATIONS)
    report["upgrade_startup_seconds"] = seconds_since(started)
    new_native = legacy_check(candidate, key)
    if saved:
        prior_portal.origin = candidate.port("portal-svc", 8081)
        assert prior_portal.json(path)["presentation"] == original
        report["prior_ask_verified"] = True
    if legacy:
        result = new_native.json(f"{NATIVE}/workspace/{legacy['run_id']}")
        assert result["state"] == "completed"

    with ExitStack() as resources:
        browsers = run_browser_journeys(resources, candidate, report)
        report["upgrade_verified_seconds"] = seconds_since(started)
        verify_recovery(prior, candidate, key, report, legacy, browsers)
    if saved:
        prior_portal.origin = candidate.port("portal-svc", 8081)
        assert prior_portal.json(path)["presentation"] == original
        report["prior_ask_recovered"] = True
    report["phase"] = "verified"


def run_browser_journeys(resources, candidate, report):
    from playwright.sync_api import sync_playwright

    from scripts.portal_upgrade_browser import ENGINES, exercise_portal, open_portal
    from scripts.portal_upgrade_provider import SOURCE

    report["phase"] = "browser_journeys"
    origin = candidate.port("portal-svc", 8081)
    source_host = urlsplit(SOURCE).hostname
    assert source_host
    report["browsers"] = {}
    browser_runs = {}
    playwright = resources.enter_context(sync_playwright())
    for engine in ENGINES:
        browser = getattr(playwright, engine).launch()
        resources.callback(browser.close)
        page = open_portal(browser.new_context(accept_downloads=True))
        evidence = report["browsers"][engine] = {}
        owned = exercise_portal(page, origin, QUESTION, source_host, evidence)
        evidence["phase"] = "saved"
        browser_runs[engine] = (page, owned)

    # The sessions come from independent real browser contexts.
    (first, first_runs), (other, other_runs) = browser_runs.values()
    for page, foreign in ((first, other_runs[0]), (other, first_runs[0])):
        foreign_workspace = f"{PORTAL}/workspace/{foreign.identity}"
        foreign_archive = f"{PORTAL}/exports/{foreign.export}/download"
        for path in (foreign_workspace, foreign_archive):
            assert (
                page.context.request.get(origin + path, max_redirects=0).status == 404
            )
        denied = page.evaluate(
            "path => fetch(path, {method: 'DELETE'}).then(response => response.status)",
            f"{PORTAL}/research/{foreign.research}",
        )
        assert denied == 404
        denied_export = page.evaluate(
            """id => fetch('/research/api/exports', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'Idempotency-Key': 'foreign-archive'},
                body: JSON.stringify({run_id: id, scope: 'whole_run', packaging: 'zip'})
            }).then(response => response.status)""",
            foreign.identity,
        )
        assert denied_export == 404

    unauth = Browser(candidate.port("agent-svc", 8080))
    unauth.request(f"{NATIVE}/exports/{first_runs[0].export}/download", expected=403)
    report["browser_owner_isolation"] = True
    report["research_artifact_sets"] = candidate.scalar(
        "SELECT count(*) FROM research_staging.research_artifact_sets"
    )
    report["portal_presentations"] = candidate.scalar(
        "SELECT count(*) FROM research_staging.portal_presentations"
    )
    assert report["portal_presentations"] == 3 * len(ENGINES) + int(
        report.get("prior_ask_verified", False)
    )
    return browser_runs


def verify_recovery(prior, candidate, key, report, legacy, browsers):
    from scripts.portal_upgrade_browser import verify_reopened

    report["phase"] = "restart"
    before = provider_counts(candidate)
    assert all(before[kind] >= 1 for kind in ("search", "capture", "model"))
    candidate("restart", "portal-sessions", "research-postgres")
    candidate.up("portal-sessions", "research-postgres")
    candidate("restart", *APPLICATIONS)
    candidate.up(*APPLICATIONS)
    origin = candidate.port("portal-svc", 8081)
    for engine, (page, owned) in browsers.items():
        verify_reopened(page, origin, owned)
        report["browsers"][engine]["restart_verified"] = True
    assert provider_counts(candidate) == before

    report["phase"] = "rollback"
    started = time.monotonic()
    prior.up(*APPLICATIONS)
    rolled_back = legacy_check(prior, key)
    if legacy:
        assert (
            rolled_back.json(f"{NATIVE}/workspace/{legacy['run_id']}")["state"]
            == "completed"
        )
    report["prior_images_rollback_seconds"] = seconds_since(started)
    # Keep the new authorities untouched and verify the compatible reader on recovery.
    report["phase"] = "forward_recovery"
    started = time.monotonic()
    candidate.up(*APPLICATIONS)
    origin = candidate.port("portal-svc", 8081)
    for engine, (page, owned) in browsers.items():
        verify_reopened(page, origin, owned)
        report["browsers"][engine]["forward_recovery_verified"] = True
    assert (
        candidate.scalar("SELECT count(*) FROM research_staging.portal_presentations")
        == report["portal_presentations"]
    )
    assert (
        candidate.scalar("SELECT count(*) FROM research_staging.research_artifact_sets")
        == report["research_artifact_sets"]
    )
    after = provider_counts(candidate)
    assert after["model"] == before["model"] and after["capture"] == before["capture"]
    report["forward_recovery_seconds"] = seconds_since(started)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario", choices=("stock", "populated", "retained"), required=True
    )
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--candidate-indexes", type=Path)
    args = parser.parse_args()
    global PRIOR
    PRIOR = "v1.2.2" if args.scenario == "retained" else "v1.2.1"
    project = f"portal-upgrade-{secrets.token_hex(6)}"
    # Do not inherit deployment .env, feature overrides, daemon context or providers.
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}

    def docker(*command, **kwargs):
        return run("docker", "--context", "default", *command, env=env, **kwargs)

    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    report = {"scenario": args.scenario, "passed": False, "phase": "setup"}
    try:
        with tempfile.TemporaryDirectory(prefix=project + "-") as scratch:
            base = Path(scratch)
            password = key_file = None
            if args.scenario == "populated":
                password = base / "postgres-password"
                key_file = base / "api-key"
                for path in (password, key_file):
                    path.write_text(secrets.token_hex(32))
                    path.chmod(0o600)
            previous, selected = image_set(project, args.candidate_indexes, docker)
            prior = Compose(
                project,
                prepare_stage(
                    base, previous, prior=True, password=password, key_file=key_file
                ),
                docker,
            )
            candidate = Compose(
                project,
                prepare_stage(
                    base, selected, prior=False, password=password, key_file=key_file
                ),
                docker,
            )
            prior("--profile", "durable-research", "config", "--quiet")
            candidate("config", "--quiet")
            report["prior_images"] = previous
            if args.candidate_indexes is None:
                candidate("build", *APPLICATIONS)
            else:
                candidate("pull", *APPLICATIONS)
            report["candidate_images"] = {
                name: {
                    "reference": reference,
                    "id": docker(
                        "image",
                        "inspect",
                        "--format",
                        "{{.Id}}",
                        reference,
                        capture=True,
                    ).strip(),
                }
                for name, reference in selected.items()
            }
            try:
                rehearse(
                    prior, candidate, key_file.read_text() if key_file else None, report
                )
            except Exception:
                failure_diagnostics(candidate, report)
                raise
            finally:
                candidate("down", "--volumes", "--remove-orphans", "--timeout", "30")
            report["passed"] = True
    finally:
        args.evidence.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
