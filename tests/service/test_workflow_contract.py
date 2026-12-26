"""Contract checks for sanitized LLM fixture CI evidence."""

import json
import os
import re
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest
import yaml


def test_docker_workflow_captures_and_uploads_sanitized_fixture_diagnostics():
    workflow = (Path(__file__).parents[2] / ".github/workflows/docker.yml").read_text()
    assert "Capture sanitized LLM fixture diagnostics" in workflow
    assert "llm-fixture-diagnostics.json" in workflow
    assert "Upload LLM fixture diagnostics" in workflow
    assert '"prompt"' not in workflow
    assert '"context"' not in workflow


@pytest.mark.parametrize("workflow_name", ["docker.yml", "runtime.yml"])
def test_merge_group_classifies_the_exact_candidate(workflow_name, tmp_path):
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load((root / ".github/workflows" / workflow_name).read_text())
    jobs = workflow["jobs"]
    if workflow_name == "docker.yml":
        triggers = workflow.get("on", workflow.get(True))
        assert triggers["merge_group"] == {
            "types": ["checks_requested"],
            "branches": ["main"],
        }
        assert jobs["build-and-push"]["if"] == "github.event_name == 'push'"
        assert jobs["portal-upgrade"]["with"]["published_candidate"] == (
            "${{ github.event_name == 'push' }}"
        )

    classify = next(s for s in jobs["changes"]["steps"] if s.get("id") == "classify")
    assert classify["env"]["MERGE_GROUP_BASE_SHA"] == (
        "${{ github.event.merge_group.base_sha }}"
    )
    assert classify["env"]["MERGE_GROUP_HEAD_SHA"] == (
        "${{ github.event.merge_group.head_sha }}"
    )

    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    commits = (
        ("README.md", "base"),
        ("uv.lock", "runtime dependency"),
        ("docs/change.md", "last PR is docs-only"),
    )
    history = "".join(
        f"commit refs/heads/main\n"
        f"committer Fixture <fixture@example.invalid> {i} +0000\n"
        f"data 0\nM 100644 inline {path}\n"
        f"data {len(body)}\n{body}\n\n"
        for i, (path, body) in enumerate(commits, 1)
    )
    subprocess.run(
        ["git", "fast-import", "--quiet"],
        cwd=tmp_path,
        input=history,
        text=True,
        check=True,
    )
    head, previous, base = subprocess.check_output(
        ["git", "rev-list", "HEAD"], cwd=tmp_path, text=True
    ).splitlines()
    (tmp_path / "scripts").symlink_to(root / "scripts", target_is_directory=True)
    output = tmp_path / "github-output"

    def run(candidate_base, candidate_head, github_sha):
        output.write_text("")
        return subprocess.run(
            [
                "bash",
                "-eo",
                "pipefail",
                "-c",
                re.sub(r"\$\{\{ .*? \}\}", "merge_group", classify["run"]),
            ],
            cwd=tmp_path,
            env={
                **os.environ,
                "EVENT_NAME": "merge_group",
                "GITHUB_EVENT_NAME": "merge_group",
                "GITHUB_OUTPUT": str(output),
                "GITHUB_SHA": github_sha,
                "MERGE_GROUP_BASE_SHA": candidate_base,
                "MERGE_GROUP_HEAD_SHA": candidate_head,
            },
            capture_output=True,
            text=True,
            check=False,
        )

    result = run(base, head, head)
    assert result.returncode == 0, result.stderr
    assert 'changed_paths_json=["docs/change.md", "uv.lock"]' in output.read_text()
    assert "requires_full_runtime=true" in output.read_text()
    assert "requires_twin_contracts=true" in output.read_text()

    result = run(previous, head, head)
    assert result.returncode == 0, result.stderr
    assert 'changed_paths_json=["docs/change.md"]' in output.read_text()
    assert "requires_full_runtime=false" in output.read_text()

    for invalid in (
        ("", head, head),
        (base, "", head),
        (base, previous, head),
        (base, previous, previous),
        (head, head, head),
    ):
        result = run(*invalid)
        assert result.returncode != 0
        assert "Invalid merge group base, candidate, or checkout" in result.stderr
        assert output.read_text() == ""


def test_hosted_twin_lane_is_bounded_hermetic_and_secret_free():
    workflow = (Path(__file__).parents[2] / ".github/workflows/docker.yml").read_text()
    hosted = workflow.split("  twin-contracts:\n", 1)[1].split(
        "\n  build-and-push:", 1
    )[0]
    assert "runs-on: ubuntu-latest" in hosted
    assert "timeout-minutes: 5" in hosted
    assert "permissions:\n      contents: read" in hosted
    assert "HTTP_PROXY: http://127.0.0.1:9" in hosted
    assert "NO_PROXY: localhost,127.0.0.1,::1" in hosted
    assert "${{ secrets." not in hosted
    assert "actions/upload-artifact" in hosted
    assert "twin-evidence.json" in hosted
    assert "scenario" in hosted and "parity" in hosted


