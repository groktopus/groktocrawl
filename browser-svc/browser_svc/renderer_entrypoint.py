"""Serve the Playwright renderer only on its private Unix socket."""

from __future__ import annotations

import asyncio
import ctypes
import ipaddress
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from .app import (
    _capture_proxy_authority,
    _chromium_launch_options,
    _require_renderer_launch_options,
)
from .controller import DEFAULT_RENDERER_SOCKET, _renderer_socket_path


async def serve() -> None:
    _require_renderer_launch_options()
    if os.getuid() != 10001 or _net_admin_capability_present():
        raise RuntimeError("protected renderer did not drop its privileges")
    socket_path = _renderer_socket_path(
        os.environ.get("BROWSER_RENDERER_SOCKET", DEFAULT_RENDERER_SOCKET)
    )
    socket_file = Path(socket_path)
    socket_file.parent.mkdir(mode=0o770, parents=True, exist_ok=True)
    if socket_file.is_symlink():
        raise RuntimeError("renderer socket path must not be a symlink")
    if socket_file.exists():
        if not socket_file.is_socket():
            raise RuntimeError("renderer socket path exists and is not a socket")
        socket_file.unlink()

    config = uvicorn.Config(
        "browser_svc.app:app",
        uds=socket_path,
        log_level=os.environ.get("LOG_LEVEL", "info").lower(),
        access_log=False,
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started and not task.done():
        await asyncio.sleep(0.01)
    if task.done():
        await task
        raise RuntimeError("renderer server stopped before startup")
    os.chmod(socket_path, 0o660)
    await task


def _run_firewall_command(command: list[str]) -> None:
    import subprocess

    try:
        subprocess.run(
            command,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError("protected renderer firewall setup failed") from exc


def _pin_capture_proxy() -> str:
    """Resolve the deployment's gateway once, before opening the renderer API."""
    proxy = _capture_proxy_authority()
    gateway = proxy.literal
    if gateway is None:
        try:
            records = socket.getaddrinfo(
                proxy.host, proxy.port, type=socket.SOCK_STREAM
            )
            addresses = {ipaddress.ip_address(record[4][0]) for record in records}
        except (OSError, ValueError) as exc:
            raise RuntimeError("protected renderer gateway is unavailable") from exc
        if len(addresses) != 1:
            raise RuntimeError("protected renderer gateway must resolve to one address")
        gateway = addresses.pop()
    if not isinstance(gateway, ipaddress.IPv4Address):
        raise RuntimeError("protected renderer gateway must be numeric IPv4")
    return f"http://{gateway}:{proxy.port}"


def _install_firewall(proxy_url: str) -> None:
    """Allow only established responses and the configured gateway socket."""
    parsed = urlsplit(proxy_url)

    rules = [
        (
            "iptables",
            "INPUT",
            "-m",
            "conntrack",
            "--ctstate",
            "ESTABLISHED,RELATED",
            "-j",
            "ACCEPT",
        ),
        (
            "iptables",
            "OUTPUT",
            "-m",
            "conntrack",
            "--ctstate",
            "ESTABLISHED,RELATED",
            "-j",
            "ACCEPT",
        ),
        (
            "iptables",
            "OUTPUT",
            "-p",
            "tcp",
            "-d",
            f"{parsed.hostname}/32",
            "--dport",
            str(parsed.port),
            "-j",
            "ACCEPT",
        ),
    ]
    for binary, chain in (
        ("iptables", "INPUT"),
        ("iptables", "OUTPUT"),
        ("iptables", "FORWARD"),
    ):
        _run_firewall_command([binary, "-w", "-F", chain])
        _run_firewall_command([binary, "-w", "-P", chain, "DROP"])
    for binary, chain in (
        ("ip6tables", "INPUT"),
        ("ip6tables", "OUTPUT"),
        ("ip6tables", "FORWARD"),
    ):
        _run_firewall_command([binary, "-w", "-F", chain])
        _run_firewall_command([binary, "-w", "-P", chain, "DROP"])

    for binary, chain, *rule in rules:
        _run_firewall_command([binary, "-w", "-A", chain, *rule])
    for chain, rule_args in (
        (
            "INPUT",
            ("-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"),
        ),
        (
            "OUTPUT",
            ("-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"),
        ),
    ):
        _run_firewall_command(["ip6tables", "-w", "-A", chain, *rule_args])


def _net_admin_capability_present() -> bool:
    try:
        status = Path("/proc/self/status").read_text(encoding="ascii")
        masks = {
            line.split("\t", 1)[0].rstrip(":"): int(line.split("\t", 1)[1], 16)
            for line in status.splitlines()
            if line.startswith(("CapEff:", "CapBnd:"))
        }
        return any(masks.get(name, 0) & (1 << 12) for name in ("CapEff", "CapBnd"))
    except (OSError, StopIteration, ValueError, IndexError) as exc:
        raise RuntimeError("renderer capability state is unavailable") from exc


def _prctl(option: int, arg2: int) -> int:
    libc = ctypes.CDLL(None, use_errno=True)
    return int(libc.prctl(option, arg2, 0, 0, 0))


def _drop_bounding_capabilities() -> None:
    # CAP_NET_ADMIN is the only network capability granted to the container.
    # CHOWN prepares the shared socket directory; SETUID/SETGID are needed
    # only to drop to the unprivileged renderer user;
    # SETPCAP is dropped last after removing the other entries.
    pr_capbset_drop = 24
    for capability in (0, 12, 7, 6, 8):
        if _prctl(pr_capbset_drop, capability) != 0:
            raise RuntimeError("protected renderer could not drop capabilities")


def _prepare_unprivileged_renderer() -> None:
    directory = Path("/run/browser")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chown(directory, 10001, 20000)
    _drop_bounding_capabilities()
    os.setgroups([20000])
    os.setgid(20000)
    os.setuid(10001)
    # Change permissions as the new owner, after dropping privileges. Root
    # deliberately has no CAP_FOWNER once CHOWN changes directory ownership.
    # Inherit the shared group on sockets created by the controller and renderer.
    os.chmod(directory, 0o2770)


def main() -> None:
    if "--after-firewall" not in sys.argv:
        child_env = os.environ.copy()
        child_env["BROWSER_CAPTURE_PROXY_URL"] = _pin_capture_proxy()
        _chromium_launch_options(child_env)
        _install_firewall(child_env["BROWSER_CAPTURE_PROXY_URL"])
        _prepare_unprivileged_renderer()
        child_env["BROWSER_CAPTURE_FIREWALL_READY"] = "1"
        child_env["HOME"] = "/home/browser"
        os.execve(
            sys.executable,
            [
                sys.executable,
                "-m",
                "browser_svc.renderer_entrypoint",
                "--after-firewall",
            ],
            child_env,
        )
    asyncio.run(serve())


if __name__ == "__main__":
    main()
