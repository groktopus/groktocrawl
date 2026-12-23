"""Discover page URLs from bounded XML sitemaps and robots.txt."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from urllib.parse import urlparse
from xml.parsers import expat

import httpx

from common.capture_destination import DestinationError
from common.source_http import parse_source_url
from common.url import extract_domain

from .cancel import raise_if_cancelled
from .discovery import DiscoveryBodyError, DiscoveryClient, discovery_document_chunks
from .settings import load_settings

logger = logging.getLogger(__name__)

_COMMON_SITEMAP_PATHS = ("/sitemap.xml", "/sitemap_index.xml")
_MAX_RECURSION_DEPTH = 3
_MAX_XML_DEPTH = 256
_MAX_LOC_CHARS = 2048
_MAX_ENTRIES_PER_DOCUMENT = 50_000
_REQUEST_TIMEOUT = 15.0
_MIB = 1024 * 1024


@dataclass(frozen=True)
class SitemapLimits:
    """Resource limits shared by all documents in one discovery call."""

    document_bytes: int = 50 * _MIB
    robots_bytes: int = 512 * 1024
    total_wire_bytes: int | None = None
    total_decoded_bytes: int | None = None
    nested_no_progress_targets: int = _MAX_ENTRIES_PER_DOCUMENT
    max_nested_targets: int = 0


@dataclass
class _Scan:
    limits: SitemapLimits
    url_limit: int | None
    deadline: float | None
    idle_timeout: float | None
    last_progress: float = field(default_factory=lambda: time.monotonic())
    wire_bytes: int = 0
    decoded_bytes: int = 0
    nested_targets: int = 0
    nested_targets_since_progress: int = 0
    maps_seen: set[str] = field(default_factory=set)
    urls: dict[str, None] = field(default_factory=dict)
    omissions: set[str] = field(default_factory=set)

    def can_fetch(self) -> bool:
        raise_if_cancelled()
        if self.time_exhausted():
            return False
        return (
            (self.url_limit is None or len(self.urls) < self.url_limit)
            and (
                self.limits.total_wire_bytes is None
                or self.wire_bytes < self.limits.total_wire_bytes
            )
            and (
                self.limits.total_decoded_bytes is None
                or self.decoded_bytes < self.limits.total_decoded_bytes
            )
        )

    def time_exhausted(self) -> bool:
        now = time.monotonic()
        if self.deadline is not None and now >= self.deadline:
            self.omissions.add("sitemap_discovery_deadline")
            return True
        if (
            self.idle_timeout is not None
            and self.idle_timeout > 0
            and now >= self.last_progress + self.idle_timeout
        ):
            self.omissions.add("sitemap_discovery_idle_timeout")
            return True
        return False

    def document_timeout(self) -> float | None:
        """Bound an active document only by explicit crawl deadlines."""
        now = time.monotonic()
        timeouts: list[float] = []
        if self.deadline is not None:
            timeouts.append(self.deadline - now)
        if self.idle_timeout is not None and self.idle_timeout > 0:
            timeouts.append(self.last_progress + self.idle_timeout - now)
        return min(timeouts) if timeouts else None

    def record_pages(self, urls: dict[str, None]) -> None:
        if urls:
            self.urls.update(urls)
            self.last_progress = time.monotonic()
            self.nested_targets_since_progress = 0

    def reserve_nested_target(self) -> bool:
        if (
            self.limits.max_nested_targets
            and self.nested_targets >= self.limits.max_nested_targets
        ):
            self.omissions.add("sitemap_nested_target_limit")
            return False
        if self.nested_targets_since_progress >= self.limits.nested_no_progress_targets:
            self.omissions.add("sitemap_nested_no_progress_limit")
            return False
        self.nested_targets += 1
        self.nested_targets_since_progress += 1
        return True

    def charge_wire(self, size: int) -> None:
        raise_if_cancelled()
        self.wire_bytes += size
        if (
            self.limits.total_wire_bytes is not None
            and self.wire_bytes > self.limits.total_wire_bytes
        ):
            raise DiscoveryBodyError("Sitemap discovery exceeds its total wire limit")

    def charge_decoded(self, size: int) -> None:
        self.decoded_bytes += size
        if (
            self.limits.total_decoded_bytes is not None
            and self.decoded_bytes > self.limits.total_decoded_bytes
        ):
            raise DiscoveryBodyError(
                "Sitemap discovery exceeds its total decoded limit"
            )


def _normalize_sitemap_url(url: str) -> str | None:
    if len(url) > _MAX_LOC_CHARS or not url.startswith(("http://", "https://")):
        return None
    try:
        parse_source_url(url)
        parsed = urlparse(url)
    except DestinationError:
        return None
    return parsed._replace(fragment="").geturl()


class _SitemapXML:
    """Collect direct location elements without retaining the XML tree."""

    def __init__(self, scan: _Scan):
        self.scan = scan
        self.kind = ""
        self.locations: dict[str, None] = {}
        self.depth = 0
        self.entry = ""
        self.entries = 0
        self.location: list[str] | None = None
        self.location_chars = 0
        self.parser = expat.ParserCreate(namespace_separator="}")
        self.parser.StartElementHandler = self.start
        self.parser.EndElementHandler = self.end
        self.parser.CharacterDataHandler = self.data
        self.parser.StartDoctypeDeclHandler = self.reject_doctype
        self.parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    @staticmethod
    def reject_doctype(*_args) -> None:
        raise DiscoveryBodyError("Document types are not allowed in sitemaps")

    def start(self, name: str, _attributes: dict[str, str]) -> None:
        name = name.rsplit("}", 1)[-1]
        self.depth += 1
        if self.depth > _MAX_XML_DEPTH:
            raise DiscoveryBodyError("Sitemap XML nesting is too deep")
        if self.depth == 1:
            if name not in {"urlset", "sitemapindex"}:
                raise DiscoveryBodyError("Unsupported sitemap XML root")
            self.kind = name
        elif self.depth == 2:
            self.entry = name
            entry = "url" if self.kind == "urlset" else "sitemap"
            if name == entry:
                self.entries += 1
                if self.entries > _MAX_ENTRIES_PER_DOCUMENT:
                    raise DiscoveryBodyError("Sitemap exceeds the protocol entry limit")
        elif self.depth == 3:
            entry = "url" if self.kind == "urlset" else "sitemap"
            if name == "loc" and self.entry == entry:
                if (
                    self.kind == "sitemapindex"
                    or self.scan.url_limit is None
                    or (len(self.locations) + len(self.scan.urls) < self.scan.url_limit)
                ):
                    self.location = []
                    self.location_chars = 0
        else:
            self.location = None

    def data(self, text: str) -> None:
        if self.location is not None:
            self.location_chars += len(text)
            if self.location_chars <= _MAX_LOC_CHARS:
                self.location.append(text)
            else:
                self.location = None

    def end(self, _name: str) -> None:
        if self.depth == 3 and self.location is not None:
            url = _normalize_sitemap_url("".join(self.location).strip())
            self.location = None
            if url:
                if self.kind == "sitemapindex":
                    url, _ = parse_source_url(url)
                seen = self.scan.urls if self.kind == "urlset" else self.scan.maps_seen
                if url not in seen:
                    self.locations[url] = None
        self.depth -= 1


class SitemapParser:
    """Discover ordered, unique HTTP(S) page URLs from bounded XML documents."""

    def __init__(
        self,
        client: DiscoveryClient | None = None,
        common_sitemap_paths: Sequence[str] | None = None,
        max_recursion_depth: int = _MAX_RECURSION_DEPTH,
        *,
        limits: SitemapLimits | None = None,
        on_omission: Callable[[str], None] | None = None,
    ) -> None:
        if client is not None and not isinstance(client, DiscoveryClient):
            raise TypeError("Sitemap discovery requires a guarded discovery client")
        self._client = client
        self._common_paths = (
            _COMMON_SITEMAP_PATHS
            if common_sitemap_paths is None
            else common_sitemap_paths
        )
        self._max_depth = min(max_recursion_depth, _MAX_RECURSION_DEPTH)
        self._limits = (
            limits
            if limits is not None
            else SitemapLimits(
                max_nested_targets=load_settings().crawl_max_nested_sitemap_targets
            )
        )
        self._on_omission = on_omission

    def _report_omissions(self, scan: _Scan) -> None:
        if scan.omissions:
            logger.warning(
                "Sitemap discovery incomplete (%s)", ", ".join(sorted(scan.omissions))
            )
            if self._on_omission is not None:
                for omission in scan.omissions:
                    self._on_omission(omission)

    async def get_urls(
        self,
        domain: str,
        limit: int | None = None,
        *,
        deadline: float | None = None,
        idle_timeout: float | None = None,
    ) -> list[str]:
        """Read robots directives or common sitemap paths for a site."""
        scan = _Scan(self._limits, limit or None, deadline, idle_timeout)
        if not scan.can_fetch():
            self._report_omissions(scan)
            return []
        client = self._client if self._client is not None else DiscoveryClient()
        try:
            site_url = domain if "://" in domain else f"https://{domain}"
            canonical, _ = parse_source_url(site_url)
            origin = extract_domain(canonical, include_scheme=True)
            sitemap_urls = await self._discover_sitemap_urls(origin, client, scan)
            if sitemap_urls:
                for sitemap_url in sitemap_urls:
                    if not scan.can_fetch():
                        break
                    await self._parse_sitemap(sitemap_url, client, scan, depth=0)
            else:
                for path in self._common_paths:
                    if not scan.can_fetch():
                        break
                    await self._parse_sitemap(
                        f"{origin}{path}", client, scan, depth=0, common_path=True
                    )
            return list(scan.urls)
        except DestinationError:
            scan.omissions.add("sitemap_destination_unavailable")
            return list(scan.urls)
        finally:
            if self._client is None:
                await client.aclose()
            self._report_omissions(scan)

    async def parse_sitemap_url(
        self,
        sitemap_url: str,
        domain: str | None = None,
        *,
        limit: int | None = None,
        deadline: float | None = None,
        idle_timeout: float | None = None,
    ) -> list[str]:
        """Read a known sitemap URL, applying the same traversal and URL limits."""
        scan = _Scan(self._limits, limit or None, deadline, idle_timeout)
        client = self._client if self._client is not None else DiscoveryClient()
        try:
            await self._parse_sitemap(sitemap_url, client, scan, depth=0)
            return list(scan.urls)
        finally:
            if self._client is None:
                await client.aclose()
            self._report_omissions(scan)

    async def _discover_sitemap_urls(
        self, origin: str, client: DiscoveryClient, scan: _Scan
    ) -> list[str]:
        try:
            async with asyncio.timeout(scan.document_timeout()):
                response = await client.fetch(
                    f"{origin}/robots.txt",
                    timeout=_REQUEST_TIMEOUT,
                    allow_private_origin=True,
                    stream=True,
                )
                try:
                    if response.status_code != 200:
                        return []
                    content = bytearray()
                    async for chunk in discovery_document_chunks(
                        response,
                        max_bytes=self._limits.robots_bytes,
                        charge_wire=scan.charge_wire,
                        charge_decoded=scan.charge_decoded,
                    ):
                        content.extend(chunk)
                finally:
                    await response.aclose()
        except (DiscoveryBodyError, httpx.HTTPError, TimeoutError, OSError) as exc:
            if not scan.time_exhausted():
                scan.omissions.add("robots_sitemap_discovery_incomplete")
            logger.debug("Robots sitemap discovery failed (%s)", type(exc).__name__)
            return []

        urls: dict[str, None] = {}
        for line in content.decode("utf-8-sig", errors="replace").splitlines():
            field, separator, value = line.partition(":")
            if separator and field.strip().lower() == "sitemap":
                url = _normalize_sitemap_url(value.strip())
                if url:
                    urls[url] = None
        return list(urls)

    async def _parse_sitemap(
        self,
        sitemap_url: str,
        client: DiscoveryClient,
        scan: _Scan,
        *,
        depth: int,
        common_path: bool = False,
    ) -> None:
        if not scan.can_fetch():
            return
        sitemap_normalized = _normalize_sitemap_url(sitemap_url)
        if sitemap_normalized is None:
            return
        sitemap_normalized, _ = parse_source_url(sitemap_normalized)
        if sitemap_normalized in scan.maps_seen:
            return
        if depth > self._max_depth:
            scan.omissions.add("sitemap_index_depth_limit")
            return
        scan.maps_seen.add(sitemap_normalized)
        xml = _SitemapXML(scan)

        try:
            async with asyncio.timeout(scan.document_timeout()):
                response = await client.fetch(
                    sitemap_normalized,
                    timeout=_REQUEST_TIMEOUT,
                    allow_private_origin=common_path,
                    stream=True,
                )
                try:
                    if response.status_code != 200:
                        if not common_path:
                            scan.omissions.add("sitemap_document_unavailable")
                        return
                    if common_path and not self._is_sitemap_response(
                        sitemap_url, response.headers
                    ):
                        return
                    async for chunk in discovery_document_chunks(
                        response,
                        max_bytes=self._limits.document_bytes,
                        charge_wire=scan.charge_wire,
                        charge_decoded=scan.charge_decoded,
                    ):
                        xml.parser.Parse(chunk)
                    xml.parser.Parse(b"", True)
                finally:
                    await response.aclose()
        except DestinationError:
            if common_path:
                raise
            scan.omissions.add("sitemap_destination_unavailable")
            return
        except (
            ValueError,
            expat.ExpatError,
            httpx.HTTPError,
            TimeoutError,
            OSError,
            LookupError,
        ) as exc:
            if not scan.time_exhausted():
                scan.omissions.add("sitemap_document_rejected")
            logger.debug("Sitemap document rejected (%s)", type(exc).__name__)
            return

        if scan.time_exhausted():
            return
        if xml.kind == "urlset":
            scan.record_pages(xml.locations)
            return
        if depth == self._max_depth:
            if xml.locations:
                scan.omissions.add("sitemap_index_depth_limit")
            return
        for child in xml.locations:
            if not scan.can_fetch():
                break
            if child in scan.maps_seen:
                continue
            if depth >= 1 and not scan.reserve_nested_target():
                break
            await self._parse_sitemap(child, client, scan, depth=depth + 1)

    @staticmethod
    def _is_sitemap_response(url: str, headers: httpx.Headers) -> bool:
        content_type = headers.get("content-type", "").lower()
        return (
            not content_type
            or url.endswith(".gz")
            or any(
                token in content_type
                for token in ("xml", "text", "gzip", "octet-stream")
            )
        )

    _normalize_sitemap_url = staticmethod(_normalize_sitemap_url)