def test_runtime_gate_depends_on_hosted_twin_without_renaming_required_check():
    workflow = (Path(__file__).parents[2] / ".github/workflows/docker.yml").read_text()
    runtime = workflow.split("  runtime-gate:\n", 1)[1]
    assert "name: Runtime Gate" in runtime
    assert (
        "needs: [changes, twin-contracts, integration-tests, research-runtime, portal-acceptance, portal-upgrade]"
        in runtime
    )
    assert "Fail when required twin validation fails" in runtime


def test_calibration_is_trusted_only_and_does_not_rewrite_fixtures():
    workflow = (
        Path(__file__).parents[2] / ".github/workflows/live-calibration.yml"
    ).read_text()
    assert "schedule:" in workflow
    assert "workflow_dispatch:" in workflow
    assert "pull_request" not in workflow
    assert "pull_request_target" not in workflow
    assert "github.repository == 'groktopus/groktocrawl'" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "persist-credentials: false" in workflow
    assert "environment: live-calibration" in workflow
    assert "git diff --exit-code -- llm-svc slopsearx-fixture provenance" in workflow
    assert "BRAVE_API_KEY" in workflow and "LLM_API_KEY" in workflow


@pytest.mark.parametrize("service", ["scraper-svc", "browser-svc"])
def test_images_install_node_runtime_dependency_before_playwright(service):
    dockerfile = (Path(__file__).parents[2] / service / "Dockerfile").read_text()
    # Playwright's bundled Node needs libatomic before even install-deps can run.
    commands = dockerfile.replace("\\\n", " ").splitlines()
    install_atomic = next(
        (
            index
            for index, command in enumerate(commands)
            if command.startswith("RUN ")
            and "apt-get install" in command
            and "libatomic1" in command.split()
        ),
        None,
    )
    assert install_atomic is not None
    playwright_commands = [
        index
        for index, command in enumerate(commands)
        if command.startswith("RUN ") and "python -m playwright" in command
    ]
    assert playwright_commands
    assert all(install_atomic < index for index in playwright_commands)


def test_required_twin_images_are_immutable():
    root = Path(__file__).parents[2]
    compose = (root / "docker-compose.yml").read_text()
    assert (
        compose.count(
            "ghcr.io/magnus919/slopsearx@sha256:0f89531014aa9692a555a8549d63f5e38a1f3d6fc56b6512f1af394574ba9c30"
        )
        == 2
    )
    assert "slopsearx:latest" not in compose
    for dockerfile in (
        root / "llm-svc/Dockerfile",
        root / "slopsearx-fixture/Dockerfile",
    ):
        assert (
            "python:3.13-slim@sha256:ffb752e139c0a19692a43af8d8523b274222dd68eebad5d583b45c2201c6e30a"
            in dockerfile.read_text()
        )


def test_workflows_have_structured_trusted_and_hosted_contracts():
    root = Path(__file__).parents[2]
    live = yaml.safe_load((root / ".github/workflows/live-calibration.yml").read_text())
    docker = yaml.safe_load((root / ".github/workflows/docker.yml").read_text())
    assert set(live["jobs"]) == {"calibrate"}
    assert live["jobs"]["calibrate"]["timeout-minutes"] == 10
    triggers = live.get("on", live.get(True))
    assert "schedule" in triggers and "workflow_dispatch" in triggers
    assert "pull_request" not in triggers
    assert live["jobs"]["calibrate"]["if"] == (
        "github.repository == 'groktopus/groktocrawl' && github.ref == 'refs/heads/main'"
    )
    assert docker["jobs"]["twin-contracts"]["runs-on"] == "ubuntu-latest"
    integration = docker["jobs"]["integration-tests"]
    assert integration["runs-on"] == "ubuntu-latest"
    steps = {step["name"]: step for step in integration["steps"] if "name" in step}
    mirror_step = "Configure hosted-runner Docker Hub cache"
    assert (
        steps[mirror_step]["run"] == "python3 scripts/configure_ci_dockerhub_mirror.py"
    )
    assert "if" not in steps[mirror_step]
    assert list(steps).index(mirror_step) < list(steps).index(
        "Pull freshly published service images"
    )
    assert integration["concurrency"] == {
        "group": "groktocrawl-integration-${{ github.event_name == 'merge_group' && github.ref || github.repository }}",
        "cancel-in-progress": False,
        "queue": "max",
    }
    assert "secrets." not in repr(docker["jobs"]["twin-contracts"])
    twin_run = repr(docker["jobs"]["twin-contracts"])
    assert (
        "setup-uv" in twin_run
        and "uv sync --locked --no-dev --group fast-tests" in twin_run
    )
    assert "twin-out" in twin_run and "junitxml" in twin_run


