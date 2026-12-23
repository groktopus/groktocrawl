"""Unit tests for SitemapParser in agent-svc/agent/sitemap_parser.py.

Covers:
- Basic XML sitemap parsing (<urlset>)
- Sitemap index file parsing (<sitemapindex>) with recursion
- Gzipped sitemap decompression
- Malformed XML handling
- 404 / 5xx sitemap URL handling
- Connection error handling
- Common path fallback (robots.txt → /sitemap.xml)
- robots.txt Sitemap directive discovery
- Text sitemap detection (unsupported)
- Empty sitemap handling
- Non-HTTP URL filtering
- get_urls with limit enforcement
- Nested sitemap index depth limit
"""

from __future__ import annotations

import asyncio
import gzip
from unittest.mock import AsyncMock

import httpx
import pytest
from agent.discovery import DiscoveryClient
from agent.sitemap_parser import SitemapLimits, SitemapParser

# ── Fixtures ─────────────────────────────────────────────────────


@pytest.fixture
def xml_sitemap() -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/</loc></url>
  <url><loc>https://example.com/about</loc></url>
  <url><loc>https://example.com/pricing</loc></url>
  <url><loc>https://example.com/blog/post-1</loc></url>
  <url><loc>https://example.com/contact</loc></url>
</urlset>"""


@pytest.fixture
def sitemap_index() -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.com/sitemap1.xml</loc></sitemap>
  <sitemap><loc>https://example.com/sitemap2.xml</loc></sitemap>
</sitemapindex>"""


@pytest.fixture
def child_sitemap1() -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/page1</loc></url>
  <url><loc>https://example.com/page2</loc></url>
</urlset>"""


@pytest.fixture
def child_sitemap2() -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/page3</loc></url>
  <url><loc>https://example.com/page4</loc></url>
</urlset>"""


@pytest.fixture
def empty_sitemap() -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
</urlset>"""


def _mock_response(
    content: bytes | str,
    status_code: int = 200,
    content_type: str = "application/xml",
    content_encoding: str | None = None,
) -> httpx.Response:
    """Create a response with an unread bounded fixture stream."""
    if isinstance(content, str):
        content = content.encode("utf-8")
    headers = {"content-type": content_type}
    if content_encoding:
        headers["content-encoding"] = content_encoding
    return httpx.Response(
        status_code,
        request=httpx.Request("GET", "https://example.com/"),
        headers=headers,
        stream=httpx.ByteStream(content),
    )


def _mock_gzipped_response(
    xml: str,
    status_code: int = 200,
    content_type: str = "application/xml",
) -> httpx.Response:
    """Create a mock gzipped httpx.Response."""
    compressed = gzip.compress(xml.encode("utf-8"))
    return _mock_response(
        compressed,
        status_code=status_code,
        content_type=content_type,
        content_encoding="gzip",
    )


# ── Basic URL set parsing tests ─────────────────────────────────


class TestParseUrlSet:
    """Tests for parsing a basic <urlset> sitemap."""

    @pytest.mark.asyncio
    async def test_parse_basic_sitemap(self, xml_sitemap):
        """A standard <urlset> sitemap is parsed correctly."""
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.return_value = _mock_response(xml_sitemap)

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml")

        assert len(urls) == 5
        assert "https://example.com/" in urls
        assert "https://example.com/about" in urls
        assert "https://example.com/pricing" in urls
        assert "https://example.com/blog/post-1" in urls
        assert "https://example.com/contact" in urls

    @pytest.mark.asyncio
    async def test_parse_empty_sitemap(self, empty_sitemap):
        """An empty <urlset> returns an empty list."""
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.return_value = _mock_response(empty_sitemap)

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml")

        assert urls == []

    @pytest.mark.asyncio
    async def test_parse_malformed_xml(self):
        """Malformed XML logs a warning and returns empty list."""
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.return_value = _mock_response("This is not XML at all")

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml")

        assert urls == []

    @pytest.mark.asyncio
    async def test_parse_non_http_urls_filtered(self):
        """Non-HTTP URLs in sitemaps are filtered out."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/page1</loc></url>
  <url><loc>ftp://files.example.com/file</loc></url>
  <url><loc>mailto:admin@example.com</loc></url>
  <url><loc>https://example.com/page2</loc></url>
