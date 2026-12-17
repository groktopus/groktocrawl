"""Cross-boundary contracts for offline preservation and authenticated retrieval."""

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from agent.outputs.offline import Snapshot, build_bundle

from tests.service.test_cli import _cli_ns


@pytest.mark.asyncio
async def test_preservation_uses_same_response_only(monkeypatch):
    from scraper import fetch_tiers as tiers

    markup = "<html><article>" + "A retained sentence. " * 20 + "</article></html>"
    monkeypatch.setattr(tiers, "html_to_markdown", lambda _: "Extracted content. " * 20)
    reply = SimpleNamespace(
        status_code=200,
        headers={"content-type": "text/html"},
        text=markup,
        url="https://example.org/resolved",
    )
    client = SimpleNamespace(get=AsyncMock(return_value=reply))
    url = "https://example.org/page"
    baseline = await tiers.fetch_via_content_negotiation(url, client)
    captured = {}
    token = tiers.preservation.set(captured)
    try:
        selected = await tiers.fetch_via_content_negotiation(url, client)
        assert client.get.await_count == 2
        assert baseline == selected
        assert captured == {
            "html": markup,
            "markdown": selected["markdown"],
            "final_url": reply.url,
        }
        assert "html" not in selected
        captured.clear()
        reply.text = markup * 2000
        await tiers.fetch_via_content_negotiation(url, client)
        assert not captured
    finally:
        tiers.preservation.reset(token)


def test_cli_download_verifies_and_publishes_atomically(monkeypatch, tmp_path):
    import requests

    identity = str(uuid4())
    data = build_bundle([Snapshot("one", "https://example.org", None, "Evidence")])
    dest = tmp_path / "archive.zip"
    client = _cli_ns["Client"](server="http://test")
    status = {
        "delivery": "available",
        "size": len(data),
        "digest": hashlib.sha256(data).hexdigest(),
    }
    monkeypatch.setattr(client, "_request", lambda *args: status)
    monkeypatch.setenv("GROKTOCRAWL_API_KEY", "fixture")

    def respond(*args, **kwargs):
        assert not kwargs["allow_redirects"] and kwargs["stream"]
        response = requests.Response()
        response.status_code = 200
        response._content = data
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests, "get", respond)
    client.save_export(identity, str(dest))
    assert dest.read_bytes() == data
    with pytest.raises(FileExistsError):
        client.save_export(identity, str(dest))
    status["digest"] = "0" * 64
    with pytest.raises(SystemExit):
        client.save_export(identity, str(tmp_path / "corrupt.zip"))
    assert list(tmp_path.iterdir()) == [dest]
