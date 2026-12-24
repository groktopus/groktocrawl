"""Deployment contract tests for isolated browser rendering."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_default_compose_requires_an_isolated_browser_renderer():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    services = compose["services"]
    controller = services["browser-svc"]
    renderer = services["browser-renderer-svc"]
    gateway = services["capture-egress-svc"]

    assert "valkey" not in controller["depends_on"]
    for service in (controller, renderer):
        assert "BROWSER_COOKIE_RPC_SOCKET" not in service["environment"]
        assert "VALKEY_HOST" not in service["environment"]

    assert "browser_svc.controller:app" in controller["command"]
    assert controller["command"][-1] == "8012"
    assert "capture_browser" not in controller.get("networks", {})
    assert (
        controller["depends_on"]["browser-renderer-svc"]["condition"]
        == "service_healthy"
    )
    assert "browser_renderer_socket:/run/browser" in controller["volumes"]

    assert renderer["command"] == ["python", "-m", "browser_svc.renderer_entrypoint"]
    assert renderer["networks"] == {"capture_browser": {}}
    assert compose["networks"]["capture_browser"]["internal"] is True
    assert renderer["environment"]["BROWSER_PROTECTED_RENDERER"] == "1"
    assert (
        renderer["environment"]["BROWSER_CAPTURE_PROXY_URL"]
        == "http://capture-egress-svc:8080"
    )
    assert renderer["environment"]["BROWSER_CONTAINER_RECYCLE_ON_QUARANTINE"] == "1"
    assert (
        renderer["depends_on"]["capture-egress-svc"]["condition"] == "service_healthy"
    )
    assert renderer["cap_drop"] == ["ALL"]
    assert "NET_ADMIN" in renderer["cap_add"]
    assert "no-new-privileges:true" in renderer["security_opt"]
    assert (
        "ports" not in renderer and "ports" not in controller and "ports" not in gateway
    )
    private_capture_networks = {
        "capture_browser",
        "capture_scraper_downloader",
        "capture_flare",
    }
    assert set(gateway["networks"]) == private_capture_networks | {"capture_egress"}
    assert all(
        compose["networks"][name]["internal"] for name in private_capture_networks
    )


def test_candidate_renderer_has_only_internal_gateway_network_and_uds_api():
    compose = yaml.safe_load((ROOT / "compose.experimental-candidate.yml").read_text())
    services = compose["services"]
    renderer = services["candidate-browser-renderer"]
    controller = services["candidate-browser-controller"]
    gateway = services["candidate-capture-egress"]

    assert "candidate-valkey" not in controller["depends_on"]
    for service in (controller, renderer):
        assert "BROWSER_COOKIE_RPC_SOCKET" not in service["environment"]
        assert "VALKEY_HOST" not in service["environment"]

    assert renderer["networks"] == {
        "candidate_browser_capture": {"ipv4_address": "172.31.254.11"}
    }
    assert compose["networks"]["candidate_browser_capture"]["internal"] is True
    assert renderer["environment"]["BROWSER_PROTECTED_RENDERER"] == "1"
    assert renderer["environment"]["BROWSER_CAPTURE_PROXY_URL"] == (
        "http://172.31.254.10:8080"
    )
    assert renderer["cap_drop"] == ["ALL"]
    assert renderer["group_add"] == ["20000"]
    healthcheck = " ".join(renderer["healthcheck"]["test"])
    assert "'/run/browser/renderer.sock'" in healthcheck
    assert "GET /health" in healthcheck and "200 OK" in healthcheck
    assert "20000" in controller["group_add"]
    assert set(renderer["cap_add"]) == {
        "CHOWN",
        "NET_ADMIN",
        "SETUID",
        "SETGID",
        "SETPCAP",
    }
    assert "ports" not in renderer
    assert "candidate_capture" not in controller["networks"]
    assert "candidate_egress" not in controller["networks"]
    assert "candidate_private" in controller["networks"]
    assert (
        controller["command"][-1] == "exec python -m browser_svc.controller_entrypoint"
    )
    assert "candidate-scraper-socket-init" in controller["depends_on"]
    socket_init = services["candidate-scraper-socket-init"]
    assert (
        "candidate_browser_controller_socket:/run/browser-control"
        in socket_init["volumes"]
    )
    assert (
        "setup_socket_dir /run/browser-control 0:20000 2710"
        in socket_init["command"][-1]
    )
    assert gateway["environment"]["CAPTURE_PROXY_BIND_HOST"] == "0.0.0.0"
    gateway_healthcheck = " ".join(gateway["healthcheck"]["test"])
    assert "http://127.0.0.1:8081/healthz" in gateway_healthcheck