</urlset>"""
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.return_value = _mock_response(xml)

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml")

        assert len(urls) == 2
        assert "https://example.com/page1" in urls
        assert "https://example.com/page2" in urls
        assert "ftp://files.example.com/file" not in urls
        assert "mailto:admin@example.com" not in urls


# ── Sitemap index parsing tests ─────────────────────────────────


class TestSitemapIndex:
    """Tests for recursive sitemap index parsing."""

    @pytest.mark.asyncio
    async def test_parse_sitemap_index(
        self, sitemap_index, child_sitemap1, child_sitemap2
    ):
        """A sitemap index file is recursively parsed."""
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "sitemap_index.xml" in url:
                return _mock_response(sitemap_index)
            elif "sitemap1.xml" in url:
                return _mock_response(child_sitemap1)
            elif "sitemap2.xml" in url:
                return _mock_response(child_sitemap2)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap_index.xml")

        assert len(urls) == 4
        assert "https://example.com/page1" in urls
        assert "https://example.com/page2" in urls
        assert "https://example.com/page3" in urls
        assert "https://example.com/page4" in urls

    @pytest.mark.asyncio
    async def test_sitemap_index_depth_limit(self, child_sitemap1, child_sitemap2):
        """Deeply nested sitemap indexes are limited by max_recursion_depth."""
        # Create index files that reference each other circularly
        nested_index1 = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.com/nested2.xml</loc></sitemap>
</sitemapindex>"""
        nested_index2 = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.com/sitemap1.xml</loc></sitemap>
</sitemapindex>"""

        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "nested1.xml" in url:
                return _mock_response(nested_index1)
            elif "nested2.xml" in url:
                return _mock_response(nested_index2)
            elif "sitemap1.xml" in url:
                return _mock_response(child_sitemap1)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(
            client=mock_client,
            max_recursion_depth=1,
        )
        urls = await parser.parse_sitemap_url("https://example.com/nested1.xml")

        # With max_recursion_depth=1, nested2.xml should be allowed
        # but sitemap1.xml from nested2.xml should exceed depth limit
        # Wait: depth starts at 0. When parsing nested1.xml (depth=0),
        # it finds nested2.xml. We call _parse_sitemap(nested2.xml, depth=1).
        # That's depth=1, which is <= max_recursion_depth=1.
        # Then nested2.xml finds sitemap1.xml. We call _parse_sitemap(sitemap1.xml, depth=2).
        # depth=2 > max_recursion_depth=1, so sitemap1.xml is NOT parsed.
        # So urls should be empty.
        assert len(urls) == 0

    @pytest.mark.asyncio
    async def test_sitemap_index_deduplication(self, child_sitemap1):
        """Same child sitemap referenced twice is only parsed once."""
        sitemap_index_dup = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.com/sitemap1.xml</loc></sitemap>
  <sitemap><loc>https://example.com/sitemap1.xml</loc></sitemap>
</sitemapindex>"""

        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "sitemap_index_dup.xml" in url:
                return _mock_response(sitemap_index_dup)
            elif "sitemap1.xml" in url:
                return _mock_response(child_sitemap1)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url(
            "https://example.com/sitemap_index_dup.xml"
        )

        assert len(urls) == 2
        assert "https://example.com/page1" in urls
        assert "https://example.com/page2" in urls


# ── Gzip tests ──────────────────────────────────────────────────


class TestGzipSitemaps:
    """Tests for gzipped sitemaps."""

    @pytest.mark.asyncio
    async def test_gzip_content_encoding(self, xml_sitemap):
        """Sitemaps with Content-Encoding: gzip are decompressed."""
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.return_value = _mock_gzipped_response(xml_sitemap)

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml")

        assert len(urls) == 5
        assert "https://example.com/about" in urls

    @pytest.mark.asyncio
    async def test_gzip_with_gz_extension(self, xml_sitemap):
        """Sitemaps with .xml.gz extension are decompressed."""
        compressed = gzip.compress(xml_sitemap.encode("utf-8"))
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.return_value = _mock_response(
            compressed,
            content_type="application/gzip",
        )

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml.gz")

        assert len(urls) == 5
        assert "https://example.com/pricing" in urls


# ── Error handling tests ────────────────────────────────────────


