"""The oracle is the fixture contract, independent of the audit analysis."""

import json
import re
from pathlib import Path

import jsonschema
import pytest
import yaml
from agent import crawl_audit as audit
from pydantic import ValidationError

ROOT = "https://migration.test/"
META = {
    "id": "fixture",
    "payload": {
        "url": ROOT,
        "ignore_query_parameters": False,
        "scrape_options": {"headers": {"Authorization": "private"}},
    },
}
SCHEMA = Path(__file__).resolve().parents[2] / "docs/specs/crawl-audit/v1.schema.json"


def observed():
    def page(path, title):
        row = audit.unknown(ROOT + path, "retained")
        row.title = title
        row.metadata_source = "discovery"
        return row

    first = page("a", "Handbook")
    second = page("b", " handbook  ")
    alias = page("old", "Handbook")
    alias.final_url = first.url
    alias.outcome = "duplicate_content"
    second.canonical = ROOT + "gone"
    first.images = audit.ImageCounts(missing=1, empty=1, whitespace=1, present=1)
    first.links = [
        audit.Link(url=ROOT + p, relation="internal", outcome="unvisited")
        for p in (
            "gone",
            "later",
            "private",
            "skip",
            "timeout",
            "forbidden",
            "transport",
            "alias?redacted=1",
        )
    ]
    second.links = [first.links[0]]
    rows = [first, second, alias]
    for path, outcome, status in [
        ("gone", "http_error", 404),
        ("private", "robots_blocked", None),
        ("skip", "filtered", None),
        ("timeout", "timeout", None),
        ("forbidden", "http_error", 403),
        ("transport", "http_error", 502),
        ("alias", "retained", None),
    ]:
        row = audit.unknown(ROOT + path, outcome)
        row.status = status
        row.status_source = "origin_error" if status else None
        rows.append(row)
    return audit.Evidence(
        version="crawl-observations/1", pages=rows, counts={}, reason=None, omissions=[]
    )


def test_known_facts_and_stable_order():
    data = observed()
    report = audit.analyze(META, data)
    assert report.summary["links"] == 9
    assert report.summary["links_broken"] == 2
    assert report.summary["broken_link"] == 1
    assert report.summary["empty_alt"] == report.summary["missing_alt"] == 1
    assert {f.rule for f in report.findings} == {
        "duplicate_title",
        "broken_link",
        "broken_canonical",
        "missing_alt",
    }
    assert next(f.urls for f in report.findings if f.rule == "duplicate_title") == [
        ROOT + "a",
        ROOT + "b",
    ]
    assert {
        link.url.split("/")[-1]: link.outcome
        for p in report.pages
        for link in p.links or []
    } == {
        "gone": "broken",
        "later": "unvisited",
        "private": "robots_blocked",
        "skip": "excluded",
        "timeout": "timeout",
        "forbidden": "failed",
        "transport": "failed",
        "alias?redacted=1": "unvisited",
    }
    assert all(link.outcome == "unvisited" for link in data.pages[0].links)
    data.pages.reverse()
    for p in data.pages:
        if p.links:
            p.links.reverse()
    assert audit.analyze(META, data) == report


def test_schema_and_markdown_agree():
    evidence = observed()
    evidence.pages[0].description = (
        "雪\n---\n<script>alert(1)</script>\n" + chr(96) * 3 + "\u2028## Fake"
    )
    report = audit.analyze(META, evidence)
    body = json.loads(audit.render(report, "json"))
    schema = json.loads(SCHEMA.read_text())
    assert schema == audit.CrawlAuditV1.model_json_schema()
    jsonschema.validate(body, schema)
    md = audit.render(report).decode()
    head, content = md.removeprefix("---\n").split("\n---\n", 1)
    assert yaml.safe_load(head) == {
        k: v for k, v in body.items() if k not in {"findings", "pages"}
    }
    assert re.findall(r"^### ([a-z_]+-[0-9a-f]+)$", content, re.MULTILINE) == [
        f["id"] for f in body["findings"]
    ]
    assert "雪" in md and "<script>" not in md and "\n## Fake" not in md
    for f in body["findings"]:
        block = content.split("### " + f["id"] + "\n")[1].split("\n### ")[0]
        assert f["severity"].upper() in block
        assert [json.loads(x) for x in re.findall("    URL: (.*)", block)] == f["urls"]
        if f["target"]:
            assert json.dumps(f["target"]) in block
    with pytest.raises(ValidationError):
        audit.CrawlAuditV1.model_validate({**body, "body": "private"})
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**body, "version": "future"}, schema)


