"""Verify the agent's source policies using only controlled DNS and HTTP fixtures."""

import asyncio
import socket
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import pytest_asyncio
from agent import llmstxt, monitor, webhook
from agent.crawl_audit import Evidence
from agent.crawler import CrawlEngine, CrawlOptions, fetch_html
from agent.discovery import DiscoveryClient
from agent.scraper_client import ScraperClient
from agent.semantic_client import SemanticClient
from agent.sitemap_parser import SitemapParser

from common.capture_destination import DestinationDeniedError
from common.service_auth import SERVICE_AUTH_HEADER
from common.source_http import SourceHTTPTransport

pytestmark = pytest.mark.asyncio
PUBLIC = "8.8.8.8"


def dns_records(*addresses):
    return [
        (socket.AF_INET6 if ":" in addr else socket.AF_INET, 1, 6, "", (addr, 80))
        for addr in addresses
    ]


@pytest_asyncio.fixture
async def network(monkeypatch):
    public_answer = dns_records(PUBLIC)
    dns = AsyncMock(return_value=public_answer)
    send = AsyncMock()
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.delenv("MAP_ALLOW_TEST_SITE", raising=False)
    return dns, send


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ConnectTimeout])
async def test_source_http_tries_another_vetted_peer_before_dispatch(network, failure):
    dns, send = network
    ipv6 = "2606:4700:4700::1111"
    dns.return_value = dns_records(ipv6, PUBLIC)
    send.side_effect = [failure("peer unavailable"), httpx.Response(200)]
    url = "https://site.test:8443/post"
    async with httpx.AsyncClient(transport=SourceHTTPTransport()) as client:
        result = await client.post(url, content=b"fixture")

    assert result.status_code == 200
    assert str(result.request.url) == url
    dns.assert_awaited_once()
    attempts = [call.args[0] for call in send.await_args_list]
    assert [request.url.host for request in attempts] == [ipv6, PUBLIC]
    assert all(request.url.port == 8443 for request in attempts)
    assert all(request.headers["host"] == "site.test:8443" for request in attempts)
    assert all(
        request.extensions["sni_hostname"] == "site.test" for request in attempts
    )
    assert await attempts[-1].aread() == b"fixture"


@pytest.mark.parametrize(
    "failure", [httpx.WriteError, httpx.ReadError, httpx.RemoteProtocolError]
)
async def test_source_http_never_replays_after_dispatch_may_have_started(
    network, failure
):
    dns, send = network
    dns.return_value = dns_records(PUBLIC, "8.8.4.4")
    send.side_effect = failure("fixture response interrupted")
    async with httpx.AsyncClient(transport=SourceHTTPTransport()) as client:
        with pytest.raises(failure):
            await client.post("https://site.test/post", content=b"fixture")

    send.assert_awaited_once()


async def test_denied_homepage_stops_before_scraper_rpc(monkeypatch, network):
    _, send = network
    summarize = AsyncMock()
    monkeypatch.setattr(llmstxt, "extract_title_and_description", summarize)
    with pytest.raises(DestinationDeniedError):
        await llmstxt.generate_llmstxt("http://100.64.0.1/")
    send.assert_not_called()
    summarize.assert_not_called()


async def test_metadata_terminal_size_failure_stops_before_full_scrape(network):
    _, send = network
    send.return_value = httpx.Response(
        413, json={"success": False, "error_code": "SOURCE_RESPONSE_TOO_LARGE"}
    )
    with pytest.raises(DestinationDeniedError):
        await llmstxt.extract_title_and_description(
            "https://site.test", "http://scraper-svc:8001"
        )
    send.assert_awaited_once()
    assert send.call_args.args[0].url.path == "/scrape/meta"