def test_mainline_ci_routes_the_real_agent_and_direct_search_clients_to_fixture():
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/docker.yml").read_text())
    steps = {
        step.get("name"): step.get("run", "")
        for step in workflow["jobs"]["integration-tests"]["steps"]
    }
    setup = steps["Set up .env"]
    assert 'echo "SEARXNG_URL=http://slopsearx-fixture:8080" >> .env' in setup
    integration = steps["Run integration tests"]
    assert "SEARCH_BASE_URL=http://slopsearx-fixture:8080" in integration
    assert "SEARCH_BASE_URL=http://slopsearx:8080" not in integration
    probe = steps["Verify LLM fixture contract and agent routing"]
    assert (
        "assert os.environ['SEARXNG_URL'] == 'http://slopsearx-fixture:8080'" in probe
    )
    assert "http://agent-svc:8080/v2/search" in probe
    assert "result['url'].startswith('http://test-site:8000/')" in probe
    assert "payload['success'] and results" in probe
    # These inputs configure test clients and the agent without changing either
    # SlopSearX service's production contract.
    assert (
        "docker compose --profile indexing --profile durable-research up -d"
        in steps["Start the Docker stack"]
    )


def test_published_service_images_target_amd64_and_arm64():
    root = Path(__file__).parents[2]
    docker = yaml.safe_load((root / ".github/workflows/docker.yml").read_text())
    build_steps = docker["jobs"]["build-and-push"]["steps"]
    build_step = next(
        step
        for step in build_steps
        if step.get("uses", "").startswith("docker/build-push-action@")
    )

    assert build_step["with"]["platforms"] == "linux/amd64,linux/arm64"


@pytest.mark.parametrize("filename", ["docker.yml", "runtime.yml"])
def test_runtime_container_tests_use_hash_locked_fast_test_requirements(filename):
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load((root / ".github/workflows" / filename).read_text())
    runtime = workflow["jobs"]["integration-tests"]
    steps = {step.get("name"): step.get("run", "") for step in runtime["steps"]}
    for name in ("Install critical test dependencies", "Run integration tests"):
        command = steps[name]
        assert "bash scripts/install-runtime-test-deps.sh" in command
        assert "pip install" not in command

    helper = (root / "scripts/install-runtime-test-deps.sh").read_text()
    assert "--locked --only-group fast-tests" in helper
    assert "exclude+=(--no-emit-package" in helper
    assert 'if grep -Eq "^[[:alnum:]]" "$tmp/additions.txt"; then' in helper
    assert "pip install --require-hashes --no-deps" in helper
    assert "python3 -m pip check" in helper
    assert "from fastapi import FastAPI" in helper
    assert "test dependency installation changed runtime versions" in helper

    groups = tomllib.loads((root / "pyproject.toml").read_text())["dependency-groups"]
    fast_tests = groups["fast-tests"]
    assert any(item.startswith("curl_cffi") for item in fast_tests)
    assert any(item.startswith("pytest-timeout>=2") for item in fast_tests)
    lock = (root / "uv.lock").read_text()
    assert 'name = "pytest-timeout"' in lock


@pytest.mark.parametrize("filename", ["docker.yml", "runtime.yml"])
def test_container_test_staging_includes_service_contract_inputs(filename):
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load((root / ".github/workflows" / filename).read_text())
    steps = workflow["jobs"]["integration-tests"]["steps"]
    staging = next(
        step["run"]
        for step in steps
        if step.get("name") == "Copy test files and source directories"
    )
    for fixture in (
        ".env.sample",
        "groktocrawl",
        "docker-compose.ci.yml",
        "compose.experimental-candidate.yml",
        "compose.protected-flare-ci.yml",
        "compose.protected-capture-ci.yml",
        "compose.protected-capture-lab.yml",
    ):
        assert f'docker cp {fixture} "$svc":/app/{fixture}' in staging
    assert 'docker cp .github/workflows/. "$svc":/app/.github/workflows/' in staging
    assert (
        "for script in ci_fork_pr_guard.py enforce-branch-protection.py reconcile-jobs.py; do"
        in staging
    )
    assert 'docker cp "scripts/$script" "$svc:/app/scripts/$script"' in staging
    assert 'docker cp agent-svc/agent/. "$svc":/app/agent/' in staging
    assert "docker cp pyproject.toml" not in staging


