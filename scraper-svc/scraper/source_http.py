"""HTTP clients for hostile source traffic and fixed trusted controls.

When ``SCRAPER_CAPTURE_EGRESS_PROXY_URL`` is configured, source clients are
forced through that proxy with environment proxy discovery disabled. Invalid
configuration fails before a request can be sent. This covers HTTPX and curl
source fetches; browser and remote recovery fetchers must use the guard below
until they have an independently qualified route through the gateway.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
from typing import Any, TypedDict
from urllib.parse import urlsplit

import httpx
from curl_cffi.const import CurlOpt

from common.capture_destination import (
    DestinationAuthority,
    DestinationError,
    IPAddress,
    parse_authority,
    resolve_and_validate,
)
from common.source_http import SourceHTTPTransport, get_source

from .settings import load_settings

CAPTURE_EGRESS_PROXY_ENV = "SCRAPER_CAPTURE_EGRESS_PROXY_URL"
DOWNLOADER_EGRESS_PROXY_ENV = "SCRAPER_DOWNLOADER_EGRESS_PROXY_URL"
MODEL_EGRESS_PROXY_ENV = "MODEL_EGRESS_PROXY_URL"
_PROTECTED_CONTROL_BASES = {
    "browser": ({"browser-svc", "candidate-browser-controller"}, 8012, ""),
    "flare": ({"flare-control-svc", "candidate-flare-control"}, 8191, "/v1"),
}
_PROTECTED_CONTROL_SOCKETS = {
    "browser": "/run/browser-control/controller.sock",
    "flare": "/run/flare-control/control.sock",
}
_TRUSTED_LLM_SOCKET = "/run/scraper-llm/control.sock"
_SCRAPER_API_SOCKET = "/run/scraper/app.sock"


class SourceTransportConfigurationError(RuntimeError):
    """The configured source route cannot be used safely."""


class SourceDestinationPolicyUnavailableError(SourceTransportConfigurationError):
    """The source gateway cannot currently verify a hostname destination."""


class ProtectedSourceToolUnavailableError(RuntimeError):
    """A source-fetching tool has no qualified protected-mode route."""


def capture_egress_proxy_url() -> str | None:
    """Return a validated HTTP gateway URL, or ``None`` in compatibility mode."""
    return _proxy_url(CAPTURE_EGRESS_PROXY_ENV, "capture-egress-proxy-invalid")


def downloader_egress_proxy_url() -> str | None:
    """Route HTTP libraries with their own redirect handling through guarded egress."""
    return capture_egress_proxy_url() or _proxy_url(
        DOWNLOADER_EGRESS_PROXY_ENV, "downloader-egress-proxy-invalid"
    )


def _proxy_url(env: str, error: str) -> str | None:
    raw = os.environ.get(env, "")
    if not raw:
        return None
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise SourceTransportConfigurationError(error) from exc
    if (
        parsed.scheme.lower() != "http"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
        or any(ch.isspace() for ch in raw)
    ):
        raise SourceTransportConfigurationError(error)
    return raw.rstrip("/")


def model_egress_proxy_url() -> str | None:
    """Return the dedicated model-only gateway, never the source gateway."""
    raw = os.environ.get(MODEL_EGRESS_PROXY_ENV, "")
    if not raw:
        return None
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise SourceTransportConfigurationError("model-egress-proxy-invalid") from exc
    if (
        parsed.scheme.lower() != "http"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
        or any(ch.isspace() for ch in raw)
    ):
        raise SourceTransportConfigurationError("model-egress-proxy-invalid")
    return raw.rstrip("/")


def protected_source_mode() -> bool:
    """Whether source HTTP traffic is configured to require the gateway."""
    return bool(os.environ.get(CAPTURE_EGRESS_PROXY_ENV, ""))


def guarded_flare_control() -> bool:
    return (
        protected_source_mode()
        or os.environ.get("FLARE_CONTROL_SOCKET") == _PROTECTED_CONTROL_SOCKETS["flare"]
    )


async def capture_gateway_hostname_is_public(hostname: str) -> bool:
    """Ask the fixed capture gateway to apply its DNS policy without dialing.

    The real source request still goes through the HTTP proxy, which resolves
    and validates again immediately before its numeric dial. This preflight
    exists only to preserve the scraper's early SSRF rejection behavior when
    its isolated namespace cannot resolve public DNS locally.
    """
    raw_proxy = os.environ.get(CAPTURE_EGRESS_PROXY_ENV, "")
    try:
        parsed = urlsplit(raw_proxy)
        proxy_ip = ipaddress.ip_address(parsed.hostname or "")
        expected_ip = ipaddress.ip_address(
            os.environ.get("SCRAPER_CAPTURE_GATEWAY_IP", "172.31.254.2")
        )
        expected_subnet = ipaddress.ip_network(
            os.environ.get("SCRAPER_CAPTURE_GATEWAY_SUBNET", "172.31.254.0/29"),
            strict=True,
        )
        expected_port = int(os.environ.get("SCRAPER_CAPTURE_GATEWAY_PORT", "8080"))
        private_networks = tuple(
            ipaddress.IPv4Network(block)
            for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        )
        if (
            parsed.scheme.lower() != "http"
            or not isinstance(expected_ip, ipaddress.IPv4Address)
            or not isinstance(expected_subnet, ipaddress.IPv4Network)
            or not any(expected_ip in network for network in private_networks)
            or not any(
                expected_subnet.subnet_of(network) for network in private_networks
            )
            or expected_ip not in expected_subnet
            or expected_ip
            in (expected_subnet.network_address, expected_subnet.broadcast_address)
            or proxy_ip != expected_ip
            or parsed.port != expected_port
            or expected_port != 8080
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise SourceDestinationPolicyUnavailableError(
            "capture-egress-policy-peer-invalid"
        ) from exc

    try:
        authority = parse_authority(f"{hostname}:443")
        if authority.literal is not None:
            return False
        canonical_hostname = authority.host
    except (DestinationError, ValueError):
        return False
    endpoint = (
        f"http://{expected_ip.compressed}:{expected_port}/_control/public-dns-check"
    )
    body = json.dumps({"hostname": canonical_hostname}, separators=(",", ":"))
    try:
        async with asyncio.timeout(2.0):
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=None,
            ) as client:
                async with client.stream(
                    "POST",
                    endpoint,
                    content=body,
                    headers={
                        "Host": "capture-egress.internal:8080",
                        "Content-Type": "application/json",
                        "Connection": "close",
                    },
                ) as response:
                    if response.status_code != 200:
                        if response.status_code == 403:
                            return False
                        raise SourceDestinationPolicyUnavailableError(
                            "capture-egress-policy-unavailable"
                        )
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > 1024:
                            raise SourceDestinationPolicyUnavailableError(
                                "capture-egress-policy-response-too-large"
                            )
                        chunks.append(chunk)
                    payload = json.loads(b"".join(chunks))
    except SourceDestinationPolicyUnavailableError:
        raise
    except (httpx.HTTPError, OSError, TimeoutError, ValueError, TypeError) as exc:
        raise SourceDestinationPolicyUnavailableError(
            "capture-egress-policy-unavailable"
        ) from exc
    if payload != {"status": "public"}:
        raise SourceDestinationPolicyUnavailableError(
            "capture-egress-policy-response-invalid"
        )
    return True


def source_httpx_client(**kwargs) -> httpx.AsyncClient:
    """Guard source HTTP at connection time, including operator proxy mode."""
    proxy_url = capture_egress_proxy_url()
    if "transport" in kwargs or "mounts" in kwargs:
        raise SourceTransportConfigurationError("custom-source-transport-forbidden")
    kwargs.pop("proxy", None)
    kwargs.update(
        trust_env=False,
        follow_redirects=False,
        transport=SourceHTTPTransport(
            proxy_url=proxy_url,
            private_peer=_private_peer if proxy_url is None else None,
        ),
    )
    return httpx.AsyncClient(**kwargs)


async def _private_peer(
    authority: DestinationAuthority, _scheme: str
) -> IPAddress | None:
    allowed = load_settings().scraper_private_url_allowlist.split(",")
    if authority.host not in {item.strip().lower() for item in allowed if item.strip()}:
        return None
    host = f"[{authority.host}]" if ":" in authority.host else authority.host
    _, peers = await resolve_and_validate(
        f"{host}:{authority.port}", allow_private_networks=True
    )
    return peers[0]


async def source_get(
    client: httpx.AsyncClient, url: str, *, headers=None, params=None
) -> httpx.Response:
    """Follow source redirects with the caller's configured total timeout."""
    configured = getattr(getattr(client, "timeout", None), "read", None)
    return await get_source(
        client,
        url,
        headers=headers,
        params=params,
        timeout=configured or 15,
        allow_private_origin=True,
    )