class TestErrorHandling:
    """Tests for graceful error handling."""

    @pytest.mark.asyncio
    async def test_404_returns_empty(self):
        """A sitemap returning 404 returns an empty list."""
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.return_value = _mock_response("Not Found", status_code=404)

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml")

        assert urls == []

    @pytest.mark.asyncio
    async def test_500_returns_empty(self):
        """A sitemap returning 500 returns an empty list."""
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.return_value = _mock_response("Server Error", status_code=500)

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml")

        assert urls == []

    @pytest.mark.asyncio
    async def test_connection_error_returns_empty(self):
        """A connection error when fetching sitemap returns empty."""
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.side_effect = httpx.ConnectError("Connection refused")

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml")

        assert urls == []

    @pytest.mark.asyncio
    async def test_timeout_returns_empty(self):
        """A timeout fetching sitemap returns empty."""
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.side_effect = httpx.TimeoutException("Timeout after 15s")

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.xml")

        assert urls == []

    @pytest.mark.asyncio
    async def test_text_sitemap_unsupported(self):
        """A plain text sitemap is detected and returns empty."""
        text_sitemap = "https://example.com/page1\nhttps://example.com/page2\n"
        mock_client = AsyncMock(spec=DiscoveryClient)
        mock_client.fetch.return_value = _mock_response(
            text_sitemap,
            content_type="text/plain",
        )

        parser = SitemapParser(client=mock_client)
        urls = await parser.parse_sitemap_url("https://example.com/sitemap.txt")

        assert urls == []


# ── get_urls integration tests ──────────────────────────────────


class TestGetUrls:
    """Tests for the full get_urls() flow."""

    @pytest.mark.asyncio
    async def test_get_urls_from_robots_txt(self, xml_sitemap):
        """get_urls discovers sitemaps from robots.txt first."""
        robots_txt = "User-agent: *\nSitemap: https://example.com/sitemap.xml\n"
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "robots.txt" in url:
                return _mock_response(robots_txt)
            elif "sitemap.xml" in url:
                return _mock_response(xml_sitemap)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.get_urls("example.com")

        assert len(urls) == 5
        assert "https://example.com/" in urls
        assert "https://example.com/about" in urls

    @pytest.mark.asyncio
    async def test_get_urls_fallback_to_common_paths(self, xml_sitemap):
        """get_urls falls back to common paths when robots.txt has no sitemap directives."""
        robots_txt = "User-agent: *\nDisallow: /admin/\n"
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "robots.txt" in url:
                return _mock_response(robots_txt)
            elif "sitemap.xml" in url:
                return _mock_response(xml_sitemap)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.get_urls("example.com")

        assert len(urls) == 5
        assert "https://example.com/" in urls

    @pytest.mark.asyncio
    async def test_get_urls_robots_txt_404_falls_back(self, xml_sitemap):
        """get_urls falls back to common paths when robots.txt is 404."""
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "robots.txt" in url:
                return _mock_response("Not Found", status_code=404)
            elif "sitemap.xml" in url:
                return _mock_response(xml_sitemap)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.get_urls("example.com")

        assert len(urls) == 5

    @pytest.mark.asyncio
    async def test_get_urls_with_limit(self, xml_sitemap):
        """get_urls respects the limit parameter."""
        robots_txt = "User-agent: *\nSitemap: https://example.com/sitemap.xml\n"
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "robots.txt" in url:
                return _mock_response(robots_txt)
            elif "sitemap.xml" in url:
                return _mock_response(xml_sitemap)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.get_urls("example.com", limit=3)

        assert len(urls) == 3

    @pytest.mark.asyncio
    async def test_get_urls_no_sitemap_returns_empty(self):
        """get_urls returns empty list when no sitemaps are found."""
        robots_txt = "User-agent: *\nDisallow: /\n"
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "robots.txt" in url:
                return _mock_response(robots_txt)
            # Simulate 404 on all common paths
            return _mock_response("Not Found", status_code=404)

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.get_urls("example.com")

        assert urls == []

    @pytest.mark.asyncio
    async def test_get_urls_deduplicates(self, xml_sitemap):
        """Duplicate URLs across sitemaps are deduplicated."""
        robots_txt = (
            "User-agent: *\n"
            "Sitemap: https://example.com/sitemap.xml\n"
            "Sitemap: https://example.com/sitemap2.xml\n"
        )
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "robots.txt" in url:
                return _mock_response(robots_txt)
            elif "sitemap.xml" in url:
                return _mock_response(xml_sitemap)
            elif "sitemap2.xml" in url:
                return _mock_response(xml_sitemap)  # Same URLs
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.get_urls("example.com")

        assert len(urls) == 5  # Deduplicated

    @pytest.mark.asyncio
    async def test_get_urls_robots_txt_unreachable_falls_back(self, xml_sitemap):
        """get_urls falls back to common paths when robots.txt is unreachable."""
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "robots.txt" in url:
                raise httpx.ConnectError("Connection refused")
            elif "sitemap.xml" in url:
                return _mock_response(xml_sitemap)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.get_urls("example.com")

        assert len(urls) == 5

    @pytest.mark.asyncio
    async def test_multiple_robots_txt_sitemap_directives(
        self, xml_sitemap, child_sitemap1
    ):
        """Multiple Sitemap directives in robots.txt are all fetched."""
        robots_txt = (
            "User-agent: *\n"
            "Sitemap: https://example.com/sitemap.xml\n"
            "Sitemap: https://example.com/extra-sitemap.xml\n"
        )
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "robots.txt" in url:
                return _mock_response(robots_txt)
            elif url.endswith("extra-sitemap.xml"):
                return _mock_response(child_sitemap1)
            elif url.endswith("sitemap.xml"):
                return _mock_response(xml_sitemap)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.get_urls("example.com")

        # 5 from sitemap.xml + 2 from extra-sitemap.xml = 7
        assert len(urls) == 7

    @pytest.mark.asyncio
    async def test_get_urls_with_nested_index(
        self, sitemap_index, child_sitemap1, child_sitemap2
    ):
        """get_urls follows nested sitemap indexes."""
        robots_txt = "User-agent: *\nSitemap: https://example.com/sitemap_index.xml\n"
        mock_client = AsyncMock(spec=DiscoveryClient)

        async def mock_get(url: str, **kwargs) -> httpx.Response:
            if "robots.txt" in url:
                return _mock_response(robots_txt)
            elif "sitemap_index.xml" in url:
                return _mock_response(sitemap_index)
            elif "sitemap1.xml" in url:
                return _mock_response(child_sitemap1)
            elif "sitemap2.xml" in url:
                return _mock_response(child_sitemap2)
            return _mock_response("")

        mock_client.fetch = AsyncMock(side_effect=mock_get)

        parser = SitemapParser(client=mock_client)
        urls = await parser.get_urls("example.com")

        assert len(urls) == 4
        assert "https://example.com/page1" in urls
        assert "https://example.com/page2" in urls
        assert "https://example.com/page3" in urls
        assert "https://example.com/page4" in urls


