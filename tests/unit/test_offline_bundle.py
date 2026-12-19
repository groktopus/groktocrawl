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


@pytest.mark.parametrize(
    ("profile", "verification"),
    [("ask", "citation_validated"), ("deep", "source_reviewed")],
)
def test_whole_run_keeps_copy_bytes_and_navigates_by_snapshot(profile, verification):
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from agent.experimental.portal_presentation import (
        PortalCitation,
        PortalPresentation,
        PortalSource,
    )

    now = datetime.now(UTC)
    copy = 'Opening [7]\n\n```python\nprint("[7]")\n```\n\n[7]: <https://example.org/redirect> "Title"\n'
    presentation = PortalPresentation(
        schema_version="portal-research-result/1",
        profile=profile,
        objective="Review <script>original</script> & its sources",
        verification=verification,
        run_id=uuid4(),
        research_id=uuid4(),
        admitted_at=now - timedelta(seconds=1),
        completed_at=now,
        expires_at=now + timedelta(days=30),
        answer_markdown="Opening [7]\n\n<iframe src='https://untrusted.test/'>\n",
        copy_markdown=copy,
        sources=(
            {
                "url": SECOND.url,
                "title": "Title",
                "snapshot_id": SECOND.snapshot_id,
                "availability": "retained",
            },
        ),
        citations=(
            {
                "index": 7,
                "source_index": 1,
                "url": SECOND.url,
                "snapshot_id": SECOND.snapshot_id,
            },
        ),
    )
    data = offline.build_bundle(
        [SECOND, FIRST], frozenset({"markdown"}), presentation=presentation
    )
    with ZipFile(BytesIO(data)) as archive:
        assert archive.read("research.md") == copy.encode("utf-8")
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["completeness"] == "complete"
        assert manifest["research"]["citations"][0]["snapshot_id"] == SECOND.snapshot_id
        assert manifest["research"]["objective"] == presentation.objective
        assert manifest["research"]["profile"] == profile
        assert (
            manifest["research"]["expires_at"]
            == presentation.model_dump(mode="json")["expires_at"]
        )
        assert (
            manifest["snapshot_paths"][SECOND.snapshot_id] == "sources/0002/index.html"
        )
        assert len(manifest["sources"]) == 2
        page = BeautifulSoup(archive.read("index.html"), "html.parser")
        assert not page.select("script,iframe,[src]")
        assert page.find("a", string="Title")["href"] == "sources/0002/index.html"
        assert all("://" not in link["href"] for link in page.select("[href]"))
        for line in archive.read("checksums.sha256").decode().splitlines():
            sha, path = line.split("  ")
            assert hashlib.sha256(archive.read(path)).hexdigest() == sha

    data = offline.build_bundle([FIRST, SECOND], presentation=presentation)
    with ZipFile(BytesIO(data)) as archive:
        summary = json.loads(archive.read("manifest.json"))
        assert summary["completeness"] == "partial"
        assert any(
            row["snapshot_id"] == SECOND.snapshot_id for row in summary["omissions"]
        )
    with pytest.raises(ValueError, match="identities"):
        offline.build_bundle([FIRST], presentation=presentation)

    empty = presentation.model_copy(update={"sources": (), "citations": ()})
    with ZipFile(BytesIO(offline.build_bundle([], presentation=empty))) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["completeness"] == "partial"
        assert manifest["omissions"] == [
            {"snapshot_id": None, "omissions": ["no retained evidence"]}
        ]
        assert archive.read("research.md") == copy.encode("utf-8")

    missing = presentation.model_copy(
        update={
            "sources": (
                PortalSource(
                    url=SECOND.url,
                    title="Title",
                    snapshot_id=None,
                    availability="unavailable",
                ),
            ),
            "citations": (
                PortalCitation(
                    index=7, source_index=1, url=SECOND.url, snapshot_id=None
                ),
            ),
        }
    )
    with ZipFile(
        BytesIO(offline.build_bundle([], frozenset({"markdown"}), presentation=missing))
    ) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["completeness"] == "partial"
        assert manifest["research"]["citations"][0]["snapshot_id"] is None
        assert manifest["omissions"] == [
            {
                "snapshot_id": None,
                "source_index": 1,
                "omissions": ["source body unavailable"],
            }
        ]
        offline_index = BeautifulSoup(archive.read("index.html"), "html.parser")
        assert "Title (body unavailable)" in offline_index.get_text()
