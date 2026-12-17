"""Independent migration fixture. Expectations are fixed before report code."""

from collections import Counter
from urllib.parse import urlsplit

import httpx
import pytest
from agent.crawler import CrawlEngine, CrawlOptions

ROOT = "https://migration.test/"
TITLE = "Handbook"
MISSING = "/gone"
EXPECTED = Counter({"/": 1, "/a": 1, "/b": 1, "/old": 1, "/gone": 1, "/private": 1})


class Site:
    """Record scrape and discovery requests separately. No public network."""

    def __init__(self, *, fixed=False):
        self.fixed = fixed
        self.scrapes = Counter()
        self.discovery = Counter()

    def origin(self, request):
        path = request.url.path
        self.discovery[path] += 1
        if path == "/old":
            return httpx.Response(301, headers={"location": "/a"})
        if path == "/":
            body = """
            <title>Migration</title><meta name="description" content="A site">
            <h1>Welcome</h1><h3>Explore</h3>
            <img src="/1"><img src="/2" alt=""><img src="/3" alt="River">
            <a href="https://migration.test/a">A</a><a href="/a#top">again</a>
            <a href="/b">B</a><a href="/old">Alias</a><a href="/gone">Gone</a>
            <a href="/private">Private</a><a href="/skip">Excluded</a>
            <a href="https://migration.test.invalid/">External</a>"""
        elif path == "/a":
            body = '<title>Handbook</title><a href="/later">Deep</a>'
        elif path == "/b":
            title = "Revised" if self.fixed else TITLE
            body = f'<title>{title}</title><link rel="canonical" href="/gone">'
        else:
            assert self.fixed and path == MISSING
            body = "<title>Restored</title>"
        return httpx.Response(200, text=body)

    async def scrape(self, url, **kwargs):
        path = urlsplit(url).path
        self.scrapes[path] += 1
        if path == "/private":
            return {"success": False, "error_code": "ROBOTS_BLOCKED", "error": "robots"}
        if path == MISSING and not self.fixed:
            return {
                "success": False,
                "error_code": "HTTP_ERROR",
                "error": "HTTP 404",
                "http_status": 404,
            }
        return {
            "success": True,
            "data": {"markdown": "BODY_SENTINEL " + ("/a" if path == "/old" else path)},
        }

    async def run(self, **options):
        engine = CrawlEngine(
            self,
            options=CrawlOptions(
                max_depth=1,
                max_concurrency=1,
                sitemap_mode="skip",
                exclude_paths=["/skip"],
                **options,
            ),
        )
        engine._html_client = httpx.AsyncClient(
            transport=httpx.MockTransport(self.origin), follow_redirects=True
        )
        try:
            return await engine.run(ROOT)
        finally:
            await engine.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fixed", [False, True])
@pytest.mark.parametrize("audit", [False, True])
async def test_migration_baseline(fixed, audit):
    site = Site(fixed=fixed)
    result = await site.run(audit=audit)
    assert site.scrapes == EXPECTED + Counter({"/gone": 0 if fixed else 2})
    assert site.discovery == Counter(
        {"/": 1, "/a": 2, "/b": 1, "/old": 1, "/gone": int(fixed)}
    )
    assert result.completed == 3 + int(fixed)
    assert result.outcome_summary["counts"]["filtered"] == 1
    assert len(result.robots_blocked) == 1
    assert any(e["error_type"] == "duplicate_content" for e in result.errors)
    assert bool(result.audit) == audit
    if audit:
        from agent.crawl_audit import Evidence, analyze

        report = analyze(
            {"id": "fixture", "payload": {"url": ROOT}},
            Evidence.model_validate_json(result.audit),
        )
        for key in ("broken_link", "broken_canonical", "duplicate_title"):
            assert report.summary[key] == int(not fixed)
        assert report.summary["missing_alt"] == report.summary["empty_alt"] == 1
        pages = {page.url: page for page in report.pages}
        assert pages[ROOT].description == "A site"
        assert [h.level for h in pages[ROOT].headings] == [1, 3]
        assert pages[ROOT + "old"].redirects == [ROOT + "a"]
        assert pages[ROOT + "a"].links[0].outcome == "unvisited"
        assert report.summary["links_robots_blocked"] == 1
        assert "BODY_SENTINEL" not in result.audit