async def test_scraper_terminal_size_failure_stops_before_browser_fallback(network):
    _, send = network
    send.return_value = httpx.Response(
        413, json={"success": False, "error_code": "SOURCE_RESPONSE_TOO_LARGE"}
    )
    scraper = ScraperClient()
    try:
        result = await scraper.scrape_with_fallback("https://site.test")
    finally:
        await scraper.close()
    assert result["error_code"] == "SOURCE_RESPONSE_TOO_LARGE"
    send.assert_awaited_once()


async def test_robots_redirect_denial_does_not_probe_fallbacks(network):
    dns, send = network
    dns.side_effect = [dns_records(PUBLIC), dns_records(PUBLIC, "fd00::1")]
    send.return_value = httpx.Response(302, headers={"location": "/next"})
    assert await SitemapParser().get_urls("https://site.test") == []
    send.assert_awaited_once()


async def test_injected_sitemap_transport_enforces_cross_host_policy(network):
    dns, _ = network

    async def resolve(host, *_args, **_kwargs):
        return dns_records("fd00::1") if host == "denied.test" else dns_records(PUBLIC)

    dns.side_effect = resolve
    requests = []

    def document(body):
        return httpx.Response(200, stream=httpx.ByteStream(body.encode()))

    def wire(request):
        assert request.url.host == PUBLIC
        requests.append(request.headers["Host"])
        if request.url.path == "/robots.txt":
            return document("Sitemap: https://site.test/index.xml")
        if request.url.path == "/index.xml":
            return document(
                "<sitemapindex>"
                "<sitemap><loc>https://denied.test/map.xml</loc></sitemap>"
                "<sitemap><loc>https://cdn.test/map.xml</loc></sitemap>"
                "</sitemapindex>"
            )
        return document(
            "<urlset><url><loc>https://site.test/public</loc></url></urlset>"
        )

    async with DiscoveryClient(transport=httpx.MockTransport(wire)) as client:
        assert await SitemapParser(client=client).get_urls("https://site.test") == [
            "https://site.test/public"
        ]
    assert requests == ["site.test", "site.test", "cdn.test"]


async def test_crawl_sitemap_preserves_http_port_and_unlimited_mode(network):
    requests = []

    def wire(request):
        requests.append((request.url.scheme, request.headers["host"], request.url.path))
        if request.url.path == "/robots.txt":
            body = (
                b"Sitemap: http://site.test:8080/sitemap.xml\n"
                b"Sitemap: http://site.test:8080/incomplete.xml\n"
            )
        elif request.url.path == "/incomplete.xml":
            body = b"<urlset>"
        else:
            body = b"<urlset><url><loc>http://site.test:8080/page</loc></url></urlset>"
        return httpx.Response(200, stream=httpx.ByteStream(body))

    async with DiscoveryClient(transport=httpx.MockTransport(wire)) as client:
        engine = CrawlEngine(
            AsyncMock(), options=CrawlOptions(max_pages=0, sitemap_mode="only")
        )
        engine._html_client = client
        assert await engine._fetch_sitemap_urls("http://site.test:8080/start") == [
            "http://site.test:8080/page"
        ]
        assert engine._outcome_summary()["sitemap_omissions"] == [
            "sitemap_document_rejected"
        ]
    assert requests == [
        ("http", "site.test:8080", "/robots.txt"),
        ("http", "site.test:8080", "/sitemap.xml"),
        ("http", "site.test:8080", "/incomplete.xml"),
    ]


@pytest.mark.parametrize(
    "unavailable,error_code",
    [
        (False, "PRIVATE_URL_BLOCKED"),
        (True, "SOURCE_DESTINATION_VALIDATION_UNAVAILABLE"),
    ],
)
async def test_warm_crawl_cache_rechecks_destination(network, unavailable, error_code):
    dns, send = network
    if unavailable:
        dns.side_effect = socket.gaierror("fixture DNS failure")
    else:
        dns.return_value = dns_records(PUBLIC, "fd00::1")
    scraper = AsyncMock()
    cache = Mock()
    cache.check_cache.return_value = (
        True,
        {"success": True, "data": {"markdown": "WITHHELD_FIXTURE"}},
        None,
    )
    engine = CrawlEngine(
        scraper,
        options=CrawlOptions(
            audit=True, sitemap_mode="skip", scrape_options={"maxAge": 1000}
        ),
        crawl_cache=cache,
    )
    result = await engine.run("https://site.test")
    assert result.pages == []
    assert [error["error_code"] for error in result.errors] == [error_code]
    assert result.audit is not None
    assert "WITHHELD_FIXTURE" not in result.audit
    scraper.scrape.assert_not_called()
    send.assert_not_called()