# ── URL normalization tests ─────────────────────────────────────


class TestUrlNormalization:
    """Tests for sitemap URL normalization."""

    def test_normalize_strips_fragment(self):
        """Fragments are stripped from sitemap URLs."""
        result = SitemapParser._normalize_sitemap_url(
            "https://example.com/page#section"
        )
        # Fragment is stripped by normalization
        assert result == "https://example.com/page"

    def test_normalize_rejects_non_http(self):
        """Non-HTTP URLs return None."""
        assert SitemapParser._normalize_sitemap_url("ftp://example.com/file") is None
        assert SitemapParser._normalize_sitemap_url("mailto:admin@example.com") is None
        assert SitemapParser._normalize_sitemap_url("") is None

    def test_normalize_preserves_https(self):
        """HTTPS URLs are preserved."""
        result = SitemapParser._normalize_sitemap_url("https://example.com/page")
        assert result == "https://example.com/page"


class _TrackedStream(httpx.AsyncByteStream):
    def __init__(self, *chunks: bytes):
        self.chunks = chunks
        self.read = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read += 1
            yield chunk

    async def aclose(self):
        self.closed = True


def _document(stream, **headers):
    return httpx.Response(200, stream=stream, headers=headers)


def _indexed_maps(*paths):
    entries = "".join(
        f"<sitemap><loc>https://fixture.test/{path}</loc></sitemap>" for path in paths
    )
    return f"<sitemapindex>{entries}</sitemapindex>".encode()


def _pages(*paths):
    entries = "".join(
        f"<url><loc>https://fixture.test/{path}</loc></url>" for path in paths
    )
    return f"<urlset>{entries}</urlset>".encode()


@pytest.fixture
def controlled_client(monkeypatch):
    from ipaddress import IPv4Address

    monkeypatch.delenv("MAP_ALLOW_TEST_SITE", raising=False)
    monkeypatch.setattr(
        "common.source_http.resolve_and_validate",
        AsyncMock(return_value=(None, [IPv4Address("8.8.8.8")])),
    )

    def client(handler):
        return DiscoveryClient(transport=httpx.MockTransport(handler))

    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding", ["identity", "gzip"])
