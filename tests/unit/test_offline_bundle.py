"""Offline archives never consult a network or use source-controlled paths."""

import hashlib
import json
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

import pytest
from agent.outputs import offline
from bs4 import BeautifulSoup

FIRST = offline.Snapshot(
    "../a",
    "https://example.org/index.html",
    "2026-12-01T00:00:00Z",
    "![image](https://invalid.example/x)<script>alert(1)</script>",
    """<head><base href="/docs/"><style>@import 'https://invalid.example';</style></head>
    <h1 onclick="alert(1)">Hello</h1><script>alert(2)</script>
    <form><input autofocus onfocus="alert(3)"></form>
    <img src="https://invalid.example/x" srcset="/evil 2x" alt="&lt;svg&gt;">
    <iframe src="/evil"></iframe><svg onload="alert(4)"></svg>
    <a href="index.html#abc">Read next</a>
    <a href="javascript:alert(5)">Outside</a>""",
)
SECOND = offline.Snapshot(
    "b",
    "https://example.org/redirect",
    None,
    "Next",
    final_url="https://example.org/docs/index.html",
)


def test_offline_integrity_and_navigation():
    data = offline.build_bundle([SECOND, FIRST])
    assert data == offline.build_bundle([FIRST, SECOND])
    with ZipFile(BytesIO(data)) as archive:
        assert all(
            ".." not in name and not name.startswith("/") for name in archive.namelist()
        )
        manifest = json.loads(archive.read("manifest.json"))
        for name, digest in manifest["sha256"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == digest
        lines = archive.read("checksums.sha256").decode().splitlines()
        assert len(lines) == len(archive.namelist()) - 1
        for line in lines:
            digest, name = line.split("  ")
            assert hashlib.sha256(archive.read(name)).hexdigest() == digest
        assert manifest["sources"][1]["omissions"] == ["html unavailable"]
        assert manifest["sources"][0]["snapshot_id"] == "../a"
        page = BeautifulSoup(archive.read("sources/0001/index.html"), "html.parser")
        assert page.find("h1", string="Hello")
        assert not page.select(
            "script,form,svg,iframe,style,base,img,[onclick],[src],[srcset]"
        )
        assert page.find("a", string="Read next")["href"] == "../0002/index.html"
        assert not page.find("a", string="Outside")
        assert archive.read("sources/0001/content.md.txt").decode() == FIRST.markdown


def test_selection_and_ambiguous_identity():
    duplicate = replace(SECOND, snapshot_id="c")
    with ZipFile(
        BytesIO(offline.build_bundle([FIRST, SECOND, duplicate], frozenset({"html"})))
    ) as archive:
        assert b"../0002/" not in archive.read("sources/0001/index.html")
        assert all("content.md" not in path for path in archive.namelist())
        assert FIRST.markdown.encode() not in archive.read("sources/0001/index.html")
    with ZipFile(
        BytesIO(offline.build_bundle([FIRST], frozenset({"markdown"})))
    ) as archive:
        assert b"Read next" not in archive.read("sources/0001/index.html")


def test_invalid_or_empty_selection():
    for selection in (frozenset(), frozenset({"zip"})):
        with pytest.raises(ValueError, match="formats"):
            offline.build_bundle([FIRST], selection)
    with pytest.raises(ValueError, match="no selected"):
        offline.build_bundle([SECOND], frozenset({"html"}))
    with pytest.raises(ValueError, match="duplicate"):
        offline.build_bundle([FIRST, FIRST])


def test_budgets(monkeypatch):
    with pytest.raises(ValueError, match="count"):
        offline.build_bundle([FIRST] * (offline.MAX_SOURCES + 1))
    monkeypatch.setattr(offline, "MAX_OUTPUT", 8)
    with pytest.raises(ValueError, match="archive exceeds"):
        offline.build_bundle([FIRST])
    monkeypatch.setattr(offline, "MAX_INPUT", 8)
    with pytest.raises(ValueError, match="input exceeds"):
        offline.build_bundle([FIRST])