async def test_standalone_html_discovery_does_not_return_unsuccessful_response(network):
    _, send = network
    send.return_value = httpx.Response(404, text="Not present")
    assert await fetch_html("https://site.test/missing") is None
    send.assert_awaited_once()


async def test_crawl_preserves_scraped_page_when_discovery_is_denied(network):
    dns, send = network
    dns.side_effect = [dns_records(PUBLIC), dns_records("fd00::1")]
    send.return_value = httpx.Response(302, headers={"location": "https://denied.test"})
    scraper = AsyncMock()
    scraper.scrape.return_value = {"success": True, "data": {"markdown": "Captured"}}
    engine = CrawlEngine(scraper, options=CrawlOptions(sitemap_mode="skip"))

    result = await engine.run("https://site.test/")

    assert [page["markdown"] for page in result.pages] == ["Captured"]
    scraper.scrape.assert_awaited_once()
    send.assert_awaited_once()
    assert [call.args[0] for call in dns.await_args_list] == [
        "site.test",
        "denied.test",
    ]


async def test_crawl_audit_preserves_public_evidence_when_child_redirect_is_denied(
    network,
):
    dns, send = network
    root = "https://site.test/"
    child = root + "child"
    denied = "https://denied.test/withheld-destination"
    restricted_title = "WITHHELD_REDIRECT_METADATA"
    dns.side_effect = [
        dns_records(PUBLIC),
        dns_records(PUBLIC),
        DestinationDeniedError(),
    ]
    send.side_effect = [
        httpx.Response(
            200,
            stream=httpx.ByteStream(
                b'<title>Public root</title><h1>Public heading</h1><a href="/child">Child</a>'
            ),
        ),
        httpx.Response(
            302,
            headers={"Location": denied},
            text=f"<title>{restricted_title}</title>",
        ),
    ]
    scraper = AsyncMock()
    scraper.scrape.side_effect = [
        {"success": True, "data": {"markdown": "Root scrape"}},
        {"success": True, "data": {"markdown": "Child scrape"}},
    ]
    engine = CrawlEngine(
        scraper,
        options=CrawlOptions(audit=True, sitemap_mode="skip", max_concurrency=1),
    )

    result = await engine.run(root)

    assert [page["url"] for page in result.pages] == [root, child]
    assert [call.args[0] for call in dns.await_args_list] == [
        "site.test",
        "site.test",
        "denied.test",
    ]
    assert [
        (call.args[0].headers["Host"], call.args[0].url.path)
        for call in send.await_args_list
    ] == [
        ("site.test", "/"),
        ("site.test", "/child"),
    ]

    assert result.audit is not None
    assert "denied.test" not in result.audit
    assert "withheld-destination" not in result.audit
    assert restricted_title not in result.audit
    rows = {row.url: row for row in Evidence.model_validate_json(result.audit).pages}
    assert set(rows) == {root, child}
    assert rows[root].status == 200
    assert rows[root].metadata_source == "discovery"
    assert rows[root].title == "Public root"
    assert [heading.text for heading in rows[root].headings] == ["Public heading"]
    assert [link.url for link in rows[root].links] == [child]
    assert rows[child].outcome == "retained"
    assert rows[child].status is None
    assert rows[child].final_url is None
    assert rows[child].redirects is None
    assert rows[child].metadata_source is None
    assert rows[child].omissions == ["markup_unavailable"]