async def test_oversized_document_closes_without_reading_rest(
    controlled_client, encoding
):
    payload = b"<!--" + b" " * 160 + b"-->" + _pages("valid")
    first = gzip.compress(payload) if encoding == "gzip" else payload
    stream = _TrackedStream(first, b"unread tail")
    omissions = set()
    async with controlled_client(
        lambda _req: _document(stream, **{"content-encoding": encoding})
    ) as client:
        parser = SitemapParser(
            client, limits=SitemapLimits(document_bytes=128), on_omission=omissions.add
        )
        assert await parser.parse_sitemap_url("https://fixture.test/main.xml") == []
    assert stream.closed and stream.read == 1
    assert omissions == {"sitemap_document_rejected"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers", [{"content-length": "999"}, {"content-encoding": "br"}]
)
async def test_rejected_headers_are_closed_before_body_read(controlled_client, headers):
    stream = _TrackedStream(_pages("fixture"))
    async with controlled_client(lambda _req: _document(stream, **headers)) as client:
        parser = SitemapParser(client, limits=SitemapLimits(document_bytes=128))
        assert await parser.parse_sitemap_url("https://fixture.test/main.xml") == []
    assert stream.closed and stream.read == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("truncation", ["gzip", "length", "xml", "doctype"])
async def test_invalid_documents_release_neither_urls_nor_index_children(
    controlled_client, truncation
):
    data = _indexed_maps("next.xml")
    headers = {}
    if truncation == "gzip":
        data = gzip.compress(data)[:-1]
    elif truncation == "length":
        headers["content-length"] = str(len(data) + 1)
    elif truncation == "xml":
        data = data.removesuffix(b"</sitemapindex>")
    else:
        data = b"<!DOCTYPE sitemapindex>" + data
    stream = _TrackedStream(data)
    requests = []

    def handler(request):
        requests.append(request.url.path)
        return _document(stream, **headers)

    async with controlled_client(handler) as client:
        assert (
            await SitemapParser(client).parse_sitemap_url(
                "https://fixture.test/main.xml"
            )
            == []
        )
    assert requests == ["/main.xml"]
    assert stream.closed


@pytest.mark.asyncio
async def test_raw_redirect_body_is_not_read_and_nested_gzip_file_is_decoded(
    controlled_client,
):
    redirect = _TrackedStream(b"unused redirect body")
    gzip_file = gzip.compress(_pages("page"))
    encoded = gzip.compress(gzip_file)
    final = _TrackedStream(encoded[:1], encoded[1:5], encoded[5:])
    requests = []

    def handler(request):
        requests.append((request.headers["host"], request.url.path))
        if request.url.path == "/redirect.xml":
            return httpx.Response(
                302,
                stream=redirect,
                headers={"location": "https://cdn.test/sitemap.xml.gz"},
            )
        return _document(final, **{"content-encoding": "gzip"})

    async with controlled_client(handler) as client:
        result = await SitemapParser(client).parse_sitemap_url(
            "https://fixture.test/redirect.xml"
        )
    assert result == ["https://fixture.test/page"]
    assert requests == [
        ("fixture.test", "/redirect.xml"),
        ("cdn.test", "/sitemap.xml.gz"),
    ]
    assert redirect.closed and redirect.read == 0
    assert final.closed


@pytest.mark.asyncio
async def test_valid_compressed_sitemap_retains_all_3000_ordered_urls(
    controlled_client,
):
    paths = [f"page-{index}" for index in range(3_000)]
    encoded = gzip.compress(_pages(*paths))
    stream = _TrackedStream(encoded[:1], encoded[1:4], encoded[4:])
    async with controlled_client(lambda _request: _document(stream)) as client:
        result = await SitemapParser(client).parse_sitemap_url(
            "https://fixture.test/main.xml.gz"
        )
    assert result == [f"https://fixture.test/{path}" for path in paths]
    assert stream.closed


@pytest.mark.asyncio
async def test_robots_truncation_discards_directives_and_falls_back_once(
    controlled_client,
):
    robots = _TrackedStream(
        gzip.compress(b"Sitemap: https://fixture.test/untrusted.xml")[:-1]
    )
    requests = []

    def handler(request):
        requests.append((request.url.scheme, request.headers["host"], request.url.path))
        if request.url.path == "/robots.txt":
            return _document(robots)
        if request.url.path == "/sitemap.xml":
            return _document(_TrackedStream(_pages("valid")))
        return httpx.Response(404, stream=_TrackedStream())

    async with controlled_client(handler) as client:
        result = await SitemapParser(client).get_urls(
            "http://fixture.test:8080/initial"
        )
    assert result == ["https://fixture.test/valid"]
    assert requests == [
        ("http", "fixture.test:8080", "/robots.txt"),
        ("http", "fixture.test:8080", "/sitemap.xml"),
        ("http", "fixture.test:8080", "/sitemap_index.xml"),
    ]
    assert robots.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", ["total_wire_bytes", "total_decoded_bytes"])
