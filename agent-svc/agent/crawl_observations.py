"""Observed facts from the crawler's existing discovery and scrape responses."""

from __future__ import annotations

import asyncio
from typing import Literal, get_args
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from .crawl_audit import (
    Evidence,
    Heading,
    ImageCounts,
    Link,
    Observation,
    Outcome,
    public_url,
    result_counts,
    unknown,
)
from .crawler import CrawlEngine, CrawlOptions, _match_path
from .dedup import DedupManager
from .link_extractor import classify_links, filter_links, links_from_soup


def _links(
    soup: BeautifulSoup,
    base: str,
    seed: str,
    options: CrawlOptions,
    row: Observation,
    depth: int,
) -> list[Link]:
    found: dict[str, Link] = {}
    for raw in links_from_soup(soup, base, preserve_empty_query=True):
        url = public_url(raw)
        if not url:
            row.omissions.append("invalid_link")
            continue
        if url in found:
            continue
        groups = classify_links([raw], seed)
        relation: Literal["internal", "subdomain", "external"] = (
            "internal"
            if groups["internal"]
            else "subdomain"
            if groups["subdomain"]
            else "external"
        )
        allowed = filter_links(
            [raw],
            base_domain=urlsplit(seed).hostname,
            allow_subdomains=options.allow_subdomains,
            allow_external_links=options.allow_external_links,
        )
        target = raw.split("?", 1)[0] if options.ignore_query_parameters else raw
        eligible = bool(
            allowed
            and (
                depth >= options.max_depth
                or options.crawl_entire_domain
                or CrawlEngine._filter_child_paths(allowed, row.url)
            )
            and _match_path(
                target,
                options.include_paths,
                options.exclude_paths,
                options.regex_on_full_url,
            )
        )
        found[url] = Link(
            url=url, relation=relation, outcome="unvisited" if eligible else "excluded"
        )
    return list(found.values())


def _markup(
    row: Observation,
    html: str,
    raw_url: str,
    seed: str,
    options: CrawlOptions,
    depth: int,
) -> None:
    soup = BeautifulSoup(html, "html.parser")
    base_tag = soup.find("base", href=True)
    base = urljoin(raw_url, str(base_tag.get("href"))) if base_tag else raw_url
    title = soup.find("title")
    if title:
        row.title = title.get_text(strip=True)
    description = soup.find(
        "meta",
        attrs={
            "name": lambda v: bool(v) and v is not None and v.lower() == "description"
        },
    )
    if description:
        row.description = str(description.get("content", ""))
    canonical = soup.find("link", rel="canonical", href=True)
    if canonical:
        row.canonical = public_url(
            DedupManager._resolve_url(base, str(canonical.get("href")))
        )
        if not row.canonical:
            row.omissions.append("invalid_canonical")
    row.headings = []
    for tag in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        row.headings.append(
            Heading(level=int(tag.name[1]), text=tag.get_text(" ", strip=True))
        )
    images = ImageCounts(missing=0, empty=0, whitespace=0, present=0)
    for image in soup.find_all("img"):
        alt = image.get("alt")
        if alt is None:
            images.missing += 1
        elif alt == "":
            images.empty += 1
        elif not str(alt).strip():
            images.whitespace += 1
        else:
            images.present += 1
    row.images = images
    row.links = _links(soup, base, seed, options, row, depth)
    row.metadata_source = "discovery"


class CrawlObservations:
    """Collect all observed URLs while bounding concurrent DOM parsing."""

    def __init__(self, seed: str, options: CrawlOptions):
        self.seed = seed
        self.options = options
        self.rows: dict[str, Observation] = {}
        self.omissions: set[str] = set()
        self.slots = asyncio.Semaphore(2)

    def _row(self, raw: str, outcome: Outcome) -> Observation | None:
        url = public_url(raw)
        if not url:
            self.omissions.add("invalid_url")
            return None
        if url not in self.rows:
            self.rows[url] = unknown(url, outcome)
        return self.rows[url]

    async def response(self, url: str, resp: httpx.Response, depth: int = 0) -> None:
        row = self._row(url, "retained")
        if not row:
            return
        row.status = resp.history[0].status_code if resp.history else resp.status_code
        row.status_source = "discovery"
        row.final_url = public_url(str(resp.url))
        chain = [public_url(str(r.url)) for r in [*resp.history, resp][1:]]
        row.redirects = [target for target in chain if target]
        if not row.final_url or len(chain) != len(row.redirects):
            row.omissions.append("invalid_redirect")
        if resp.status_code != 200:
            row.omissions.append("discovery_failed")
        elif resp.content and row.final_url:
            async with self.slots:
                await asyncio.to_thread(
                    _markup,
                    row,
                    resp.text,
                    str(resp.url),
                    self.seed,
                    self.options,
                    depth,
                )

    def failure(self, url: str, result: dict) -> None:
        # The scraper wraps origin response codes in UpstreamError.details.
        # Never parse error text or use the scraper service's HTTP status.
        details = result.get("details") or {}
        code = result.get("http_status")
        if (
            result.get("error_code") == "UPSTREAM_ERROR"
            and isinstance(details, dict)
            and set(details) == {"http_status"}
        ):
            code = details["http_status"]
        if type(code) is int and 400 <= code <= 599:
            row = self._row(url, "http_error")
            if row:
                row.status = code
                row.status_source = "origin_error"

    def finish(
        self,
        pages: list[dict],
        errors: list[dict],
        filtered: list[dict],
        summary: dict,
        stopped: bool,
    ) -> str:
        for entries, default in (
            (filtered, "filtered"),
            (errors, "unknown"),
            (pages, "retained"),
        ):
            for item in entries:
                kind = item.get("error_type", default)
                row = self._row(
                    item["url"], kind if kind in get_args(Outcome) else "unknown"
                )
                if row:
                    row.outcome = kind if kind in get_args(Outcome) else "unknown"
                    if row.outcome == "retained" and row.metadata_source is None:
                        row.omissions.append("markup_unavailable")
        reason = summary.get("reason") or (
            "page_limit" if stopped else "frontier_exhausted"
        )
        if stopped:
            self.omissions.add("page_limit")
        evidence = Evidence(
            version="crawl-observations/1",
            pages=[],
            counts=result_counts(summary),
            reason=reason,
            omissions=sorted(self.omissions),
        )
        for url in sorted(self.rows):
            row = self.rows[url]
            row.omissions = sorted(set(row.omissions))
            evidence.pages.append(row)
        return evidence.model_dump_json()
