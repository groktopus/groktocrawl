"""Validate the single private proxy peer used by protected FlareSolverr."""

from __future__ import annotations

import ipaddress
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_GATEWAY = "172.31.254.18"
DEFAULT_SUBNET = "172.31.254.16/29"
COMPOSE_PROXY = "http://capture-egress-svc:8080"


def configured_gateway(
    gateway_raw: str, proxy_raw: str, subnet_raw: str = DEFAULT_SUBNET
) -> str:
    """Require a private usable IPv4 and a proxy URL pinned to that peer."""
    try:
        gateway = ipaddress.IPv4Address(gateway_raw)
        subnet = ipaddress.IPv4Network(subnet_raw, strict=True)
        proxy = urlsplit(proxy_raw)
        port = proxy.port
    except ValueError as exc:
        raise ValueError("protected capture proxy configuration is invalid") from exc
    if (
        not any(
            gateway in ipaddress.ip_network(block)
            for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        )
        or not any(
            subnet.subnet_of(ipaddress.ip_network(block))
            for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        )
        or gateway not in subnet
        or gateway in (subnet.network_address, subnet.broadcast_address)
        or proxy.scheme != "http"
        or proxy.hostname != str(gateway)
        or port != 8080
        or proxy.username is not None
        or proxy.password is not None
        or proxy.path not in ("", "/")
        or proxy.query
        or proxy.fragment
        or proxy_raw != f"http://{gateway}:8080"
    ):
        raise ValueError("protected capture proxy configuration is invalid")
    return str(gateway)


def _direct_subnet(
    gateway: ipaddress.IPv4Address, routes: str
) -> ipaddress.IPv4Network:
    attached = []
    for row in routes.splitlines()[1:]:
        fields = row.split()
        flags = int(fields[3], 16)
        if fields[0] == "lo" or flags & 3 != 1 or fields[7] == "00000000":
            continue
        destination = ipaddress.IPv4Address(bytes.fromhex(fields[1])[::-1])
        mask = ipaddress.IPv4Address(bytes.fromhex(fields[7])[::-1])
        subnet = ipaddress.IPv4Network(f"{destination}/{mask}")
        if gateway in subnet:
            attached.append(subnet)
    if len(attached) != 1:
        raise ValueError(
            "capture proxy must be on exactly one directly attached network"
        )
    return attached[0]


def resolve_compose_gateway() -> str:
    """Pin the fixed Compose peer before the renderer firewall blocks DNS."""
    records = socket.getaddrinfo("capture-egress-svc", 8080, type=socket.SOCK_STREAM)
    addresses = {record[4][0] for record in records}
    if len(addresses) != 1:
        raise ValueError("capture proxy must resolve to one address")
    gateway = ipaddress.IPv4Address(addresses.pop())
    subnet = _direct_subnet(gateway, Path("/proc/net/route").read_text())
    return configured_gateway(str(gateway), f"http://{gateway}:8080", str(subnet))


def main() -> None:
    gateway_raw = os.environ.get("FLARE_CAPTURE_GATEWAY_IP", DEFAULT_GATEWAY)
    subnet_raw = os.environ.get("FLARE_CAPTURE_GATEWAY_SUBNET", DEFAULT_SUBNET)
    proxy_raw = os.environ.get("FLARE_CAPTURE_PROXY_URL", f"http://{gateway_raw}:8080")
    try:
        if proxy_raw == COMPOSE_PROXY and not (
            "FLARE_CAPTURE_GATEWAY_IP" in os.environ
            or "FLARE_CAPTURE_GATEWAY_SUBNET" in os.environ
        ):
            gateway = resolve_compose_gateway()
        else:
            gateway = configured_gateway(gateway_raw, proxy_raw, subnet_raw)
        sys.stdout.write(gateway + "\n")
    except (IndexError, OSError, ValueError):
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