async def test_explicit_cumulative_byte_budget_keeps_completed_documents(
    controlled_client, budget
):
    index = _indexed_maps("one.xml", "two.xml", "three.xml")
    first = _pages("good")
    second = _TrackedStream(_pages("too-much"), b"unread tail")
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/index.xml":
            return _document(_TrackedStream(index))
        if request.url.path == "/one.xml":
            return _document(_TrackedStream(first))
        return _document(second)

    limits = SitemapLimits(**{budget: len(index) + len(first) + 4})
    async with controlled_client(handler) as client:
        assert await SitemapParser(client, limits=limits).parse_sitemap_url(
            "https://fixture.test/index.xml"
        ) == ["https://fixture.test/good"]
    assert requests == ["/index.xml", "/one.xml", "/two.xml"]
    assert second.closed and second.read == 1


@pytest.mark.asyncio
async def test_url_budget_stops_child_traversal_after_a_valid_document(
    controlled_client,
):
    requests = []

    def handler(request):
        requests.append(request.url.path)
        body = (
            _indexed_maps("one.xml", "two.xml")
            if request.url.path == "/index.xml"
            else _pages("one", "two")
        )
        return _document(_TrackedStream(body))

    async with controlled_client(handler) as client:
        result = await SitemapParser(client).parse_sitemap_url(
            "https://fixture.test/index.xml", limit=1
        )
    assert result == ["https://fixture.test/one"]
    assert requests == ["/index.xml", "/one.xml"]


@pytest.mark.asyncio
async def test_cancelled_discovery_closes_the_active_body(controlled_client):
    entered = asyncio.Event()

    class WaitingStream(_TrackedStream):
        async def __aiter__(self):
            yield b"<urlset>"
            entered.set()
            await asyncio.Event().wait()

    stream = WaitingStream()
    async with controlled_client(lambda _request: _document(stream)) as client:
        parser = SitemapParser(client)
        task = asyncio.create_task(
            parser.parse_sitemap_url("https://fixture.test/main.xml")
        )
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stream.closed


@pytest.mark.asyncio
async def test_unlimited_nested_sitemap_does_not_cap_multiple_valid_documents(
    controlled_client,
):
    child_maps = [f"part-{part}.xml" for part in range(66)]
    requests = []

    def handler(request):
        path = request.url.path
        requests.append(path)
        if path == "/robots.txt":
            body = b"Sitemap: https://fixture.test/index.xml"
        elif path == "/index.xml":
            body = _indexed_maps("child-index.xml")
        elif path == "/child-index.xml":
            body = _indexed_maps(*child_maps)
        elif path in {"/part-0.xml", "/part-1.xml"}:
            part = path[6]
            body = _pages(*(f"{part}-{entry}" for entry in range(25_000)))
        else:
            body = _pages(path.removeprefix("/").removesuffix(".xml"))
        return _document(
            _TrackedStream(
                *(body[offset : offset + 8192] for offset in range(0, len(body), 8192))
            )
        )

    async with controlled_client(handler) as client:
        result = await SitemapParser(client).get_urls("fixture.test", limit=0)
    assert len(result) == 50_064
    assert result[0] == "https://fixture.test/0-0"
    assert result[-1] == "https://fixture.test/part-65"
    assert requests == [
        "/robots.txt",
        "/index.xml",
        "/child-index.xml",
        *(f"/{path}" for path in child_maps),
    ]