def test_historical_unknowns_and_redaction():
    url = "https://user:secret@migration.test/a?signature=secret#anchor"
    data = {
        "pages": [
            {
                "url": url,
                "markdown": "BODY_SENTINEL",
                "status_code": 200,
                "title": "Title",
                "images": [{"alt": ""}],
            },
            {"url": ROOT, "title": "Title"},
        ],
        "errors": [
            {"url": ROOT + "bad", "error": "HTTP 404", "error_type": "http_error"}
        ],
    }
    report = audit.analyze(META, audit.historical(data), legacy=True)
    assert not report.findings and report.coverage.partial
    assert all(
        p.status is p.images is p.links is p.headings is None for p in report.pages
    )
    for fmt in ("markdown", "json"):
        raw = audit.render(report, fmt)
        for value in (b"BODY_SENTINEL", b"secret", b"signature", b"Authorization"):
            assert value not in raw
    assert audit.public_url(url) == audit.public_url(url + "?x")
    assert audit.public_url(url) != audit.public_url(url.replace("signature", "other"))
    assert audit.public_url("http://[") is None


def test_complete_history_and_conflicting_evidence():
    rows = [{"url": ROOT + str(i)} for i in range(200)]
    one = audit.historical({"pages": rows})
    two = audit.historical({"pages": rows[::-1]})
    assert len(one.pages) == 200
    assert audit.analyze(META, one) == audit.analyze(META, two)
    data = observed()
    data.pages[3].status_source = None
    report = audit.analyze(
        {**META, "payload": {"url": ROOT, "ignore_query_parameters": True}}, data
    )
    assert report.summary["links_ambiguous"] == 1
    assert report.summary["broken_link"] == report.summary["broken_canonical"] == 0


def test_published_examples_stay_in_sync():
    sample = SCHEMA.with_name("legacy.json").read_bytes()
    report = audit.CrawlAuditV1.model_validate_json(sample)
    jsonschema.validate(json.loads(sample), json.loads(SCHEMA.read_text()))
    assert audit.render(report) == SCHEMA.with_name("legacy.md").read_bytes()
    assert report.coverage.partial and not report.findings


def test_complete_report_across_transport_boundaries():
    evidence = observed()
    evidence.pages.extend(
        audit.unknown(ROOT + f"z{i:04}", "retained") for i in range(1100)
    )
    last = evidence.pages[-1]
    last.links = [
        audit.Link(url=ROOT + str(i), relation="internal", outcome="unvisited")
        for i in range(64)
    ]
    last.links.append(
        audit.Link(url=ROOT + "gone", relation="internal", outcome="unvisited")
    )
    last.headings = [audit.Heading(level=2, text="heading" * 100)] * 65
    for page in evidence.pages[-1100:]:
        page.description = "雪" * 1400
    report = audit.analyze(META, evidence)
    assert report.summary["pages"] == len(evidence.pages)
    assert report.summary["links_broken"] == 3
    assert report.pages[-1].url in next(
        f.urls for f in report.findings if f.rule == "broken_link"
    )
    for fmt in ("json", "markdown"):
        chunks = list(audit.render_chunks(report, fmt))
        assert len(chunks) > 1100 and sum(map(len, chunks)) > 4 * 1024 * 1024
        assert last.url.encode() in b"".join(chunks)
    assert (
        audit.CrawlAuditV1.model_validate_json(audit.render(report, "json")) == report
    )


def test_query_identities_are_local_to_the_report():
    seed = ROOT + "?pin=1234"
    other = ROOT + "?pin=5678"
    data = audit.historical({"pages": [{"url": seed}, {"url": other}]})
    first = next(p for p in data.pages if p.url == audit.public_url(seed))
    first.canonical = audit.public_url(other)
    first.redirects = [audit.public_url(seed)]
    first.links = [
        audit.Link(
            url=audit.public_url(other), relation="internal", outcome="unvisited"
        )
    ]
    meta = {"id": "fixture", "payload": {"url": seed, "include_paths": ["pin=1234"]}}
    report = audit.analyze(meta, data)
    assert report.scope.seed == ROOT + "?redacted=1"
    assert report.pages[0].redirects == [report.scope.seed]
    assert (
        report.pages[0].canonical == report.pages[0].links[0].url == report.pages[1].url
    )
    assert report.pages[0].url != report.pages[1].url
    for fmt in ("json", "markdown"):
        raw = audit.render(report, fmt).decode()
        for query in ("pin=1234", "pin=5678"):
            assert query not in raw and audit.fingerprint(query) not in raw


def test_unknown_legacy_policy_and_incomplete_page():
    evidence = observed()
    evidence.pages[0].omissions.append("observation_failed")
    report = audit.analyze(
        {"id": "example", "payload": {"sitemap": "https://secret@host/?key=value"}},
        evidence,
    )
    assert report.scope.sitemap is None
    assert (
        next(
            link.outcome
            for p in report.pages
            for link in p.links or []
            if link.url == ROOT + "later"
        )
        == "unknown"
    )


def test_scope_controls_title_identity_and_unknown_coverage():
    data = observed()
    data.pages = data.pages[:2]
    for i, page in enumerate(data.pages):
        page.final_url = ROOT + "same?q=" + str(i)
        page.links = []
        page.images = None
        page.headings = None
    report = audit.analyze(
        {"id": "policy", "payload": {"ignore_query_parameters": True}}, data
    )
    assert report.coverage.partial
    assert report.summary["duplicate_title"] == 0
    assert audit.analyze(META, data).summary["duplicate_title"] == 1