def test_docker_runtime_uses_isolated_agent_images_and_restarts_after_source_copy():
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/docker.yml").read_text())
    steps = workflow["jobs"]["integration-tests"]["steps"]
    names = [step.get("name") for step in steps]
    isolate = next(
        step["run"]
        for step in steps
        if step.get("name") == "Isolate agent CI image tags"
    )
    verify = next(
        step["run"]
        for step in steps
        if step.get("name") == "Verify running agent image identity"
    )
    restart = next(
        step["run"]
        for step in steps
        if step.get("name") == "Restart agent after source refresh"
    )

    assert "groktocrawl-ci/agent:${run_tag}" in isolate
    assert "groktocrawl-ci/agent-fixture:${run_tag}" in isolate
    assert "docker image tag ghcr.io/groktopus/groktocrawl-agent" in isolate
    assert "GITHUB_EVENT_NAME" in isolate and "GITHUB_REF" in isolate
    assert "AFFECTED_SERVICES" in isolate
    assert "slopsearx" not in isolate.lower()
    assert "mcp-svc:\n    ports: !reset []" in isolate
    assert "docker inspect --format '{{.Image}}'" in verify
    assert "docker image inspect --format '{{.Id}}'" in verify
    assert "docker compose restart agent-svc" in restart
    assert "localhost:{os.environ['AGENT_PORT']}/health" in restart
    assert names.index("Pull freshly published service images") < names.index(
        "Isolate agent CI image tags"
    )
    assert names.index("Isolate agent CI image tags") < names.index(
        "Build service images for pull requests"
    )
    assert (
        names.index("Start the Docker stack")
        < names.index("Verify running agent image identity")
        < names.index("Start test fixtures")
    )
    assert (
        names.index("Copy test files and source directories")
        < names.index("Restart agent after source refresh")
        < names.index("Install critical test dependencies")
    )
    teardown = next(
        step["run"] for step in steps if step.get("name") == "Tear down stack"
    )
    assert 'docker image rm "groktocrawl-ci/agent:${run_tag}"' in teardown
    assert '"groktocrawl-ci/agent-fixture:${run_tag}"' in teardown
    assert "--rmi local" in teardown
    cleanup = "Reclaim unused GroktoCrawl service images"
    assert names.index(cleanup) > names.index("Tear down stack")
    cleanup_step = next(step for step in steps if step.get("name") == cleanup)
    assert cleanup_step["if"] == "always()"
    assert cleanup_step["run"] == "bash scripts/cleanup-ci-images.sh"
    teardown_profiles = set(re.findall(r"--profile ([a-z-]+)", teardown))
    started_profiles = set()
    for name in ("Start the Docker stack", "Start test fixtures"):
        start = next(step["run"] for step in steps if step.get("name") == name)
        started_profiles.update(re.findall(r"--profile ([a-z-]+)", start))
    assert started_profiles == {"fixture", "indexing", "durable-research"}
    assert started_profiles <= teardown_profiles

    # The shared Hugging Face cache is external, so `down --volumes` may clean
    # this run's project volumes without deleting the cross-run model cache.
    compose = yaml.safe_load((root / "docker-compose.yml").read_text())
    assert compose["volumes"]["hf-cache"]["external"] is True


def test_ci_jobs_use_hosted_runners_and_explicit_token_permissions():
    workflows = Path(__file__).parents[2] / ".github/workflows"
    for path in workflows.glob("*.y*ml"):
        workflow = yaml.safe_load(path.read_text())
        for name, job in workflow["jobs"].items():
            context = (path.name, name)
            permissions = job.get("permissions", workflow.get("permissions"))
            assert isinstance(permissions, dict), context
            if "uses" not in job:
                assert job["runs-on"] == "ubuntu-latest", context


def test_github_actions_use_immutable_refs():
    github_dir = Path(__file__).parents[2] / ".github"
    for path in github_dir.rglob("*.y*ml"):
        for ref in re.findall(
            r"^\s*(?:- )?uses:\s*([^\s#]+)", path.read_text(), re.MULTILINE
        ):
            if ref.startswith("./") or ref.startswith("docker://"):
                continue
            assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", ref), (path.name, ref)


def test_answer_evals_workflow_is_advisory_and_not_pr_gated():
    root = Path(__file__).parents[2]
    workflow = (root / ".github/workflows/answer-evals.yml").read_text()
    parsed = yaml.safe_load(workflow)
    assert "schedule" in parsed.get("on", parsed.get(True))
    assert "workflow_dispatch" in parsed.get("on", parsed.get(True))
    assert "pull_request" not in workflow
    assert "pull_request_target" not in workflow
    assert parsed["jobs"]["answer-evals"]["runs-on"] == "ubuntu-latest"
    assert parsed["jobs"]["answer-evals"]["if"] == (
        "github.repository == 'groktopus/groktocrawl' && github.ref == 'refs/heads/main'"
    )
    assert "timeout-minutes: 30" in workflow
    assert "--selection broad" in workflow
    assert '--http-smoke "${AGENT_FIXTURE_BASE_URL}"' in workflow
    assert "scripts/run_answer_evals.py" in workflow
    assert "Upload eval provenance artifact" in workflow
    assert "actions/upload-artifact" in workflow
    assert "if: always()" in workflow
    assert "Tear down eval fixture stack" in workflow
    assert (
        "docker compose --profile fixture down --volumes --remove-orphans" in workflow
    )
    # The eval is advisory — it must not be wired as a required PR check.
    assert "required" not in parsed
    docker = (root / ".github/workflows/docker.yml").read_text()
    assert "answer-evals.yml" not in docker
    runtime_gate = docker.split("name: Runtime Gate", 1)[1]
    assert "answer-evals" not in runtime_gate
    assert (
        "needs: [changes, twin-contracts, integration-tests, research-runtime, portal-acceptance, portal-upgrade]"
        in runtime_gate
    )


