"""The real capture services are qualified before wiring fixture-only browser egress."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_fixture_gateway_is_separate_and_has_no_route_off_the_fixture_stack():
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    overlay = yaml.safe_load((ROOT / "compose.ci-browser-fixture.yml").read_text())
    services = overlay["services"]
    assert "capture-egress-svc" not in services
    assert "capture-fixture-gateway" not in base["services"]
    fixture = services["capture-fixture-gateway"]
    assert set(fixture["networks"]) == {"capture_browser", "ci_browser_fixture"}
    assert base["networks"]["capture_browser"]["internal"] is True
    assert overlay["networks"]["ci_browser_fixture"] == {"internal": True}
    assert not fixture.get("build")
    assert not fixture.get("ports")
    assert not fixture.get("volumes")
    assert services["browser-renderer-svc"]["environment"][
        "BROWSER_CAPTURE_PROXY_URL"
    ] == ("http://capture-fixture-gateway:8080")
    assert "image" not in services["browser-renderer-svc"]
    for service in ("test-site", "tier3-fixture"):
        assert services[service]["networks"] == ["default", "ci_browser_fixture"]


@pytest.mark.parametrize(
    ("workflow_name", "job_name", "production_probe", "fixture_step"),
    [
        (
            "docker.yml",
            "integration-tests",
            "Verify production capture gateway before fixture routing",
            "Start test fixtures",
        ),
        (
            "runtime.yml",
            "integration-tests",
            "Verify standard browser renderer boundary",
            "Start guarded browser fixtures",
        ),
    ],
)
def test_workflow_qualifies_production_before_enabling_fixture_routing(
    workflow_name,
    job_name,
    production_probe,
    fixture_step,
):
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / workflow_name).read_text()
    )
    job = workflow["jobs"][job_name]
    assert "compose.ci-browser-fixture.yml" not in job["env"]["COMPOSE_FILE"]
    steps = [step for step in job["steps"] if "name" in step]
    positions = {step["name"]: index for index, step in enumerate(steps)}
    assert positions[production_probe] < positions[fixture_step]
    captcha_probe = "Run CAPTCHA runtime probe"
    assert (
        positions[fixture_step]
        < positions["Critical journey smoke"]
        < positions[captcha_probe]
    )
    assert steps[positions[captcha_probe]]["run"] == (
        "docker compose exec -T scraper-svc python -"
        " < tests/integration/captcha_runtime_probe.py"
    )
    probe = steps[positions[production_probe]]["run"]
    assert "capture-egress-svc" in probe
    assert "capture-fixture-gateway" not in probe
    fixture = steps[positions[fixture_step]]["run"]
    assert "bash scripts/start-ci-browser-fixture.sh" in fixture
    copy = next(
        step["run"] for step in steps if "docker cp tests/." in step.get("run", "")
    )
    assert "docker cp compose.ci-browser-fixture.yml" in copy
    assert "docker cp scripts/start-ci-browser-fixture.sh" in copy

    start = (ROOT / "scripts/start-ci-browser-fixture.sh").read_text()
    if workflow_name == "docker.yml":
        build_step = "Build test fixture images"
        build = steps[positions[build_step]]
        assert (
            positions[production_probe]
            < positions[build_step]
            < positions[fixture_step]
        )
        assert build["timeout-minutes"] == 15
        assert (
            "docker compose --profile fixture build --no-cache llm-svc" in build["run"]
        )
        assert "docker compose --profile fixture up" not in build["run"]
        assert "docker compose --profile fixture build" not in fixture
        assert steps[positions[fixture_step]]["timeout-minutes"] == (
            "${{ github.event_name == 'merge_group' && 15 || 5 }}"
        )
        allocation = "Allocate project networks on the shared Docker daemon"
        assert (
            steps[positions[allocation]]["if"] == "runner.environment == 'self-hosted'"
        )
        assert (
            positions[allocation]
            < positions["Start the Docker stack"]
            < positions[fixture_step]
        )
        assert "CI_EXPLICIT_COMPOSE_IPAM=1" in steps[positions[allocation]]["run"]
        teardown = steps[positions["Tear down stack"]]["run"]
        assert "-network-ipam.json" in teardown
        assert "-fixture-ipam.json" in teardown
    else:
        assert all(
            "CI_EXPLICIT_COMPOSE_IPAM" not in step.get("run", "") for step in steps
        )
    assert (
        start.index('[[ "${CI_EXPLICIT_COMPOSE_IPAM:-}" == 1 ]]')
        < start.index("--network ci_browser_fixture")
        < start.index("docker compose --profile fixture up")
    )
    assert (
        start.index("docker compose --profile fixture create")
        < start.index("docker cp tests/fixtures/browser_capture_gateway.py")
        < start.index(
            "docker compose --profile fixture start --wait capture-fixture-gateway"
        )
    )
    assert (
        'test "$(docker compose --profile fixture ps -q capture-fixture-gateway)" = "$fixture_gateway"'
        in start
    )
    assert (
        'test "$(docker compose ps -q capture-egress-svc)" = "$gateway_container"'
        in start
    )
    assert (
        'test "$(docker inspect --format \'{{.Image}}\' "$fixture_gateway")" = "$gateway_image"'
        in start
    )