@pytest.mark.asyncio
async def test_nested_work_budget_charges_failed_targets_once_and_keeps_flat_siblings(
    controlled_client,
):
    requests = []

    def handler(request):
        path = request.url.path
        requests.append(path)
        if path == "/index.xml":
            return _document(
                _TrackedStream(
                    _indexed_maps("nested.xml", "flat.xml", "later-index.xml")
                )
            )
        if path == "/nested.xml":
            body = (
                b"<sitemapindex>"
                b"<sitemap><loc>https://fixture.test/first.xml</loc></sitemap>"
                b"<sitemap><loc>https://fixture.test:443/first.xml#duplicate</loc></sitemap>"
                b"<sitemap><loc>https://fixture.test/unavailable.xml</loc></sitemap>"
                b"<sitemap><loc>https://fixture.test/skipped.xml</loc></sitemap>"
                b"</sitemapindex>"
            )
            return _document(_TrackedStream(body))
        if path == "/unavailable.xml":
            raise httpx.ConnectError("fixture unavailable")
        if path == "/later-index.xml":
            return _document(_TrackedStream(_indexed_maps("later.xml")))
        return _document(_TrackedStream(_pages(path.removeprefix("/"))))

    omissions = set()
    async with controlled_client(handler) as client:
        parser = SitemapParser(
            client,
            limits=SitemapLimits(nested_no_progress_targets=1),
            on_omission=omissions.add,
        )
        result = await parser.parse_sitemap_url("https://fixture.test/index.xml")
    assert result == [
        "https://fixture.test/first.xml",
        "https://fixture.test/flat.xml",
        "https://fixture.test/later.xml",
    ]
    assert requests == [
        "/index.xml",
        "/nested.xml",
        "/first.xml",
        "/unavailable.xml",
        "/flat.xml",
        "/later-index.xml",
        "/later.xml",
    ]
    assert "sitemap_nested_no_progress_limit" in omissions


@pytest.mark.asyncio
@pytest.mark.parametrize("configured_max", [0, 1])
async def test_productive_nested_targets_reset_stall_budget_but_not_operator_total(
    controlled_client,
    configured_max,
):
    requests = []

    def handler(request):
        path = request.url.path
        requests.append(path)
        if path == "/index.xml":
            return _document(_TrackedStream(_indexed_maps("nested.xml", "flat.xml")))
        if path == "/nested.xml":
            return _document(
                _TrackedStream(_indexed_maps("leaf-one.xml", "leaf-two.xml"))
            )
        return _document(_TrackedStream(_pages(path.removeprefix("/"))))

    omissions = set()
    async with controlled_client(handler) as client:
        parser = SitemapParser(
            client,
            limits=SitemapLimits(
                nested_no_progress_targets=1, max_nested_targets=configured_max
            ),
            on_omission=omissions.add,
        )
        result = await parser.parse_sitemap_url("https://fixture.test/index.xml")
    expected = ["leaf-one.xml", "flat.xml"]
    if configured_max == 0:
        expected.insert(1, "leaf-two.xml")
    assert result == [f"https://fixture.test/{path}" for path in expected]
    assert requests == ["/index.xml", "/nested.xml", *(f"/{path}" for path in expected)]
    assert omissions == ({"sitemap_nested_target_limit"} if configured_max else set())


@pytest.mark.asyncio
async def test_independent_flat_indexes_do_not_charge_nested_limits(controlled_client):
    documents = {
        "/robots.txt": (
            b"Sitemap: https://fixture.test/first-index.xml\n"
            b"Sitemap: https://fixture.test/second-index.xml\n"
        ),
        "/first-index.xml": _indexed_maps("one.xml", "two.xml"),
        "/second-index.xml": _indexed_maps("three.xml", "four.xml"),
        **{f"/{page}.xml": _pages(page) for page in ("one", "two", "three", "four")},
    }
    omissions = set()
    async with controlled_client(
        lambda request: _document(_TrackedStream(documents[request.url.path]))
    ) as client:
        parser = SitemapParser(
            client,
            limits=SitemapLimits(nested_no_progress_targets=1, max_nested_targets=1),
            on_omission=omissions.add,
        )
        result = await parser.get_urls("fixture.test")
    assert result == [
        f"https://fixture.test/{page}" for page in ("one", "two", "three", "four")
    ]
    assert not omissions


@pytest.mark.asyncio
async def test_unsupported_xml_encoding_does_not_stop_siblings(controlled_client):
    unsupported = _TrackedStream(
        b'<?xml version="1.0" encoding="shift_jis"?>' + _pages("ignored")
    )
    streams = {
        "/index.xml": _TrackedStream(
            _indexed_maps("first.xml", "unsupported.xml", "last.xml")
        ),
        "/first.xml": _TrackedStream(_pages("first")),
        "/unsupported.xml": unsupported,
        "/last.xml": _TrackedStream(_pages("last")),
    }
    omissions = set()
    async with controlled_client(
        lambda request: _document(streams[request.url.path])
    ) as client:
        parser = SitemapParser(client, on_omission=omissions.add)
        result = await parser.parse_sitemap_url("https://fixture.test/index.xml")

    assert result == ["https://fixture.test/first", "https://fixture.test/last"]
    assert omissions == {"sitemap_document_rejected"}
    assert unsupported.closed


