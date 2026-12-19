"""Stable portal Copy Markdown rendered from accepted source and citation rows."""

import re
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

from .portal_presentation import PortalCitation, PortalSource

_TOP_LEVEL_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\r\n]*)")
_INLINE = re.compile(
    r"\\[^\r\n]|(?<!`)(`+)(?!`)(?:[^\r\n]|\r?\n(?![ \t]*\r?\n))*?(?<!`)\1(?!`)"
    r"|\[(\d+)\](?=\[(\d+)\])"
)
_TITLE_SPECIAL = re.compile(r"[\\\[\]*_`<>&~|]")
_URL_ENTITY = re.compile(r"&(?=(?:#\d+|#x[\da-f]+|[a-z][\da-z]+);)", re.IGNORECASE)


def copy_markdown(
    answer: str,
    sources: tuple[PortalSource, ...],
    citations: tuple[PortalCitation, ...],
) -> str:
    if not citations:
        return answer
    linked: set[str] = set()
    labels = []
    definitions = []
    for item in citations:
        source = sources[item.source_index - 1]
        if source.url is None:
            label = source.title or "Retained source"
        else:
            label = source.title or urlsplit(source.url).netloc
        label = _TITLE_SPECIAL.sub(r"\\\g<0>", " ".join(label.split()))
        if source.url is None:
            labels.append(f"{item.index}. {label}")
            continue
        destination = _URL_ENTITY.sub(
            "&amp;",
            source.url.replace("<", "%3C").replace(">", "%3E").replace("\\", "%5C"),
        )
        definitions.append(f"[{item.index}]: <{destination}>")
        labels.append(f"{item.index}. [{label}][{item.index}]")
        linked.add(str(item.index))

    if any(not label.startswith(f"{i}. ") for i, label in enumerate(labels, 1)):
        labels = ["- " + label.replace(".", r"\.", 1) for label in labels]
    env: dict = {}
    tokens = MarkdownIt("commonmark").parse(answer, env)
    protected = {
        line
        for token in tokens
        if token.type in {"fence", "code_block", "html_block"} and token.map
        for line in range(*token.map)
    }
    lines = answer.splitlines(keepends=True)
    paragraphs: list[str] = []
    current: list[str] = []

    def separate(match: re.Match) -> str:
        _, left, right = match.groups()
        return match[0] + (" " if left in linked and right in linked else "")

    for index, line in enumerate(lines):
        if index in protected or not line.strip():
            paragraphs.append(_INLINE.sub(separate, "".join(current)))
            current.clear()
            paragraphs.append(line)
        else:
            current.append(line)
    paragraphs.append(_INLINE.sub(separate, "".join(current)))

    # A top-level open fence consumes appended sections. Close it at the end,
    # preserving the literal lines. Unindented sections close nested containers.
    for token in tokens:
        if token.type != "fence" or token.level or not token.map:
            continue
        start, end = token.map
        if end < len(lines):
            continue
        delimiter = _TOP_LEVEL_FENCE.match(lines[start])
        if delimiter is None:
            continue
        marker = delimiter[1]
        close = _TOP_LEVEL_FENCE.match(lines[-1]) if end - start > 1 else None
        if not (close and close[1].startswith(marker) and not close[2].strip()):
            paragraphs.append(("" if answer.endswith("\n") else "\n") + marker)
    parts = ["".join(paragraphs), "## Sources", "\n".join(labels)]
    if definitions:
        references = "\n".join(definitions)
        if linked.intersection(env.get("references", {})):
            parts.insert(0, references)
        else:
            parts.append(references)
    return "\n\n".join(parts)
