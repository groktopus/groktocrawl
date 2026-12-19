"""Build a bounded, reproducible archive from already authorized snapshots."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from io import BytesIO
from typing import TYPE_CHECKING
from urllib.parse import urldefrag, urljoin
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

if TYPE_CHECKING:
    from ..experimental.portal_presentation import PortalPresentation

WHOLE_RUN_FEATURE = "portal_retained_research_whole_run_exports"
WHOLE_RUN_WRITER = "offline/whole-run/1"

MAX_SOURCES = 64
MAX_INPUT = 8 * 1024 * 1024
MAX_OUTPUT = 32 * 1024 * 1024
MAX_HTML = 512 * 1024
FORMATS = frozenset({"html", "markdown"})
_TAGS = frozenset(
    [
        "article",
        "section",
        "p",
        "ul",
        "ol",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "strong",
        "em",
        "code",
        "pre",
        "blockquote",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
        "b",
        "i",
        "dl",
        "dt",
        "dd",
        "figure",
        "figcaption",
    ]
)
_HEAD = (
    '<!doctype html><html lang="en"><meta charset="utf-8">'
    '<meta http-equiv="Content-Security-Policy" '
    "content=\"default-src 'none'; base-uri 'none'; form-action 'none'\">"
    "<title>Offline evidence</title><body>"
)


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    url: str | None
    captured_at: str | None
    markdown: str
    html: str | None = None
    final_url: str | None = None
    omission: str | None = None


class _Reader(HTMLParser):
    """Emit fresh markup. Only generated relative paths enter attributes."""

    def __init__(self, base: str, targets: dict[str, str | None]) -> None:
        super().__init__()
        self.base = base
        self.has_base = False
        self.targets = targets
        self.parts: list[str] = []
        self.stack: list[str] = []
        self.suppressed = ""
        self.missing_links = 0
        self.images = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "base" and self.suppressed in {"", "head"} and not self.has_base:
            href = dict(attrs).get("href")
            if href:
                self.base = urljoin(self.base, href)
                self.has_base = True
        if self.suppressed:
            return
        if tag in {"script", "style", "head", "template", "iframe", "object"}:
            self.suppressed = tag
        elif tag == "br":
            self.parts.append("<br>")
        elif tag == "img":
            self.images += 1
            self.parts.append(escape(dict(attrs).get("alt") or "[image omitted]"))
        elif tag in _TAGS or tag == "a":
            if len(self.stack) >= 128:
                raise ValueError("excessive HTML nesting")
            if tag == "a":
                href = dict(attrs).get("href")
                target = (
                    self.targets.get(urldefrag(urljoin(self.base, href)).url)
                    if href
                    else None
                )
                if not target:
                    self.missing_links += 1
                    return
                self.parts.append(f'<a href="../{target}/index.html">')
            else:
                self.parts.append(f"<{tag}>")
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.suppressed:
            if tag == self.suppressed:
                self.suppressed = ""
        elif self.stack and self.stack[-1] == tag:
            self.parts.append(f"</{self.stack.pop()}>")

    def handle_data(self, data: str) -> None:
        if not self.suppressed:
            self.parts.append(escape(data))

    def render(self, markup: str) -> str:
        self.feed(markup)
        self.close()
        while self.stack:
            self.parts.append(f"</{self.stack.pop()}>")
        return "".join(self.parts)


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_bundle(
    snapshots: list[Snapshot],
    formats: frozenset[str] = FORMATS,
    *,
    presentation: PortalPresentation | None = None,
) -> bytes:
    if not formats or not formats <= FORMATS:
        raise ValueError("unsupported evidence formats")
    if len(snapshots) > MAX_SOURCES or (not snapshots and presentation is None):
        raise ValueError("invalid source count")
    ordered = sorted(snapshots, key=lambda s: s.snapshot_id)
    if len({s.snapshot_id for s in ordered}) != len(ordered):
        raise ValueError("duplicate snapshot")
    targets: dict[str, str | None] = {}
    size = (
        len(presentation.answer_markdown.encode())
        + len(presentation.copy_markdown.encode())
        if presentation
        else 0
    )
    if size > MAX_INPUT:
        raise ValueError("evidence input exceeds budget")
    for i, source in enumerate(ordered, 1):
        for field in vars(source).values():
            if field:
                size += len(field.encode())
                if size > MAX_INPUT:
                    raise ValueError("evidence input exceeds budget")
        for alias in {source.url, source.final_url}:
            if alias:
                key = urldefrag(alias).url
                path = f"{i:04}"
                if targets.setdefault(key, path) != path:
                    targets[key] = None

    files: dict[str, bytes] = {}
    hashes: dict[str, str] = {}
    total = 0

    def put(name: str, text: str) -> None:
        nonlocal total
        data = text.encode()
        total += len(data)
        if total > MAX_OUTPUT:
            raise ValueError("archive exceeds budget")
        files[name] = data
        hashes[name] = _digest(data)

    records = []
    index = [_HEAD]
    report_fields: dict[str, object] = {}
    if presentation:
        report_fields, report_index = _render_report(presentation, ordered)
        index.extend(report_index)
        put("research.md", presentation.copy_markdown)
    index.append("<h1>Retained evidence</h1><ol>")
    usable = False
    for i, source in enumerate(ordered, 1):
        prefix = f"sources/{i:04}/"
        label = source.url or source.snapshot_id
        omissions = []
        original = {}
        page = [
            _HEAD,
            '<a href="../../index.html">All sources</a>',
            f"<h1>{escape(label)}</h1>",
            escape(source.captured_at or "Capture time unknown"),
        ]
        if "markdown" in formats:
            if source.markdown.strip():
                original["markdown"] = _digest(source.markdown.encode())
                # Plain-text extension prevents automatic rendering of remote embeds.
                put(prefix + "content.md.txt", source.markdown)
                page.append(
                    '<p><a href="content.md.txt">Markdown source (plain text)</a></p>'
                )
                page.append(
                    f"<details open><summary>Extracted text</summary><pre>{escape(source.markdown)}</pre></details>"
                )
                usable = True
            else:
                omissions.append("markdown unavailable")
        if "html" in formats:
            if not source.html:
                omissions.append(source.omission or "html unavailable")
            elif len(source.html.encode()) > MAX_HTML:
                omissions.append("html exceeds budget")
            else:
                original["html"] = _digest(source.html.encode())
                reader = _Reader(source.final_url or source.url or "", targets)
                try:
                    rendered = reader.render(source.html)
                except (ValueError, AssertionError):
                    rendered = ""
                if rendered.strip():
                    page.append(rendered)
                    usable = True
                else:
                    omissions.append("html unreadable")
                if reader.images:
                    omissions.append(f"{reader.images} images omitted")
                if reader.missing_links:
                    omissions.append(f"{reader.missing_links} unresolved links")
        note = escape(", ".join(omissions))
        put(prefix + "index.html", "".join(page) + f"<p>{note}</p></body></html>")
        index.append(
            f'<li><a href="{prefix}index.html">{escape(label)}</a> · {escape(source.captured_at or "unknown date")} {note}</li>'
        )
        record = {
            "snapshot_id": source.snapshot_id,
            "url": source.url,
            "final_url": source.final_url,
            "captured_at": source.captured_at,
            "original_sha256": original,
            "files": sorted(name for name in files if name.startswith(prefix)),
            "omissions": omissions,
        }
        put(prefix + "metadata.json", _json(record))
        records.append(record)
    if not usable and presentation is None:
        raise ValueError("no selected representation available")
    if presentation:
        archive_omissions: list[dict[str, object]] = [
            {"snapshot_id": item["snapshot_id"], "omissions": item["omissions"]}
            for item in records
            if item["omissions"]
        ]
        archive_omissions.extend(
            {
                "snapshot_id": None,
                "source_index": i,
                "omissions": ["source body unavailable"],
            }
            for i, item in enumerate(presentation.sources, 1)
            if item.availability == "unavailable"
        )
        if not snapshots and not archive_omissions:
            archive_omissions.append(
                {"snapshot_id": None, "omissions": ["no retained evidence"]}
            )
        completeness = "partial" if archive_omissions or not usable else "complete"
        report_fields.update(
            scope="whole_run",
            completeness=completeness,
            omissions=archive_omissions,
        )
        index.append(
            f"</ol><p>Archive completeness: {completeness}.</p>"
            + (
                "<p>No retained source representation is available.</p>"
                if not usable
                else ""
            )
        )
    else:
        index.append("</ol>")
    put("index.html", "".join(index) + "</body></html>")
    put(
        "README.txt",
        "Open index.html offline. HTML was rebuilt with local links only. Scripts, styling, forms and embedded resources are excluded. Markdown is plain text.\n",
    )
    put(
        "manifest.json",
        _json(
            {
                "version": 1,
                "generator": WHOLE_RUN_WRITER if presentation else "offline/1",
                **report_fields,
                "formats": sorted(formats),
                "sources": records,
                "sha256": hashes,
            }
        ),
    )
    put(
        "checksums.sha256",
        "".join(f"{digest}  {name}\n" for name, digest in sorted(hashes.items())),
    )
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in sorted(files.items()):
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    return buffer.getvalue()


def _render_report(
    presentation: PortalPresentation, snapshots: list[Snapshot]
) -> tuple[dict[str, object], list[str]]:
    paths = {
        snapshot.snapshot_id: f"sources/{index:04}/index.html"
        for index, snapshot in enumerate(snapshots, 1)
    }
    expected = {row.snapshot_id for row in presentation.sources if row.snapshot_id}
    if not expected <= paths.keys():
        raise ValueError("whole-run source identities do not match the presentation")
    index = [
        f"<h1>{escape(presentation.objective)}</h1>",
        f"<p>{escape(presentation.profile)} · {presentation.completed_at.isoformat()}</p>",
        '<p><a href="research.md" download>Download research Markdown</a></p>',
        f"<h2>Accepted answer</h2><pre>{escape(presentation.answer_markdown)}</pre>",
        "<h2>Citations</h2><ol>",
    ]
    for citation in presentation.citations:
        source = presentation.sources[citation.source_index - 1]
        label = escape(source.title or source.url or f"Source {citation.source_index}")
        path = (
            paths.get(citation.snapshot_id)
            if citation.snapshot_id is not None
            else None
        )
        link = (
            f'<a href="{path}">{label}</a>' if path else f"{label} (body unavailable)"
        )
        index.append(f"<li>Reference [{citation.index}] {link}</li>")
    index.append("</ol>")
    return {
        "research": presentation.model_dump(
            mode="json", exclude={"answer_markdown", "copy_markdown"}
        ),
        "snapshot_paths": paths,
    }, index
