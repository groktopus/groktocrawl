"""Pure projection of retained crawl facts. No fetching or dispatch."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterator
from typing import Any, Literal, get_args
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from .crawler import normalize_url

Url = str
Outcome = Literal[
    "retained",
    "duplicate_content",
    "duplicate_canonical",
    "robots_blocked",
    "timeout",
    "dns_error",
    "connection_error",
    "http_error",
    "cache_miss",
    "barrier_detected",
    "captcha_unresolved",
    "scrape_error",
    "filtered",
    "unknown",
]


class Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, validate_assignment=True
    )


class Scope(Strict):
    seed: Url
    max_depth: int | None
    max_pages: int | None
    sitemap: str | None
    ignore_query_parameters: bool | None
    allow_subdomains: bool | None
    allow_external_links: bool | None
    crawl_entire_domain: bool | None
    ignore_robots_txt: bool | None
    regex_on_full_url: bool | None
    include_paths: int | None
    exclude_paths: int | None
    filter_digest: str | None


class ImageCounts(Strict):
    missing: int
    empty: int
    whitespace: int
    present: int


class Heading(Strict):
    level: int = Field(ge=1, le=6)
    text: str


class Link(Strict):
    url: Url
    relation: Literal["internal", "subdomain", "external"]
    outcome: Literal[
        "visited",
        "broken",
        "unvisited",
        "excluded",
        "unknown",
        "failed",
        "robots_blocked",
        "timeout",
        "ambiguous",
    ]


class Observation(Strict):
    url: Url
    outcome: Outcome
    status: int | None = Field(ge=100, le=599)
    status_source: Literal["discovery", "origin_error"] | None
    final_url: Url | None
    redirects: list[Url] | None
    canonical: Url | None
    title: str | None
    description: str | None
    metadata_source: Literal["discovery", "legacy"] | None
    headings: list[Heading] | None
    images: ImageCounts | None
    links: list[Link] | None
    omissions: list[str]


class Evidence(Strict):
    version: Literal["crawl-observations/1"]
    pages: list[Observation]
    counts: dict[str, int]
    reason: str | None
    omissions: list[str]


class Finding(Strict):
    id: str
    rule: Literal["duplicate_title", "broken_link", "broken_canonical", "missing_alt"]
    severity: Literal["error", "warning"]
    urls: list[Url]
    target: Url | None
    count: int


class Coverage(Strict):
    source: Literal["legacy", "observed"]
    partial: bool
    reason: str | None
    counts: dict[str, int]
    omissions: list[str]
    limits: dict[str, int]


class CrawlAuditV1(Strict):
    version: Literal["crawl-audit/1"]
    job_id: str
    created_at: str | None
    completed_at: str | None
    scope: Scope
    coverage: Coverage
    summary: dict[str, int]
    findings: list[Finding]
    pages: list[Observation]


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:20]


def public_url(raw: str) -> str | None:
    """Internal identity only. Replace query fingerprints before report analysis."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = urlsplit(raw)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        query = parsed.query
        plain = parsed._replace(
            netloc=parsed.netloc.rsplit("@", 1)[-1], fragment="", query=""
        ).geturl()
        # Keep trailing slashes distinct for evidence even where traversal collapsed them.
        if ":" in parsed.hostname:
            host = f"[{parsed.hostname}]"
            if parsed.port:
                host += f":{parsed.port}"
            url = f"{parsed.scheme}://{host}{parsed.path or '/'}"
        else:
            url = normalize_url(plain)
            if parsed.path.endswith("/") and not url.endswith("/"):
                url += "/"
        if "?" in raw.partition("#")[0]:
            url += "?redacted=" + fingerprint(query)
        return url
    except (TypeError, ValueError, UnicodeError):
        return None


