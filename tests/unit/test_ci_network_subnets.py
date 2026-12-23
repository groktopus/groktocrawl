"""Deterministic coverage for run-scoped Docker bridge allocation."""

import importlib.util
import json
import re
import subprocess
from ipaddress import IPv4Network
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "ci_network_subnets", ROOT / "scripts/allocate-ci-network-subnets.py"
)
assert SPEC and SPEC.loader
ALLOCATOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ALLOCATOR)

PROJECT = "groktocrawl-ci-1234-2"
SEED_IMAGE = "pgvector/pgvector@sha256:" + "f" * 64
ROUTE_HEADER = (
    "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
)


def _network(name: str, **options) -> dict:
    return {"name": f"{PROJECT}_{name}", **options}


def _assigned(overlay: dict) -> dict[str, str]:
    return {
        name: network["ipam"]["config"][0]["subnet"]
        for name, network in overlay["networks"].items()
    }


def test_allocator_skips_overlaps_and_preserves_explicit_and_external_networks(
    monkeypatch,
):
    monkeypatch.setattr(ALLOCATOR, "PRIVATE_POOLS", (IPv4Network("10.99.0.0/21"),))
    monkeypatch.setattr(ALLOCATOR, "PROFILE_SUBNETS", (IPv4Network("10.99.0.0/24"),))
    compose = {
        "default": _network("default"),
        "private": _network("private", internal=True),
        "fixture": _network("fixture", internal=True),
        "fixed": _network("fixed", ipam={"config": [{"subnet": "10.99.4.0/24"}]}),
        "external": {"name": "existing-external", "external": True},
    }
    inventory = [
        {"name": "other-stack", "ipam": [{"Subnet": "10.99.1.128/25"}]},
        {"name": "ipv6-stack", "ipam": [{"Subnet": "fd00::/64"}]},
        {"name": "none", "ipam": None},
    ]
    routes = [{"dst": "default"}, {"dst": "10.99.2.0/23"}]

    result = ALLOCATOR.allocate_overlay(PROJECT, compose, inventory, routes)
    assigned = _assigned(result)

    assert set(assigned) == {"default", "private", "fixture"}
    assert set(assigned.values()) == {"10.99.5.0/24", "10.99.6.0/24", "10.99.7.0/24"}
    assert compose["private"]["internal"] is True
    assert all(set(network) == {"ipam"} for network in result["networks"].values())
    assert result == ALLOCATOR.allocate_overlay(PROJECT, compose, inventory, routes)


def test_fixture_allocation_keeps_running_service_networks(monkeypatch):
    monkeypatch.setattr(ALLOCATOR, "PRIVATE_POOLS", (IPv4Network("10.99.0.0/23"),))
    compose = {
        "default": _network("default", ipam={"config": [{"subnet": "10.99.0.0/24"}]}),
        "ci_browser_fixture": _network("ci_browser_fixture", internal=True),
    }
    inventory = [
        {"name": compose["default"]["name"], "ipam": [{"Subnet": "10.99.0.0/24"}]}
    ]

    result = ALLOCATOR.allocate_overlay(
        PROJECT, compose, inventory, [], only="ci_browser_fixture"
    )

    assert _assigned(result) == {"ci_browser_fixture": "10.99.1.0/24"}


def test_allocator_refuses_existing_project_bridge_and_exhaustion(monkeypatch):
    monkeypatch.setattr(ALLOCATOR, "PRIVATE_POOLS", (IPv4Network("10.99.0.0/24"),))
    compose = {"default": _network("default")}
    inventory = [
        {"name": compose["default"]["name"], "ipam": [{"Subnet": "10.99.0.0/24"}]}
    ]

    with pytest.raises(ValueError, match="already exists on the Docker daemon"):
        ALLOCATOR.allocate_overlay(PROJECT, compose, inventory, [])

    with pytest.raises(ValueError, match="No unoccupied RFC1918 /24"):
        ALLOCATOR.allocate_overlay(PROJECT, compose, [], [{"dst": "10.99.0.0/24"}])