class SourceCurlOptions(TypedDict, total=False):
    proxy: str | None
    trust_env: bool
    curl_options: dict[CurlOpt, Any]


def source_curl_options(*, compatibility_proxy: str | None) -> SourceCurlOptions:
    """Build curl-cffi options, preserving the old proxy in default mode."""
    proxy_url = capture_egress_proxy_url()
    if proxy_url is not None:
        return {
            "proxy": proxy_url,
            "trust_env": False,
            "curl_options": {CurlOpt.NOPROXY: ""},
        }
    return {"proxy": compatibility_proxy}


def source_requests_session() -> Any | None:
    """Return a guarded requests session for a third-party downloader."""
    proxy_url = downloader_egress_proxy_url()
    if proxy_url is None:
        return None
    import requests

    session = requests.Session()
    session.trust_env = False
    session.proxies.update({"http": proxy_url, "https": proxy_url})
    return session


def scraper_api_uds_client(socket_path: str) -> httpx.AsyncClient:
    """Fixed ingress transport for the three-route scraper API socket."""
    if socket_path != _SCRAPER_API_SOCKET:
        raise SourceTransportConfigurationError("scraper-api-socket-invalid")
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(uds=_SCRAPER_API_SOCKET, retries=0),
        base_url="http://scraper.internal",
        trust_env=False,
    )


