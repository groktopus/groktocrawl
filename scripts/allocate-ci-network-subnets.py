#!/usr/bin/env python3
"""Write a project-local Compose IPAM overlay for the shared CI Docker daemon."""

import argparse
import json
import os
import re
import subprocess
import zlib
from collections.abc import Iterator
from ipaddress import IPv4Address, IPv4Network, ip_network
from pathlib import Path

PROJECT_NAME = re.compile(r"groktocrawl-ci-[0-9]+-[0-9]+")
PRIVATE_POOLS = tuple(
    IPv4Network(pool) for pool in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
# Keep the default protected, candidate and HTTPS profile allocations available
# even when those stacks are down. Each candidate below occupies a whole /24.
PROFILE_SUBNETS = tuple(
    IPv4Network(subnet)
    for subnet in (
        "10.240.251.0/24",
        "10.240.252.0/23",
        "10.240.254.0/24",
        "172.31.251.0/24",
        "172.31.252.0/23",
        "172.31.254.0/24",
    )
)


def _subnets(config: list[dict]) -> Iterator[IPv4Network]:
    for item in config:
        if item.get("Subnet") or item.get("subnet"):
            subnet = ip_network(item.get("Subnet") or item["subnet"], strict=False)
            if isinstance(subnet, IPv4Network):
                yield subnet


def _candidates(project: str, occupied: list[IPv4Network]) -> Iterator[IPv4Network]:
    seed = zlib.crc32(project.encode())
    for pool in PRIVATE_POOLS:
        if any(pool.subnet_of(used) for used in occupied):
            continue
        slots = 1 << (24 - pool.prefixlen)
        start = seed % slots
        for slot in range(slots):
            address = int(pool.network_address) + ((start + slot) % slots) * 256
            candidate = IPv4Network((address, 24))
            if not any(candidate.overlaps(used) for used in occupied):
                yield candidate


def allocate_overlay(
    project: str,
    compose_networks: dict[str, dict],
    daemon_networks: list[dict],
    host_routes: list[dict],
    *,
    only: str | None = None,
) -> dict:
    """Assign subnets only to unmanaged IPAM on current-project bridges."""
    if PROJECT_NAME.fullmatch(project) is None:
        raise ValueError("Expected a run-scoped groktocrawl-ci Compose project")
    if only is not None and only not in compose_networks:
        raise ValueError(f"CI Compose network {only!r} is missing")

    occupied = list(PROFILE_SUBNETS)
    occupied.extend(
        subnet
        for network in daemon_networks
        for subnet in _subnets(network["ipam"] or [])
    )
    occupied.extend(
        subnet
        for network in compose_networks.values()
        for subnet in _subnets((network.get("ipam") or {}).get("config") or [])
    )
    occupied.extend(
        IPv4Network(route["dst"], strict=False)
        for route in host_routes
        if route.get("dst") not in {None, "default", "0.0.0.0/0"}
    )
    existing_names = {network["name"] for network in daemon_networks}
    subnets = _candidates(project, occupied)
    overlay: dict[str, dict] = {}
    for name, network in sorted(compose_networks.items()):
        if only is not None and name != only:
            continue
        if (
            network.get("external")
            or network.get("enable_ipv4") is False
            or (network.get("ipam") or {}).get("config")
        ):
            continue
        qualified_name = f"{project}_{name}"
        if (
            network["name"] != qualified_name
            or network.get("driver", "bridge") != "bridge"
        ):
            raise ValueError(f"CI network {name!r} is not a project-local bridge")
        if qualified_name in existing_names:
            raise ValueError(
                f"CI network {qualified_name!r} already exists on the Docker daemon"
            )
        subnet = next(subnets, None)
        if subnet is None:
            raise ValueError(
                f"No unoccupied RFC1918 /24 for CI network {qualified_name!r}"
            )
        overlay[name] = {"ipam": {"config": [{"subnet": str(subnet)}]}}
    if only is not None and not overlay:
        raise ValueError(f"CI network {only!r} does not need an IPAM overlay")
    return {"networks": overlay}


def _read(*command: str) -> str:
    return subprocess.check_output(command, text=True, timeout=30)


def _proc_routes(contents: str) -> list[dict]:
    rows = contents.splitlines()
    if not rows or rows[0].split()[:8] != [
        "Iface",
        "Destination",
        "Gateway",
        "Flags",
        "RefCnt",
        "Use",
        "Metric",
        "Mask",
    ]:
        raise ValueError("Unexpected /proc/net/route format")
    routes = []
    for row in rows[1:]:
        fields = row.split()
        if len(fields) < 8:
            raise ValueError("Incomplete /proc/net/route record")
        address = IPv4Address(bytes.fromhex(fields[1])[::-1])
        mask = IPv4Address(bytes.fromhex(fields[7])[::-1])
        routes.append(
            {"dst": str(IPv4Network((str(address), str(mask)), strict=False))}
        )
    return routes


def _host_routes(proc_routes: Path = Path("/proc/net/route")) -> list[dict]:
    try:
        return json.loads(_read("ip", "-4", "-json", "route", "show", "table", "all"))
    except FileNotFoundError:
        return _proc_routes(proc_routes.read_text(encoding="ascii"))


def _daemon_host_routes(project: str, image: str) -> list[dict]:
    if re.fullmatch(r"pgvector/pgvector@sha256:[0-9a-f]{64}", image) is None:
        raise ValueError("Expected the existing digest-pinned pgvector seed image")
    # The daemon may run outside this runner's network namespace. Use only
    # cat from the already seeded upstream image to read the daemon-side table.
    return _proc_routes(
        _read(
            "docker",
            "run",
            "--rm",
            "--pull",
            "never",
            "--read-only",
            "--no-healthcheck",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "65534:65534",
            "--label",
            f"com.docker.compose.project={project}",
            "--network",
            "host",
            "--entrypoint",
            "/bin/cat",
            image,
            "/proc/net/route",
        )
    )


def _daemon_networks() -> list[dict]:
    for attempt in range(2):
        ids = _read("docker", "network", "ls", "--quiet", "--no-trunc").split()
        if not ids:
            return []
        try:
            rows = _read(
                "docker",
                "network",
                "inspect",
                "--format",
                '{"name":{{json .Name}},"ipam":{{json .IPAM.Config}}}',
                *ids,
            ).splitlines()
        except subprocess.CalledProcessError:
            if attempt == 1:
                raise
            continue  # A co-tenant may have removed a network after `ls`.
        if len(rows) == len(ids):
            return [json.loads(row) for row in rows]
    raise ValueError("Docker network inventory changed during both inspections")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--network", help="Allocate only this Compose network")
    args = parser.parse_args()
    try:
        project = os.environ["COMPOSE_PROJECT_NAME"]
        if PROJECT_NAME.fullmatch(project) is None:
            raise ValueError("Expected a run-scoped groktocrawl-ci Compose project")
        compose = json.loads(
            _read(
                "docker",
                "compose",
                "--profile",
                "fixture",
                "--profile",
                "indexing",
                "--profile",
                "durable-research",
                "config",
                "--format",
                "json",
                "--no-env-resolution",
            )
        )
        if compose["name"] != project:
            raise ValueError(
                "Rendered Compose project differs from COMPOSE_PROJECT_NAME"
            )
        routes = _host_routes() + _daemon_host_routes(
            project, compose["services"]["research-postgres"]["image"]
        )
        overlay = allocate_overlay(
            project, compose["networks"], _daemon_networks(), routes, only=args.network
        )
        args.output.write_text(json.dumps(overlay, indent=2) + "\n", encoding="utf-8")
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Could not allocate CI Docker subnets: {exc}") from None


if __name__ == "__main__":
    main()
