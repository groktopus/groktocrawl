"""Discover responsive image declarations without loading any resources."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from math import isfinite
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

_SPACE = " \t\n\r\f"
# Bound new metadata independently of the existing number of ordinary images.
_MAX_SET = 65536
_MAX_VARIANTS = 64
_PAGE_BUDGET = 524288
_TRANSPARENT = {
    "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==",
    "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7",
}


@dataclass(frozen=True)
class ImageCandidate:
    url: str
    width: int | None = None
    density: float | None = None
    media: str | None = None
    type: str | None = None


@dataclass
class DiscoveredImage:
    tag: Tag
    src: str
    current: str
    own: list[ImageCandidate]
    sources: list[ImageCandidate]

    def select_primary_url(self, remove_data: bool) -> str:
        for url in (self.src, self.current, *(c.url for c in self.own + self.sources)):
            if (
                url
                and url not in _TRANSPARENT
                and not (remove_data and url.lower().startswith("data:"))
            ):
                return url
        return self.src if not remove_data else ""


def _resolve(base: str, value: str) -> str:
    value = value.strip()
    if not value or value.startswith("#") or any(c in value for c in "\r\n\t\0"):
        return ""
    try:
        url = urljoin(base, value)
        parts = urlsplit(url)
        if parts.scheme in ("http", "https"):
            return url if parts.hostname else ""
        if parts.scheme in ("", "data"):
            return url
    except ValueError:
        pass
    return ""


def parse_srcset(
    value: str, base: str, media: str | None = None, mime: str | None = None
) -> Iterator[ImageCandidate]:
    """Read the URL through whitespace (commas can be part of the URL)."""
    pos = 0
    while pos < len(value):
        if value[pos] in _SPACE + ",":
            pos += 1
            continue
        start = pos
        while pos < len(value) and value[pos] not in _SPACE:
            pos += 1
        token = value[start:pos]
        descriptor = ""
        if not token.endswith(","):
            end = value.find(",", pos)
            end = len(value) if end < 0 else end
            descriptor = value[pos:end].strip(_SPACE)
            pos = end + 1
        url = _resolve(base, token.rstrip(","))
        if not url or len(url) > 8192:
            continue
        width = None
        density = None
        if re.fullmatch(r"[0-9]{1,9}w", descriptor):
            width = int(descriptor[:-1])
            if not width:
                continue
        elif re.fullmatch(
            r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?x", descriptor
        ):
            density = float(descriptor[:-1])
            if not isfinite(density) or density <= 0:
                continue
        elif descriptor:
            continue
        yield ImageCandidate(url, width, density, media, mime)


def _collect(
    tag: Tag,
    target: list[ImageCandidate],
    base: str,
    seen: set[ImageCandidate],
    budget: int,
) -> int:
    value = str(tag.get("srcset", ""))
    if not value or len(value) > min(budget, _MAX_SET):
        return budget
    budget -= len(value)
    media = mime = None
    if tag.name == "source":
        media = str(tag.get("media", "")).strip() or None
        mime = str(tag.get("type", "")).strip() or None
    for candidate in parse_srcset(value, base, media, mime):
        cost = 64 + len(candidate.url) + len(media or "") + len(mime or "")
        if cost > budget or len(seen) >= _MAX_VARIANTS:
            break
        if candidate not in seen:
            seen.add(candidate)
            target.append(candidate)
            budget -= cost
    return budget


def discover_images(
    html: str, base: str = "", observed: list[dict] | None = None
) -> list[DiscoveredImage]:
    soup = BeautifulSoup(html, "html.parser")
    base_tag = soup.find("base", href=True)
    if isinstance(base_tag, Tag):
        resolved = _resolve(base, str(base_tag["href"]))
        if resolved and not resolved.startswith("data:"):
            base = resolved
    tags = soup.find_all("img")
    records = []
    budget = _PAGE_BUDGET
    for index, img in enumerate(tags):
        src = str(img.get("src", ""))
        current = ""
        if observed and len(tags) == len(observed):
            item = observed[index]
            if item.get("src") == src and item.get("set") == img.get("srcset", ""):
                current = _resolve(base, item.get("current", ""))
        own: list[ImageCandidate] = []
        sources: list[ImageCandidate] = []
        seen: set[ImageCandidate] = set()

        budget = _collect(img, own, base, seen, budget)
        if img.parent and img.parent.name == "picture":
            for sibling in img.parent.children:
                if isinstance(sibling, Tag) and sibling.name == "img":
                    break
                if not budget or len(seen) >= _MAX_VARIANTS:
                    break
                if isinstance(sibling, Tag) and sibling.name == "source":
                    budget = _collect(sibling, sources, base, seen, budget)
        records.append(DiscoveredImage(img, _resolve(base, src), current, own, sources))
    return records