def test_answer_evals_isolates_project_images_ports_and_teardown():
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/answer-evals.yml").read_text())
    job = workflow["jobs"]["answer-evals"]
    assert job["env"]["COMPOSE_PROJECT_NAME"] == (
        "groktocrawl-answer-evals-${{ github.run_id }}-${{ github.run_attempt }}"
    )
    assert job["env"]["COMPOSE_FILE"] == ("docker-compose.yml:compose.answer-evals.yml")
    steps = {step.get("name"): step for step in job["steps"]}
    names = list(steps)
    start = steps["Build and start fixture stack"]["run"]
    teardown = steps["Tear down eval fixture stack"]
    assert set(re.findall(r"--profile ([a-z-]+)", start)) <= set(
        re.findall(r"--profile ([a-z-]+)", teardown["run"])
    )
    assert teardown["if"] == "always()"
    assert "|| true" not in teardown["run"]
    assert "--volumes" in teardown["run"]
    assert "--rmi local" in teardown["run"]
    assert "Force-remove stale project containers" not in steps
    assert not re.search(r"docker (?:system|container|volume|image) prune", repr(job))
    assert (
        names.index("Build and start fixture stack")
        < names.index("Discover fixture endpoints")
        < names.index("Wait for fixture stack")
    )
    for name in (
        "AGENT_FIXTURE_BASE_URL",
        "LLM_FIXTURE_BASE_URL",
        "SEARCH_FIXTURE_BASE_URL",
    ):
        assert f'os.environ["{name}"]' in steps["Wait for fixture stack"]["run"]
    assert (
        "${AGENT_FIXTURE_BASE_URL}"
        in steps["Run broad answer/research eval (in-process) + HTTP smoke"]["run"]
    )

    # Inspect tags as well as values: an ordinary list merge retains fixed ports.
    compose = yaml.compose((root / "compose.answer-evals.yml").read_text())
    services = {key.value: value for key, value in compose.value}["services"]
    services = {
        key.value: {k.value: v for k, v in value.value} for key, value in services.value
    }
    for name in ("scraper-svc", "agent-svc-fixture"):
        assert services[name]["image"].tag == "!reset"
        assert services[name]["image"].value == "null"
    for name in ("scraper-svc", "test-site"):
        assert services[name]["ports"].tag == "!reset"
        assert services[name]["ports"].value == []
    for name, port in (
        ("llm-svc", "8011"),
        ("slopsearx-fixture", "8080"),
        ("agent-svc-fixture", "8080"),
    ):
        ports = services[name]["ports"]
        assert ports.tag == "!override"
        assert len(ports.value) == 1
        config = {key.value: value.value for key, value in ports.value[0].value}
        assert config == {"target": port, "host_ip": "127.0.0.1"}


@pytest.mark.parametrize(
    "failure", ["", "foreign-host", "missing-port", "command-error"]
)
def test_answer_evals_discovers_only_valid_loopback_endpoints(tmp_path, failure):
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/answer-evals.yml").read_text())
    discover = next(
        step["run"]
        for step in workflow["jobs"]["answer-evals"]["steps"]
        if step.get("name") == "Discover fixture endpoints"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "assert sys.argv[1:3] == ['compose', 'port']\n"
        "ports = {'agent-svc-fixture': ('8080', 49101), 'llm-svc': ('8011', 49102), "
        "'slopsearx-fixture': ('8080', 49103)}\n"
        "expected, port = ports[sys.argv[3]]\n"
        "assert sys.argv[4] == expected\n"
        "failure = os.environ['DISCOVERY_FAILURE'] if sys.argv[3] == 'slopsearx-fixture' else ''\n"
        "if failure == 'command-error': sys.exit(1)\n"
        "print('0.0.0.0:49103' if failure == 'foreign-host' else "
        "'127.0.0.1' if failure == 'missing-port' else f'127.0.0.1:{port}')\n"
    )
    docker.chmod(0o755)
    env_file = tmp_path / "github-env"
    env_file.write_text("EXISTING=value\n")
    result = subprocess.run(
        ["bash", "-e", "-c", discover],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GITHUB_ENV": str(env_file),
            "DISCOVERY_FAILURE": failure,
        },
        capture_output=True,
        text=True,
    )
    if failure:
        assert result.returncode != 0
        assert env_file.read_text() == "EXISTING=value\n"
    else:
        assert result.returncode == 0, result.stderr
        assert env_file.read_text().splitlines() == [
            "EXISTING=value",
            "AGENT_FIXTURE_BASE_URL=http://127.0.0.1:49101",
            "LLM_FIXTURE_BASE_URL=http://127.0.0.1:49102",
            "SEARCH_FIXTURE_BASE_URL=http://127.0.0.1:49103",
        ]