def scope_for(payload: dict[str, Any]) -> Scope:
    patterns = [payload.get(k) or [] for k in ("include_paths", "exclude_paths")]
    mode = "skip" if payload.get("ignore_sitemap") else payload.get("sitemap")
    return Scope(
        seed=public_url(payload.get("url") or "") or "unknown",
        max_depth=payload.get("max_depth"),
        max_pages=payload.get("effective_max_pages", payload.get("max_pages")),
        sitemap=mode if mode in ("include", "skip", "only") else None,
        ignore_query_parameters=payload.get("ignore_query_parameters"),
        allow_subdomains=payload.get("allow_subdomains"),
        allow_external_links=payload.get("allow_external_links"),
        crawl_entire_domain=payload.get("crawl_entire_domain"),
        ignore_robots_txt=payload.get("ignore_robots_txt"),
        regex_on_full_url=payload.get("regex_on_full_url"),
        include_paths=len(patterns[0]) if "include_paths" in payload else None,
        exclude_paths=len(patterns[1]) if "exclude_paths" in payload else None,
        filter_digest=None,
    )


def unknown(url: str, outcome: Outcome) -> Observation:
    return Observation(
        url=url,
        outcome=outcome,
        status=None,
        status_source=None,
        final_url=None,
        redirects=None,
        canonical=None,
        title=None,
        description=None,
        metadata_source=None,
        headings=None,
        images=None,
        links=None,
        omissions=[],
    )


def result_counts(summary: dict) -> dict[str, int]:
    counts = summary.get("counts") or {}
    return {
        name: counts[name]
        for name in (
            "discovered",
            "filtered",
            "robots_blocked",
            "fetch_failed",
            "barrier_rejected",
            "duplicate",
            "retained",
        )
        if type(counts.get(name)) is int
    }


def historical(data: dict) -> Evidence:
    """Compatibility fields cannot prove original markup or a successful status."""
    summary = data.get("outcome_summary") or {}
    limited = {"legacy_markup_unavailable", "legacy_status_unverified"}
    rows: dict[str, Observation] = {}
    for key in ("pages", "errors", "robots_blocked", "filtered_out"):
        for item in data.get(key) or []:
            if not isinstance(item, dict) or not (
                url := public_url(item.get("url") or "")
            ):
                limited.add("invalid_url")
                continue
            if url in rows:
                continue
            if key == "pages":
                row = unknown(url, "retained")
                meta = item.get("metadata") or {}
                row.title = (item.get("title") or meta.get("title") or "") or None
                row.description = (meta.get("description") or "") or None
                row.metadata_source = "legacy"
            elif key == "filtered_out":
                row = unknown(url, "filtered")
            else:
                kind = item.get(
                    "error_type",
                    "robots_blocked" if key == "robots_blocked" else "unknown",
                )
                row = unknown(url, kind if kind in get_args(Outcome) else "unknown")
                code = item.get("http_status")
                if (
                    row.outcome == "http_error"
                    and type(code) is int
                    and 400 <= code <= 599
                ):
                    row.status, row.status_source = code, "origin_error"
            rows[url] = row
    return Evidence(
        version="crawl-observations/1",
        pages=list(rows.values()),
        counts=result_counts(summary),
        reason=summary.get("reason"),
        omissions=sorted(limited),
    )