async def test_cancelled_sitemap_discovery_closes_client(network):
    _, send = network
    started = asyncio.Event()

    async def blocked(_request):
        started.set()
        await asyncio.Future()

    send.side_effect = blocked
    scraper = AsyncMock()
    engine = CrawlEngine(scraper)
    discovery = DiscoveryClient()
    engine._html_client = discovery

    async with asyncio.timeout(2):
        running = asyncio.create_task(engine.run("https://site.test/"))
        await started.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    assert discovery.is_closed
    scraper.scrape.assert_not_called()


async def test_sitemap_failure_retains_html_discovery(monkeypatch, network):
    _, send = network
    send.return_value = httpx.Response(
        200, stream=httpx.ByteStream(b"<title>Fixture</title>")
    )
    scraper = AsyncMock()
    scraper.scrape.return_value = {"success": True, "data": {"markdown": "Captured"}}
    engine = CrawlEngine(scraper, options=CrawlOptions(audit=True))
    sitemap = AsyncMock(side_effect=RuntimeError("fixture sitemap failure"))
    monkeypatch.setattr(engine, "_fetch_sitemap_urls", sitemap)

    result = await engine.run("https://site.test/")

    assert [page["markdown"] for page in result.pages] == ["Captured"]
    assert result.outcome_summary["sitemap_omissions"] == ["sitemap_discovery_failed"]
    send.assert_awaited_once()


async def test_crawl_skips_terminal_sitemap_entry_without_retry(monkeypatch, network):
    _, send = network
    send.return_value = httpx.Response(
        200, stream=httpx.ByteStream(b"<title>Fixture</title>")
    )
    root, child = "https://site.test/", "https://site.test/denied"
    scraper = AsyncMock()

    async def scrape(url, **_kwargs):
        if url == child:
            return {
                "success": False,
                "error_code": "PRIVATE_URL_BLOCKED",
                "error": "Denied",
            }
        return {"success": True, "data": {"markdown": "Captured"}}

    scraper.scrape.side_effect = scrape
    engine = CrawlEngine(scraper, options=CrawlOptions(audit=True, max_concurrency=1))
    monkeypatch.setattr(engine, "_fetch_sitemap_urls", AsyncMock(return_value=[child]))

    result = await engine.run(root)

    assert [call.args[0] for call in scraper.scrape.await_args_list] == [child, root]
    assert [page["url"] for page in result.pages] == [root]
    assert [error["url"] for error in result.errors] == [child]
    send.assert_awaited_once()


async def test_recorded_webhook_rechecks_at_dispatch(monkeypatch, network):
    dns, send = network
    monkeypatch.setattr(webhook, "validate_outbound_webhook_url", lambda _url: None)
    dns.return_value = dns_records("fd00::1")
    result = await webhook.deliver_recorded_webhook("https://hook.test", b"{}")
    assert result == "rejected"
    send.assert_not_called()


async def test_public_recorded_webhook_uses_numeric_peer(monkeypatch, network):
    _, send = network
    monkeypatch.setattr(webhook, "validate_outbound_webhook_url", lambda _url: None)
    monkeypatch.setenv("HTTPS_PROXY", "http://unused.test:8080")
    send.return_value = httpx.Response(204)
    result = await webhook.deliver_recorded_webhook("https://hook.test", b"{}")
    assert result == "delivered"
    request = send.call_args.args[0]
    assert request.url.host == PUBLIC
    assert request.headers["Host"] == request.extensions["sni_hostname"] == "hook.test"


