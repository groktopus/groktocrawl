"""CI-only capture gateway for two synthetic origins on an internal network."""

import asyncio
import os
import socket
from functools import partial
from ipaddress import IPv4Address, IPv4Network

from capture_egress_svc.proxy import CaptureEgressProxy, ProxyConfig, serve

from common.capture_destination import (
    BoundConnection,
    DestinationDeniedError,
    parse_authority,
)

_PRIVATE_FIXTURE_NETWORKS = tuple(
    IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def fixture_origins() -> dict[str, IPv4Address]:
    origins = {
        "test-site": IPv4Address(os.environ["CAPTURE_FIXTURE_TEST_SITE_IP"]),
        "tier3-fixture": IPv4Address(os.environ["CAPTURE_FIXTURE_TIER3_SITE_IP"]),
    }
    if len(set(origins.values())) != len(origins) or not all(
        any(address in block for block in _PRIVATE_FIXTURE_NETWORKS)
        for address in origins.values()
    ):
        raise ValueError("Expected two distinct private IPv4 fixture peers")
    return origins


async def connect_fixture(
    authority_text: str, *, origins: dict[str, IPv4Address]
) -> BoundConnection:
    authority = parse_authority(authority_text)
    target = origins.get(authority.host)
    if target is None or authority.port != 8000:
        raise DestinationDeniedError()

    connection = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    connection.setblocking(False)
    try:
        await asyncio.get_running_loop().sock_connect(connection, (str(target), 8000))
    except BaseException:
        connection.close()
        raise
    return BoundConnection(authority, target, connection)


if __name__ == "__main__":
    asyncio.run(
        serve(
            CaptureEgressProxy(
                ProxyConfig(allowed_ports=frozenset({8000})),
                destination_connector=partial(
                    connect_fixture, origins=fixture_origins()
                ),
            )
        )
    )