def test_compose_run_id_and_failure_provenance_are_unambiguous():
    root = Path(__file__).parents[2]
    compose = (root / "docker-compose.yml").read_text()
    workflow = (root / ".github/workflows/docker.yml").read_text()
    docker = yaml.safe_load(workflow)
    runtime_workflow = (root / ".github/workflows/runtime.yml").read_text()
    twin_head = (
        "TWIN_EVENT_HEAD_SHA: ${{ github.event.merge_group.head_sha || "
        "github.event.pull_request.head.sha || github.sha }}"
    )
    twin_base = (
        "TWIN_BASE_SHA: ${{ github.event.merge_group.base_sha || "
        "github.event.pull_request.base.sha || github.event.before }}"
    )
    for source in (workflow, runtime_workflow):
        assert source.count("TWIN_EVENT_KIND: ${{ github.event_name }}") == 2
        assert source.count(twin_head) == source.count(twin_base) == 2
    assert "${LLM_BASE_URL:-http://llm-svc:8011/v1?run_id=${" not in compose
    assert "LLM_BASE_URL=${LLM_BASE_URL:-http://llm-svc:8011/v1}" in compose
    assert "TWIN_RUN_ID=${TWIN_RUN_ID:-local}" in compose
    assert "LLM_BASE_URL=http://llm-svc:8011/v1?run_id=${TWIN_RUN_ID:-local}" in compose
    assert "LLM_BASE_URL=http://llm-svc:8011/v1?run_id=${TWIN_RUN_ID:-}" not in compose
    compose_evidence = workflow.split(
        "- name: Write Compose twin evidence manifest", 1
    )[1]
    assert (
        "TWIN_FAILURE_SOURCE: ${{ job.status == 'success' && 'none' || 'implementation' }}"
        in compose_evidence
    )
    assert "TWIN_TEST_OUTCOME: ${{ job.status }}" in compose_evidence
    assert "uv run --no-sync python scripts/twin_provenance.py" in compose_evidence
    assert twin_base in compose_evidence
    assert "TWIN_EVENT_KIND: ${{ github.event_name }}" in compose_evidence
    assert twin_head in compose_evidence
    assert "TWIN_BUILT_FROM_CHECKOUT: >-" in compose_evidence
    assert "github.ref != 'refs/heads/main'" in compose_evidence
    assert "needs.changes.outputs.affected_services == 'all'" in compose_evidence
    assert "' agent-svc '" in compose_evidence
    assert "test-site,tier3-fixture,agent-svc' ||" in compose_evidence
    assert "tests/integration/test_twin_failure_injection.py" in compose_evidence
    assert "tests/service/test_twin_failure_injection.py" not in compose_evidence
    for host_only in (
        "tests/service/test_twin_contract.py",
        "tests/service/test_twin_network_isolation.py",
        "tests/service/test_workflow_contract.py",
    ):
        assert f"--ignore=/app/{host_only}" in workflow
        assert host_only in compose_evidence
        assert host_only in repr(docker["jobs"]["twin-contracts"])
    answer_eval = "tests/service/test_answer_evals.py"
    assert f"--ignore=/app/{answer_eval}" in workflow
    assert answer_eval in compose_evidence
    assert "scripts/run_answer_evals.py --selection narrow" in workflow