@pytest.mark.asyncio
async def test_streamed_document_can_outlast_header_timeout(
    controlled_client, monkeypatch
):
    from agent import sitemap_parser

    monkeypatch.setattr(sitemap_parser, "_REQUEST_TIMEOUT", 0.2)

    class SteadyStream(_TrackedStream):
        async def __aiter__(self):
            body = _pages("accepted")
            yield body[:8]
            await asyncio.sleep(0.12)
            yield body[8:30]
            await asyncio.sleep(0.12)
            yield body[30:]

    stream = SteadyStream()
    omissions = set()
    async with controlled_client(lambda _request: _document(stream)) as client:
        parser = SitemapParser(client, on_omission=omissions.add)
        result = await parser.parse_sitemap_url(
            "https://fixture.test/sitemap.xml", idle_timeout=2
        )

    assert result == ["https://fixture.test/accepted"]
    assert not omissions
    assert stream.closed


@pytest.mark.asyncio
async def test_idle_window_renews_only_on_new_pages(controlled_client, monkeypatch):
    from types import SimpleNamespace

    from agent import sitemap_parser

    clock = 0.0
    monkeypatch.setattr(
        sitemap_parser, "time", SimpleNamespace(monotonic=lambda: clock)
    )
    requests = []

    def handler(request):
        nonlocal clock
        path = request.url.path
        requests.append(path)
        if path == "/index.xml":
            body = _indexed_maps(
                "one.xml",
                "two.xml",
                "empty.xml",
                "duplicate.xml",
                "late-empty.xml",
                "skipped.xml",
            )
            clock += 0.2
        elif path in {"/one.xml", "/two.xml"}:
            body = _pages(path.removeprefix("/"))
            clock += 0.6
        elif path in {"/empty.xml", "/late-empty.xml"}:
            body = _pages()
            clock += 0.4
        elif path == "/duplicate.xml":
            body = _pages("two.xml")
            clock += 0.4
        else:
            pytest.fail("discovery fetched a document after its idle deadline")
        return _document(_TrackedStream(body))

    omissions = set()
    async with controlled_client(handler) as client:
        parser = SitemapParser(client, on_omission=omissions.add)
        result = await parser.parse_sitemap_url(
            "https://fixture.test/index.xml", idle_timeout=1
        )
    assert result == ["https://fixture.test/one.xml", "https://fixture.test/two.xml"]
    assert requests == [
        "/index.xml",
        "/one.xml",
        "/two.xml",
        "/empty.xml",
        "/duplicate.xml",
        "/late-empty.xml",
    ]
    assert omissions == {"sitemap_discovery_idle_timeout"}


@pytest.mark.asyncio
async def test_idle_watchdog_closes_a_waiting_body(controlled_client):
    entered = asyncio.Event()

    class WaitingStream(_TrackedStream):
        async def __aiter__(self):
            entered.set()
            yield b"<urlset>"
            await asyncio.Event().wait()

    stream = WaitingStream()
    omissions = set()
    async with controlled_client(lambda _request: _document(stream)) as client:
        parser = SitemapParser(client, on_omission=omissions.add)
        result = await parser.parse_sitemap_url(
            "https://fixture.test/index.xml", idle_timeout=0.2
        )
    assert result == []
    assert entered.is_set() and stream.closed
    assert omissions == {"sitemap_discovery_idle_timeout"}


@pytest.mark.asyncio
async def test_productive_discovery_respects_the_caller_deadline(
    controlled_client, monkeypatch
):
    from types import SimpleNamespace

    from agent import sitemap_parser

    clock = 0.0
    monkeypatch.setattr(
        sitemap_parser, "time", SimpleNamespace(monotonic=lambda: clock)
    )
    requests = []

    def handler(request):
        nonlocal clock
        path = request.url.path
        requests.append(path)
        clock += 0.2
        body = (
            _indexed_maps("first.xml", "second.xml", "third.xml")
            if path == "/index.xml"
            else _pages(path.removeprefix("/"))
        )
        return _document(_TrackedStream(body))

    omissions = set()
    async with controlled_client(handler) as client:
        parser = SitemapParser(client, on_omission=omissions.add)
        result = await parser.parse_sitemap_url(
            "https://fixture.test/index.xml", deadline=0.5, idle_timeout=1
        )
    assert result == ["https://fixture.test/first.xml"]
    assert requests == ["/index.xml", "/first.xml", "/second.xml"]
    assert omissions == {"sitemap_discovery_deadline"}
