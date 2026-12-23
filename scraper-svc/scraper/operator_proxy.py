"""Use a vetted numeric tunnel with an operator's existing source proxy."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from urllib.parse import urlsplit

from curl_cffi import requests

from common.capture_destination import (
    DestinationAuthority,
    DestinationConnectionError,
    DestinationDeniedError,
    DestinationError,
    IPAddress,
)

from .settings import load_settings
from .source_content import is_binary_content_type
from .source_http import SourceTransportConfigurationError

_MAX_RESPONSE_METADATA = 64 * 1024


class SourceResponseTooLargeError(DestinationError):
    code = "source-response-too-large"

    def __init__(self, limit: int) -> None:
        self.detail = (
            f"The source proxy returned more than {limit} bytes of text. "
            "Adjust SCRAPER_PROXY_MAX_TEXT_BYTES for this deployment."
        )
        super().__init__()


class OperatorProxyResponse(requests.Response):
    source_body_size: int = 0


def source_body_size(response: requests.Response) -> int:
    if isinstance(response, OperatorProxyResponse):
        return response.source_body_size
    return len(response.content)


def validate_operator_proxy(value: str) -> str:
    """Accept only explicitly configured network proxies."""
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise SourceTransportConfigurationError(
            "operator-source-proxy-invalid"
        ) from exc
    if (
        parsed.scheme not in {"http", "https", "socks5", "socks5h"}
        or not parsed.hostname
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or port == 0
        or any(char.isspace() or ord(char) < 32 or char in "\\\x7f" for char in value)
    ):
        raise SourceTransportConfigurationError("operator-source-proxy-invalid")
    return value


def _curl_config_value(value: str) -> str:
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise DestinationDeniedError()
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


async def _capture_output(stream: asyncio.StreamReader, limit: int) -> bytes:
    output = bytearray()
    while chunk := await stream.read(min(65536, limit - len(output) + 1)):
        output.extend(chunk)
        if len(output) > limit:
            raise DestinationConnectionError()
    return bytes(output)


async def _retain_bounded_body(
    stream: asyncio.StreamReader, limit: int
) -> tuple[bytes, int]:
    data = bytearray()
    size = 0
    while chunk := await stream.read(65536):
        size += len(chunk)
        if remaining := limit - len(data):
            data.extend(chunk[:remaining])
    return bytes(data), size


async def _discard_pipe(stream: asyncio.StreamReader) -> None:
    while await stream.read(65536):
        pass


async def fetch_through_operator_proxy(
    method: str,
    url: str,
    authority: DestinationAuthority,
    peer: IPAddress,
    proxy: str,
    headers: dict[str, str] | None = None,
) -> requests.Response:
    """Tunnel one request. The original URL controls HTTP Host and TLS identity."""
    peer_host = f"[{peer}]" if peer.version == 6 else str(peer)
    # This process handles exactly one URL, so the CONNECT_TO rule can match
    # any original authority while leaving Host and TLS identity untouched.
    config = [
        "silent",
        "globoff",
        "compressed",
        "proxytunnel",
        'noproxy = ""',
        'proto = "=http,https"',
        f"url = {_curl_config_value(url)}",
        f"proxy = {_curl_config_value(proxy)}",
        f'connect-to = "::{peer_host}:{authority.port}"',
        'write-out = "%{stderr}%{response_code} %{header_json}"',
    ]
    if method == "head":
        config.append("head")
    for name, value in (headers or {}).items():
        if name.lower() in {
            "accept",
            "user-agent",
            "if-none-match",
            "if-modified-since",
        }:
            config.append(f"header = {_curl_config_value(f'{name}: {value}')}")
    try:
        # -q must be first to bypass every curlrc. Secrets and URL are
        # available to curl only through stdin, and ambient proxies are absent.
        process = await asyncio.create_subprocess_exec(
            "/usr/bin/curl",
            "-q",
            "--config",
            "-",
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise SourceTransportConfigurationError(
            "operator-source-proxy-unavailable"
        ) from exc

    assert (
        process.stdin is not None
        and process.stdout is not None
        and process.stderr is not None
    )
    text_limit = load_settings().scraper_proxy_max_text_bytes
    body_reader = asyncio.create_task(_retain_bounded_body(process.stdout, text_limit))
    meta_reader = asyncio.create_task(
        _capture_output(process.stderr, _MAX_RESPONSE_METADATA)
    )
    try:
        process.stdin.write(("\n".join(config) + "\n").encode())
        await process.stdin.drain()
        process.stdin.close()
        (body, size), metadata = await asyncio.gather(body_reader, meta_reader)
        if await process.wait() != 0:
            raise DestinationConnectionError()
        status, separator, raw_headers = metadata.partition(b" ")
        if not separator or len(status) != 3 or not status.isdigit():
            raise DestinationConnectionError()
        response = OperatorProxyResponse()
        response.status_code = int(status)
        response.url = url
        response.headers = requests.Headers(
            [
                (name, value)
                for name, values in json.loads(raw_headers).items()
                for value in values
            ]
        )
        if method != "head":
            response.source_body_size = size
            if size > text_limit and status == b"200":
                if not is_binary_content_type(response.headers.get("content-type", "")):
                    raise SourceResponseTooLargeError(text_limit)
            else:
                response.content = body
        return response
    except (OSError, TypeError, ValueError) as exc:
        raise DestinationConnectionError() from exc
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        body_reader.cancel()
        meta_reader.cancel()
        await asyncio.gather(body_reader, meta_reader, return_exceptions=True)
        # A canceled reader can leave a pipe paused above its high-water
        # mark. Drain the killed process's remaining bytes before wait().
        await asyncio.gather(
            _discard_pipe(process.stdout), _discard_pipe(process.stderr)
        )
        await process.wait()