def _findings(pages: list[Observation], scope: Scope, limited: bool) -> list[Finding]:
    index = {p.url: p for p in pages}
    groups: dict[str, set[str]] = defaultdict(set)
    broken: dict[str, set[str]] = defaultdict(set)
    findings: list[Finding] = []

    def add(
        rule: Any, urls: list[str], target: str | None = None, count: int = 1
    ) -> None:
        identity = fingerprint(json.dumps([rule, urls, target]))
        findings.append(
            Finding(
                id=f"{rule}-{identity}",
                rule=rule,
                severity="error" if rule == "broken_link" else "warning",
                urls=urls,
                target=target,
                count=count,
            )
        )

    def identity(url: str) -> str:
        return url.split("?", 1)[0] if scope.ignore_query_parameters else url

    visited = {identity(p.url).rstrip("/") for p in pages}
    for page in pages:
        if page.title and page.title.strip() and page.metadata_source == "discovery":
            groups[" ".join(page.title.casefold().split())].add(
                identity(page.final_url or page.url)
            )
        if page.images and page.images.missing:
            add("missing_alt", [page.url], count=page.images.missing)
        canonical = index.get(page.canonical or "")
        if (
            canonical
            and canonical.status in (404, 410)
            and canonical.status_source == "origin_error"
        ):
            add("broken_canonical", [page.url], page.canonical)
        for link in page.links or []:
            if link.outcome == "excluded":
                continue
            target = index.get(link.url)
            if target is None:
                if identity(link.url).rstrip("/") in visited:
                    link.outcome = "ambiguous"
                elif limited or page.omissions:
                    link.outcome = "unknown"
                continue
            if target.outcome == "filtered":
                link.outcome = "excluded"
            elif target.outcome == "robots_blocked":
                link.outcome = "robots_blocked"
            elif target.outcome == "timeout":
                link.outcome = "timeout"
            elif target.status_source == "origin_error" and target.status in (404, 410):
                link.outcome = "broken"
                broken[link.url].add(page.url)
            elif target.outcome in (
                "retained",
                "duplicate_content",
                "duplicate_canonical",
            ):
                link.outcome = "visited"
            else:
                link.outcome = "failed"
    for urls in groups.values():
        if len(urls) > 1:
            add("duplicate_title", sorted(urls), count=len(urls))
    for url, sources in broken.items():
        add("broken_link", sorted(sources), url)
    return sorted(findings, key=lambda f: f.id)


def _label_queries(scope: Scope, pages: list[Observation]) -> None:
    """Assign report-local ordinals. Never export a hash of a query or use it in finding IDs."""
    variants: dict[str, dict[str, int]] = defaultdict(dict)

    def label(url: str) -> str:
        path, sep, query = url.partition("?")
        if not sep:
            return url
        group = variants[path]
        ordinal = group.setdefault(query, len(group) + 1)
        return f"{path}?redacted={ordinal}"

    scope.seed = label(scope.seed)
    for page in pages:
        page.url = label(page.url)
        if page.final_url:
            page.final_url = label(page.final_url)
        if page.canonical:
            page.canonical = label(page.canonical)
        if page.redirects:
            page.redirects = [label(url) for url in page.redirects]
        for link in page.links or []:
            link.url = label(link.url)


def analyze(meta: dict, evidence: Evidence, *, legacy: bool = False) -> CrawlAuditV1:
    """Analyze an immutable input. Results are stable across discovery order."""
    evidence = evidence.model_copy(deep=True)
    scope = scope_for(meta.get("payload") or {})
    pages = sorted(evidence.pages, key=lambda page: page.url)
    for page in pages:
        page.omissions.sort()
        if page.links:
            page.links.sort(key=lambda link: link.url)
    _label_queries(scope, pages)
    pages.sort(key=lambda p: p.url)
    for page in pages:
        if page.links:
            page.links.sort(key=lambda link: link.url)
    findings = _findings(pages, scope, bool(evidence.omissions))
    omissions = sorted(set(evidence.omissions).union(*(p.omissions for p in pages)))
    totals = Counter(f.rule for f in findings)
    outcomes = Counter(link.outcome for p in pages for link in p.links or [])
    summary = {
        "pages": len(pages),
        "pages_with_image_evidence": sum(p.images is not None for p in pages),
        "pages_with_link_evidence": sum(p.links is not None for p in pages),
        "findings": len(findings),
        "links": sum(outcomes.values()),
        "missing_alt": sum(p.images.missing for p in pages if p.images),
        "empty_alt": sum(p.images.empty for p in pages if p.images),
        **{
            k: totals[k] for k in ("duplicate_title", "broken_link", "broken_canonical")
        },
        **{f"links_{k}": outcomes[k] for k in sorted(outcomes)},
    }
    partial = bool(
        legacy
        or omissions
        or evidence.reason not in (None, "frontier_exhausted")
        or not pages
        or any(p.images is None or p.links is None or p.headings is None for p in pages)
        or any(
            p.outcome not in ("retained", "duplicate_content", "duplicate_canonical")
            for p in pages
        )
        or any(k != "visited" for k in outcomes)
    )
    return CrawlAuditV1(
        version="crawl-audit/1",
        job_id=meta["id"],
        created_at=meta.get("created_at"),
        completed_at=meta.get("completed_at"),
        scope=scope,
        coverage=Coverage(
            source="legacy" if legacy else "observed",
            partial=partial,
            counts=evidence.counts,
            reason=evidence.reason,
            omissions=omissions,
            limits={},
        ),
        summary=summary,
        findings=findings,
        pages=pages,
    )