def test_droid_action_sanitizer_removes_debug_uploads_and_fails_closed(tmp_path):
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/droid-review.yml").read_text())
    triggers = workflow.get("on", workflow.get(True))
    assert "synchronize" in triggers["pull_request"]["types"]
    job = workflow["jobs"]["droid-review"]
    checkout = next(
        step
        for step in job["steps"]
        if step.get("name") == "Checkout pinned Droid action"
    )
    assert checkout["with"]["path"] == ".github/actions/droid-action"
    action_ref = checkout["with"]["ref"]
    action_step = next(
        step for step in job["steps"] if step.get("name") == "Run Droid Auto Review"
    )
    assert job["timeout-minutes"] == 30
    assert action_step["with"]["automatic_review"] is True
    assert (
        action_step["with"]["automatic_security_review"]
        == "${{ needs.assess-depth.outputs.security }}"
    )
    assert action_step["with"]["review_candidates_max_turns"] == "240"
    assert action_step["env"]["NOUS_API_KEY"] == "${{ secrets.NOUS_API_KEY }}"
    assert action_step["with"]["github_token"] == "${{ github.token }}"
    assert "id-token" not in job["permissions"]
    assert job["permissions"]["contents"] == "read"
    assert "NOUS_API_KEY" not in job.get("env", {})
    cleanup = next(
        step for step in job["steps"] if step.get("name") == "Remove Droid runner state"
    )
    assert cleanup["if"] == "always()"
    assert ".github/actions/droid-action" not in cleanup["run"]
    sanitizer = next(
        step
        for step in job["steps"]
        if step.get("name") == "Disable credential-bearing Droid debug artifacts"
    )
    match = re.search(r"python3 - .*<<'PY'\n(.*?)\nPY\n", sanitizer["run"], re.DOTALL)
    assert match is not None
    sanitizer_code = textwrap.dedent(match.group(1))

    action_dir = tmp_path / "droid-action"
    action_dir.mkdir()
    action_file = action_dir / "action.yml"
    original = """\
        name: Droid
        runs:
          using: composite
          steps:
            - name: Prepare validator
              run: prepare-validator
              env:
                GITHUB_TOKEN: ${{ steps.prepare.outputs.github_token }}
            - name: Run Droid Exec (validator)
              run: run-model
            - name: Post review
              run: publish
            - name: Update comment with job link
              run: update
            - name: Collect .factory debug files
              run: collect
            - name: Upload debug artifacts
              uses: actions/upload-artifact@v4
              with:
                retention-days: 7
        """
    original = textwrap.dedent(original)
    action_file.write_text(original)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_git = fake_bin / "git"
    fake_git.write_text("#!/bin/sh\nprintf '%s\\n' \"$DROID_ACTION_TEST_REV\"\n")
    fake_git.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

    env["DROID_ACTION_TEST_REV"] = "wrong-revision"
    mismatch = subprocess.run(
        [sys.executable, "-c", sanitizer_code, str(action_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert mismatch.returncode != 0
    assert action_file.read_text() == original

    env["DROID_ACTION_TEST_REV"] = action_ref
    changed_source = original.replace("Upload debug artifacts", "Upload diagnostics")
    action_file.write_text(changed_source)
    drift = subprocess.run(
        [sys.executable, "-c", sanitizer_code, str(action_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert drift.returncode != 0
    assert action_file.read_text() == changed_source

    env["DROID_ACTION_TEST_REV"] = action_ref
    action_file.write_text(original)
    sanitized = subprocess.run(
        [sys.executable, "-c", sanitizer_code, str(action_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert sanitized.returncode == 0, sanitized.stderr
    result = action_file.read_text()
    assert "name: Post review" in result
    assert "name: Update comment with job link" in result
    assert "Collect .factory debug files" not in result
    assert "Upload debug artifacts" not in result
    steps = yaml.safe_load(result)["runs"]["steps"]
    prepare = next(step for step in steps if step["name"] == "Prepare validator")
    validator = next(
        step for step in steps if step["name"] == "Run Droid Exec (validator)"
    )
    assert prepare["env"]["OVERRIDE_GITHUB_TOKEN"] == prepare["env"]["GITHUB_TOKEN"]
    assert not validator.get("env")
    assert "actions/upload-artifact" not in result


def test_research_runtime_is_required_by_the_mainline_gate():
    root = Path(__file__).parents[2]
    docker = yaml.safe_load((root / ".github/workflows/docker.yml").read_text())
    runtime = yaml.safe_load((root / ".github/workflows/runtime.yml").read_text())
    assert (
        docker["jobs"]["research-runtime"]["uses"] == "./.github/workflows/runtime.yml"
    )
    assert "research-runtime" in docker["jobs"]["runtime-gate"]["needs"]
    assert runtime["jobs"]["runtime-gate"]["name"] == "Research Runtime Gate"
    assert set(runtime["jobs"]["runtime-gate"]["needs"]) >= {
        "research-storage",
        "protected-browser-profile",
        "protected-flare-profile",
        "protected-capture-composition",
    }


def test_published_agent_health_revision_is_baked_into_image():
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/docker.yml").read_text())
    build = next(
        step
        for step in workflow["jobs"]["build-and-push"]["steps"]
        if step.get("uses", "").startswith("docker/build-push-action@")
    )
    assert "GROKTOCRAWL_REVISION=${{ github.sha }}" in build["with"]["build-args"]
    dockerfile = (root / "agent-svc/Dockerfile").read_text()
    assert "ENV GROKTOCRAWL_REVISION=${GROKTOCRAWL_REVISION}" in dockerfile
    compose = yaml.safe_load((root / "docker-compose.yml").read_text())
    assert not any(
        value.startswith("GROKTOCRAWL_REVISION=")
        for value in compose["services"]["agent-svc"]["environment"]
    )


def test_called_runtime_artifacts_do_not_collide_with_parent_workflow():
    root = Path(__file__).parents[2] / ".github/workflows"
    artifact_sets = []
    for filename in ("docker.yml", "runtime.yml"):
        workflow = yaml.safe_load((root / filename).read_text())
        names = [
            step["with"]["name"]
            for job in workflow["jobs"].values()
            for step in job.get("steps", [])
            if "upload-artifact" in step.get("uses", "")
        ]
        assert len(names) == len(set(names))
        artifact_sets.append(set(names))
    assert not artifact_sets[0] & artifact_sets[1]


def test_image_publication_preserves_untagged_multiarch_child_manifests():
    workflow = yaml.safe_load(
        (Path(__file__).parents[2] / ".github/workflows/docker.yml").read_text()
    )
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            # GHCR exposes platform and attestation manifests as untagged versions.
            # A generic untagged-version cleanup destroys live index dependencies.
            assert "prune untagged" not in step.get("name", "").lower()
            action = step.get("uses", "").lower()
            assert "delete-package-versions" not in action
            assert "container-retention-policy" not in action
            command = step.get("run", "")
            if "/packages/container/" in command:
                assert not re.search(r"(?:--method|-X)\s+DELETE\b", command)


def test_full_integration_steps_allow_report_headroom_without_relaxing_test_timeouts():
    root = Path(__file__).parents[2]
    for filename in ("docker.yml", "runtime.yml"):
        workflow = yaml.safe_load((root / ".github/workflows" / filename).read_text())
        job = workflow["jobs"]["integration-tests"]
        step = next(s for s in job["steps"] if s.get("name") == "Run integration tests")
        # 45 minutes leaves headroom for QA/report collection and host contention;
        # the pytest per-test ceiling below must stay at 120s regardless.
        assert step["timeout-minutes"] == 45
        assert "--timeout=120" in step["run"]
        assert 'docker cp "$svc:/app/coverage/." coverage/' in step["run"]
        assert 'exit "$pytest_status"' in step["run"]
        if filename == "runtime.yml":
            assert job["timeout-minutes"] == 60


def test_image_cleanup_only_removes_unused_untagged_service_images(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text(
        """#!/bin/bash
set -eu
case "$1 $2" in
    "image ls")
        for digit in 1 2 3 4 5; do
            repo=ghcr.io/groktopus/groktocrawl-agent
            if [[ $digit == 5 ]]; then repo=other; fi
            printf 'sha256:%064d %s\\n' "$digit" "$repo"
        done ;;
    "ps -aq")
        if [[ $4 == *2 ]]; then echo container; fi ;;
    "image inspect")
        case "$5" in
            *3) echo 'https://github.com/groktopus/groktocrawl 1' ;;
            *4) echo 'other 0' ;;
            *) echo 'https://github.com/groktopus/groktocrawl 0' ;;
        esac ;;
    "image rm") echo "$@" ;;
    *) exit 1 ;;
esac
"""
    )
    docker.chmod(0o755)
    script = Path(__file__).parents[2] / "scripts/cleanup-ci-images.sh"
    result = subprocess.run(
        ["bash", str(script)],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == f"image rm --no-prune sha256:{1:064d}"


def test_wiki_inference_and_publishing_credentials_use_separate_environments(tmp_path):
    root = Path(__file__).parents[2]
    workflow = yaml.load(
        (root / ".github/workflows/droid-wiki-refresh.yml").read_text(),
        Loader=yaml.BaseLoader,
    )
    assert workflow["on"] == {"push": {"branches": ["main"]}}
    assert workflow["permissions"] == {"contents": "read"}
    refresh = workflow["jobs"]["wiki-refresh"]
    publish = workflow["jobs"]["wiki-publish"]
    assert refresh["environment"] == "wiki-inference"
    assert publish["environment"] == "wiki-publish"
    assert set(re.findall(r"secrets\.([A-Z_]+)", repr(refresh))) == {
        "WIKI_FACTORY_API_KEY",
        "WIKI_LITELLM_API_KEY",
    }
    assert set(re.findall(r"secrets\.([A-Z_]+)", repr(publish))) == {
        "WIKI_PUBLISH_TOKEN"
    }
    assert refresh["steps"][0]["with"]["persist-credentials"] == "false"
    gateway = next(
        step
        for step in refresh["steps"]
        if step.get("name") == "Configure LiteLLM model"
    )
    assert gateway["env"] == {
        "LITELLM_BASE_URL": "${{ vars.LITELLM_BASE_URL }}",
        "LITELLM_MODEL": "${{ vars.LITELLM_MODEL }}",
    }
    subprocess.run(
        ["bash", "-e", "-c", gateway["run"]],
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "LITELLM_BASE_URL": "https://inference.example/v1/",
            "LITELLM_MODEL": "fixture-wiki",
        },
        check=True,
    )
    settings = json.loads((tmp_path / ".factory/settings.json").read_text())
    [model] = settings["customModels"]
    assert model["id"] == "custom:litellm-wiki"
    assert model["baseUrl"] == "https://inference.example/v1"
    assert model["model"] == "fixture-wiki"
    assert model["apiKey"] == "${LITELLM_API_KEY}"


def test_droid_review_runs_trusted_code_with_separate_credential_and_publish_jobs():
    workflows = Path(__file__).parents[2] / ".github/workflows"
    intake = yaml.load(
        (workflows / "droid-review-intake.yml").read_text(), Loader=yaml.BaseLoader
    )
    workflow = yaml.load(
        (workflows / "droid-nous-review.yml").read_text(), Loader=yaml.BaseLoader
    )
    assert set(intake["on"]["pull_request"]["types"]) == {
        "opened",
        "synchronize",
        "ready_for_review",
        "reopened",
    }
    assert intake["permissions"] == {}
    assert "secrets." not in repr(intake)
    assert all("uses" not in step for step in intake["jobs"]["intake"]["steps"])
    assert set(workflow["on"]) == {"workflow_run", "workflow_dispatch"}
    assert workflow["on"]["workflow_run"]["workflows"] == [intake["name"]]
    review, publish = (workflow["jobs"][name] for name in ("review", "publish"))
    assert review["environment"] == "droid-review"
    assert review["steps"][0]["with"]["ref"] == "${{ github.sha }}"
    assert review["steps"][1]["env"]["EXPECTED_HEAD"] == (
        "${{ github.event.workflow_run.head_sha }}"
    )
    assert review["steps"][-1]["env"] == {
        "LITELLM_API_KEY": "${{ secrets.DROID_REVIEW_LITELLM_API_KEY }}",
        "LITELLM_BASE_URL": "${{ vars.LITELLM_BASE_URL }}",
        "LITELLM_MODEL": "${{ vars.LITELLM_MODEL }}",
    }
    assert "environment" not in publish
    assert "secrets." not in repr(publish)