def trusted_control_httpx_client(
    *, service: str | None = None, **kwargs
) -> httpx.AsyncClient:
    """Create a fixed-control client, using a permissioned UDS in protected mode."""
    if "transport" in kwargs or "mounts" in kwargs:
        raise SourceTransportConfigurationError("custom-control-transport-forbidden")
    if protected_source_mode() or (service == "flare" and guarded_flare_control()):
        socket_path = _PROTECTED_CONTROL_SOCKETS.get(service or "")
        if socket_path is None:
            raise SourceTransportConfigurationError("trusted-control-service-invalid")
        kwargs["transport"] = httpx.AsyncHTTPTransport(uds=socket_path, retries=0)
    kwargs["trust_env"] = False
    return httpx.AsyncClient(**kwargs)


def protected_llm_control_mode() -> bool:
    """Whether fixed model calls are brokered over the trusted UDS route."""
    return bool(os.environ.get("LLM_CONTROL_SOCKET"))


def trusted_llm_httpx_client(kind: str, **kwargs) -> httpx.AsyncClient:
    """Create a fixed chat-completions client, brokered in protected mode."""
    if kind not in {"recovery", "captcha"}:
        raise SourceTransportConfigurationError("trusted-model-kind-invalid")
    if protected_llm_control_mode():
        socket_path = os.environ.get("LLM_CONTROL_SOCKET", _TRUSTED_LLM_SOCKET)
        if not socket_path.startswith("/") or "\x00" in socket_path:
            raise SourceTransportConfigurationError("trusted-model-socket-invalid")
        kwargs["transport"] = httpx.AsyncHTTPTransport(uds=socket_path, retries=0)
        kwargs["base_url"] = "http://llm-control"
    elif "transport" in kwargs or "mounts" in kwargs:
        raise SourceTransportConfigurationError("custom-model-transport-forbidden")
    kwargs["trust_env"] = False
    return httpx.AsyncClient(**kwargs)


def trusted_llm_endpoint(kind: str, base_url: str) -> str:
    if kind not in {"recovery", "captcha"}:
        raise SourceTransportConfigurationError("trusted-model-kind-invalid")
    if protected_llm_control_mode():
        return f"/{kind}/chat/completions"
    return f"{base_url.rstrip('/')}/chat/completions"


def trusted_llm_headers(kind: str, api_key: str | None) -> dict[str, str]:
    if kind not in {"recovery", "captcha"}:
        raise SourceTransportConfigurationError("trusted-model-kind-invalid")
    if protected_llm_control_mode() or not api_key:
        return {"Content-Type": "application/json"}
    return {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}


def trusted_llm_upstream_client(target_url: str, **kwargs) -> httpx.AsyncClient:
    """Route model traffic through its isolated, exact-authority gateway."""
    try:
        parsed = urlsplit(target_url)
    except ValueError as exc:
        raise SourceTransportConfigurationError("trusted-model-target-invalid") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise SourceTransportConfigurationError("trusted-model-target-invalid")
    # The model broker must never directly resolve or dial a private target.
    # The dedicated model egress gateway validates the configured authority,
    # resolves once, and dials the vetted numeric peer.
    proxy_url = model_egress_proxy_url()
    if not proxy_url:
        raise SourceTransportConfigurationError("model-egress-gateway-required")
    kwargs["follow_redirects"] = False
    if "transport" in kwargs or "mounts" in kwargs:
        raise SourceTransportConfigurationError("custom-model-transport-forbidden")
    kwargs["proxy"] = proxy_url
    kwargs["trust_env"] = False
    return httpx.AsyncClient(**kwargs)


def trusted_control_base_url(value: str, service: str) -> str:
    """Require fixed Compose control authorities in protected mode.

    This prevents source URLs or operator proxy settings from selecting the
    browser/Flare control authority. In the candidate composition these
    controls are reached through fixed permissioned Unix sockets; this URL
    validation remains compatibility-mode defense in depth.
    """
    if service not in _PROTECTED_CONTROL_BASES:
        raise SourceTransportConfigurationError("trusted-control-service-invalid")
    if not (
        protected_source_mode() or (service == "flare" and guarded_flare_control())
    ):
        return value.rstrip("/")
    hosts, port, path = _PROTECTED_CONTROL_BASES[service]
    try:
        parsed = urlsplit(value)
        parsed_port = parsed.port
    except ValueError as exc:
        raise SourceTransportConfigurationError("trusted-control-url-invalid") from exc
    if (
        parsed.scheme != "http"
        or parsed.hostname not in hosts
        or parsed_port != port
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path.rstrip("/") != path
        or parsed.query
        or parsed.fragment
    ):
        raise SourceTransportConfigurationError("trusted-control-url-invalid")
    return f"http://{parsed.hostname}:{port}{path}"


def require_unprotected_source_tool(tool_name: str) -> None:
    """Fail before dispatching a source fetch through an unqualified tool."""
    if protected_source_mode():
        raise ProtectedSourceToolUnavailableError(
            f"protected-source-tool-unavailable:{tool_name}"
        )