def _literal(value: Any) -> str:
    # JSON flow values are valid YAML. Escape line separators, Markdown fences
    # and raw HTML even in page titles controlled by the crawled site.
    return (
        json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)
        .replace("\u0085", "\\u0085")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace(chr(96), "\\u0060")
    )


def _markdown(report: CrawlAuditV1) -> Iterator[bytes]:
    header = report.model_dump(exclude={"pages", "findings"})
    lines = [
        "---",
        *(f"{k}: {_literal(v)}" for k, v in header.items()),
        "---",
        "",
        "# Crawl audit",
        "",
        f"{len(report.pages)} URLs reviewed. {len(report.findings)} findings.",
        "Coverage is partial. Unknown fields are shown as null."
        if report.coverage.partial
        else "Coverage is limited to the observed crawl scope.",
        "",
        "## Findings",
        "",
    ]
    if not report.findings:
        lines.append("No findings in the available evidence.")
    yield ("\n".join(lines) + "\n").encode()
    for f in report.findings:
        lines = []
        lines.extend(
            [
                f"### {f.id}",
                "",
                f"{f.severity.upper()} · {f.rule.replace('_', ' ')} · {f.count}",
                "",
            ]
        )
        if f.target:
            lines.append(f"    Target: {_literal(f.target)}")
        lines.extend(f"    URL: {_literal(url)}" for url in f.urls)
        lines.append("")
        yield ("\n".join(lines) + "\n").encode()
    yield b"\n## Pages\n"
    for i, page in enumerate(report.pages, 1):
        lines = ["", f"### Page {i} · {page.outcome.replace('_', ' ')}", ""]
        for key, value in page.model_dump().items():
            label = key.replace("_", " ").capitalize()
            if key in {"links", "headings"} and value:
                lines.append(f"    {label}:")
                for item in value:
                    if key == "links":
                        lines.append(
                            f"      {item['relation']} · {item['outcome']} · {_literal(item['url'])}"
                        )
                    else:
                        lines.append(
                            f"      H{item['level']} · {_literal(item['text'])}"
                        )
            else:
                lines.append(f"    {label}: {_literal(value)}")
        yield ("\n".join(lines) + "\n").encode()


def render_chunks(
    report: CrawlAuditV1, format: Literal["markdown", "json"] = "markdown"
) -> Iterator[bytes]:
    """Emit one complete document with no page-count or serialized-size cutoff."""
    if format == "markdown":
        yield from _markdown(report)
    elif format == "json":
        yield report.model_dump_json(exclude={"pages", "findings"})[:-1].encode()
        for key, items in (("findings", report.findings), ("pages", report.pages)):
            yield f',"{key}":['.encode()
            for i, item in enumerate(items):
                if i:
                    yield b","
                yield item.model_dump_json().encode()
            yield b"]"
        yield b"}"
    else:
        raise ValueError("Unsupported audit format")


def render(
    report: CrawlAuditV1, format: Literal["markdown", "json"] = "markdown"
) -> bytes:
    """Materialize a report for callers that need the complete bytes."""
    return b"".join(render_chunks(report, format))