def test_cli_uses_read_only_inventory_and_writes_network_only_overlay(
    monkeypatch, tmp_path
):
    calls = []

    def read(*command):
        calls.append(command)
        if command[:2] == ("docker", "compose"):
            return json.dumps(
                {
                    "name": PROJECT,
                    "networks": {"default": _network("default")},
                    "services": {"research-postgres": {"image": SEED_IMAGE}},
                }
            )
        if command[:3] == ("docker", "network", "ls"):
            return "bridge-id\n"
        if command[:3] == ("docker", "network", "inspect"):
            assert command[-1] == "bridge-id"
            return '{"name":"existing","ipam":[{"Subnet":"10.0.0.0/8"}]}\n'
        if command[:2] == ("docker", "run"):
            assert command[-4:] == (
                "--entrypoint",
                "/bin/cat",
                SEED_IMAGE,
                "/proc/net/route",
            )
            assert "--read-only" in command and "--rm" in command
            for option, expected in (
                ("--network", "host"),
                ("--pull", "never"),
                ("--cap-drop", "ALL"),
                ("--user", "65534:65534"),
                ("--security-opt", "no-new-privileges"),
            ):
                assert command[command.index(option) + 1] == expected
            assert "--privileged" not in command and "--mount" not in command
            # Unlike the runner, the daemon hosts a route to 192.168.0.0/17.
            return ROUTE_HEADER + "eth0 0000A8C0 00000000 0001 0 0 0 0080FFFF 0 0 0\n"
        assert command == ("ip", "-4", "-json", "route", "show", "table", "all")
        return '[{"dst":"172.16.0.0/12"}]'

    output = tmp_path / "ipam.json"
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", PROJECT)
    monkeypatch.setattr("sys.argv", ["allocator", str(output)])
    monkeypatch.setattr(ALLOCATOR, "_read", read)

    ALLOCATOR.main()

    result = json.loads(output.read_text())
    assert len(calls) == 5
    assert set(result) == {"networks"}
    assert IPv4Network(_assigned(result)["default"]).subnet_of(
        IPv4Network("192.168.128.0/17")
    )


def test_host_route_inventory_falls_back_to_proc_when_ip_is_unavailable(
    monkeypatch, tmp_path
):
    def missing_ip(*_command):
        raise FileNotFoundError("ip")

    monkeypatch.setattr(ALLOCATOR, "_read", missing_ip)
    routes = tmp_path / "route"
    routes.write_text(
        ROUTE_HEADER + "eth0 00000000 0100630A 0003 0 0 0 00000000 0 0 0\n"
        "eth0 0000630A 00000000 0001 0 0 0 00FFFFFF 0 0 0\n"
    )

    assert ALLOCATOR._host_routes(routes) == [
        {"dst": "0.0.0.0/0"},
        {"dst": "10.99.0.0/24"},
    ]


def test_daemon_inventory_retries_disappearing_network_once(monkeypatch):
    calls = []

    def read(*command):
        calls.append(command)
        if command[2] == "ls":
            return "gone\n" if len(calls) == 1 else "bridge\n"
        if command[-1] == "gone":
            raise subprocess.CalledProcessError(1, command)
        return '{"name":"bridge","ipam":null}\n'

    monkeypatch.setattr(ALLOCATOR, "_read", read)

    assert ALLOCATOR._daemon_networks() == [{"name": "bridge", "ipam": None}]
    assert len(calls) == 4


def test_allocator_reserves_fixed_profile_subnets_even_when_stacks_are_down():
    for filename in (
        "docker-compose.protected.yml",
        "compose.experimental-candidate.yml",
        "compose.capture-https.yml",
    ):
        values = re.findall(
            r"^\s*- subnet: (\S+)$", (ROOT / filename).read_text(), re.MULTILINE
        )
        assert values, filename
        for value in values:
            subnet = IPv4Network(value.split(":-")[-1].removesuffix("}"))
            assert any(
                subnet.subnet_of(reservation)
                for reservation in ALLOCATOR.PROFILE_SUBNETS
            ), (filename, subnet)