async def test_monitor_keeps_scraper_rpc_separate_from_notification(
    monkeypatch, network, tmp_path
):
    dns, send = network
    credential = tmp_path / "scraper-token"
    credential.write_text("a" * 64)
    monkeypatch.setenv("SCRAPER_SERVICE_TOKEN_FILE", str(credential))
    monkeypatch.delenv("SCRAPER_URL", raising=False)
    monkeypatch.setattr(
        monitor, "ensure_deliverable_webhook_destination", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(monitor, "save_monitor", Mock())
    monkeypatch.setattr(monitor, "_store_check", Mock())
    dns.return_value = dns_records("fd00::1")
    send.return_value = httpx.Response(
        200, json={"success": True, "data": {"markdown": "new"}}
    )
    monkeypatch.setattr(
        monitor,
        "get_monitor",
        Mock(
            return_value={
                "url": "https://site.test",
                "last_content": "old",
                "webhook": "https://hook.test",
                "scraper_url": "http://stale-config.test",
            }
        ),
    )
    result = await monitor.run_monitor(
        "monitor-fixture", scraper_url="http://trusted-scraper.test:8001"
    )
    assert result["changed"] is True
    send.assert_awaited_once()
    request = send.call_args.args[0]
    assert request.url.host == "trusted-scraper.test"
    assert request.headers[SERVICE_AUTH_HEADER] == "a" * 64


async def test_agent_clients_use_distinct_service_credentials(
    monkeypatch, network, tmp_path
):
    _, send = network
    for service, token in (("scraper", "a" * 64), ("semantic", "b" * 64)):
        credential = tmp_path / service
        credential.write_text(token)
        monkeypatch.setenv(f"{service.upper()}_SERVICE_TOKEN_FILE", str(credential))
    monkeypatch.setenv("HTTPS_PROXY", "http://unused.test:8080")
    send.side_effect = [
        httpx.Response(200, json={"success": True, "data": {"markdown": "fixture"}}),
        httpx.Response(200, json={"embeddings": [[0.5]]}),
    ]
    scraper = ScraperClient()
    semantic = SemanticClient()
    try:
        assert (await scraper.scrape("https://site.test"))["success"]
        assert await semantic.embed(["fixture"]) == [[0.5]]
    finally:
        await scraper.close()
        await semantic.close()
    requests = [call.args[0] for call in send.await_args_list]
    assert [
        (request.url.host, request.headers[SERVICE_AUTH_HEADER]) for request in requests
    ] == [
        ("scraper-svc", "a" * 64),
        ("semantic-svc", "b" * 64),
    ]


async def test_outbox_closes_callback_without_reading(monkeypatch, network):
    _, send = network
    monkeypatch.setattr(
        webhook, "ensure_deliverable_webhook_destination", AsyncMock(return_value=True)
    )

    class UnreadBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            pytest.fail("callback body must not be consumed")
            yield b""

    response = httpx.Response(202, stream=UnreadBody())
    send.return_value = response
    event = {
        "url": "https://hook.test/",
        "webhookId": "fixture",
        "body": "{}",
        "headers": {},
    }
    assert await webhook._send_outbox_event(event, "job") == "delivered"
    assert response.is_closed
    send.assert_awaited_once()


@pytest.mark.parametrize("status", [206, 404])
async def test_buffered_discovery_retains_bounded_non_success_body(network, status):
    _, send = network
    send.return_value = httpx.Response(status, stream=httpx.ByteStream(b"fixture"))
    async with DiscoveryClient() as client:
        response = await client.fetch("https://site.test/")
    assert response.status_code == status
    assert response.content == b"fixture"


async def test_discovery_preserves_wire_metadata_after_decoding(network):
    import gzip

    _, send = network
    wire = gzip.compress("café".encode("latin1"))
    headers = {
        "content-encoding": "gzip",
        "content-length": str(len(wire)),
        "content-type": "text/html; charset=iso-8859-1",
        "etag": '"fixture"',
        "retry-after": "30",
    }
    send.return_value = httpx.Response(
        200, headers=headers, stream=httpx.ByteStream(wire)
    )
    async with DiscoveryClient() as client:
        response = await client.fetch("https://site.test/")
    assert response.text == "café"
    assert response.headers == httpx.Headers(headers)
