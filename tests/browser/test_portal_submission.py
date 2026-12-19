"""Browser regression for #653; requires Playwright Firefox and Chromium.

Run: python -m playwright install --with-deps firefox chromium
     pytest tests/browser/test_portal_submission.py --no-cov
The real portal HTML runs with intercepted HTTP responses; no live agent or CDN.
"""

import json
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader
from markdown_it import MarkdownIt
from playwright.sync_api import expect, sync_playwright


def render_legacy_template():
    path = Path(__file__).resolve().parents[2] / "portal-svc/portal/templates"
    environment = Environment(loader=FileSystemLoader(path), autoescape=True)
    return environment.get_template("index.html").render()


@pytest.mark.parametrize("browser_name", ["firefox", "chromium"])
@pytest.mark.parametrize("entry", ["deep", "ask", "enter", "recent"])
def test_query_submission_without_navigation(browser_name, entry):
    html = render_legacy_template()
    requests = []
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def respond(route):
            request = route.request
            if request.url == "http://portal.test/":
                route.fulfill(content_type="text/html", body=html)
            elif request.url.startswith("http://portal.test/ask"):
                requests.append(request)
                events = [
                    {"type": "token", "content": "Research result"},
                    {"type": "done", "result": "Research result", "sources": []},
                ]
                if entry == "ask":
                    events[1] = {
                        "type": "done",
                        "answer": "**Answer** [3]",
                        "citations": [{"index": 3, "url": "https://example.org/"}],
                    }
                elif entry == "deep":
                    events[1].update(
                        result="**Answer** [1]", sources=["https://example.org/"]
                    )
                    events.insert(
                        0,
                        {
                            "type": "sources_pending",
                            "sources": [
                                {"title": "Guide [v2]", "url": "https://example.org/"}
                            ],
                        },
                    )
                # A token-only stream followed by the protocol sentinel is also terminal.
                stream = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
                if entry == "recent":
                    stream = f"data: {json.dumps(events[0])}\n\ndata: [DONE]\n\n"
                route.fulfill(content_type="text/event-stream", body=stream)
            elif "marked" in request.url:
                route.fulfill(
                    content_type="application/javascript",
                    body="window.marked = {parse: text => text, lexer: () => ({links: {}})};",
                )
            else:
                route.abort()

        page.route("**/*", respond)
        page.add_init_script(
            "localStorage.setItem('groktocrawl_recent', JSON.stringify(['test query']));"
        )
        page.goto("http://portal.test/")
        copy = page.get_by_role("button", name="Copy Markdown with sources")
        expect(copy).to_be_hidden()
        page.evaluate("""Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async text => {window.copied = text}}
        })""")
        navigations = []
        page.on("framenavigated", lambda frame: navigations.append(frame.url))
        page.locator("#queryInput").fill("test query")
        if entry == "enter":
            page.locator("#queryInput").press("Enter")
        elif entry == "recent":
            page.locator(".recent-item").click()
        else:
            page.locator("#deepBtn" if entry == "deep" else "#askBtn").click()

        expected = "Research result"
        if entry in ("ask", "deep"):
            index = 3 if entry == "ask" else 1
            expected = f"**Answer** [{index}]"
        expect(page.locator("#answerArea")).to_have_text(expected)
        if entry in ("ask", "deep"):
            source = (
                r"- 3\. [example.org][3]" if entry == "ask" else r"1. [Guide \[v2\]][1]"
            )
            expected += (
                f"\n\n## Sources\n\n{source}\n\n[{index}]: <https://example.org/>"
            )
        copy.click()
        expect(page.locator("#copyStatus")).to_have_text("Copied")
        assert page.evaluate("window.copied") == expected
        page.evaluate(
            "() => { navigator.clipboard.writeText = async () => {throw Error()} }"
        )
        copy.click()
        expect(page.locator("#manualCopy")).to_have_value(expected)
        expect(page.locator("#deepBtn")).to_be_enabled()
        expect(page.locator("#askBtn")).to_be_enabled()
        assert len(requests) == 1
        assert requests[0].method == "POST"
        assert requests[0].url == (
            "http://portal.test/ask/deep"
            if entry == "deep"
            else "http://portal.test/ask"
        )
        assert "test query" in requests[0].post_data
        assert ("num_sources" in requests[0].post_data) == (entry != "deep")
        assert navigations == []
        assert errors == []
        browser.close()


@pytest.mark.parametrize("browser_name", ["firefox", "chromium"])
@pytest.mark.parametrize(
    ("entry", "stream", "message"),
    [
        (
            "ask",
            'event: error\r\ndata: {"error":"Invalid or missing API key."}\r\n\r\n',
            "Invalid or missing API key.",
        ),
        (
            "deep",
            'event: error\ndata: {"type":"error","content":"<b>Backend rejected it</b>"}\n\n',
            "<b>Backend rejected it</b>",
        ),
        (
            "deep",
            'data: {"type":"status","state":"searching"}\n\n',
            "The research stream ended before a result arrived.",
        ),
    ],
)
def test_research_failure_is_visible_and_clears_loading(
    browser_name, entry, stream, message
):
    html = render_legacy_template()
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        page = browser.new_page()

        def respond(route):
            if route.request.url == "http://portal.test/":
                route.fulfill(content_type="text/html", body=html)
            elif route.request.url.startswith("http://portal.test/ask"):
                route.fulfill(content_type="text/event-stream", body=stream)
            else:
                route.abort()

        page.route("**/*", respond)
        page.goto("http://portal.test/")
        page.locator("#queryInput").fill("test query")
        page.locator("#deepBtn" if entry == "deep" else "#askBtn").click()
        expect(page.locator("#answerArea")).to_have_text(
            f"Error: {message}", timeout=1500
        )
        expect(page.locator("#askBtn")).to_be_enabled()
        expect(page.locator("#deepBtn")).to_be_enabled()
        expect(page.locator("#spinner")).not_to_be_visible()
        expect(page.locator("#copyAnswer")).to_be_hidden()
        assert page.locator("#answerArea b").count() == 0
        browser.close()


@pytest.mark.parametrize("browser_name", ["firefox", "chromium"])
def test_copied_markdown_references(browser_name):
    html = render_legacy_template()
    urls = [
        "https://example.org/a(b)?x=1&y=2#part",
        "https://example.org/b",
        "https://example.org/c",
        "https://example.org/d",
        "https://example.org/e",
    ]
    titles = ["Guide [v2]", "Notes", "Report", "Summary | Daily", "Appendix <draft>"]
    sources = [
        {"url": url, "title": title} for url, title in zip(urls, titles, strict=True)
    ]
    final_sources = [{"url": urls[1], "title": "Final notes"}]
    answer = (
        "Findings [1][2] [4]. Details [2] [3] [5].\n\n"
        "`a[1][2]` and ``a`[1][2]`` and `a\n[1][2]`.\n\n"
        "- ```\n  before\n\n  [1][2]\n  ```\n\n"
        "> ~~~\n> [1][2]\n> ~~~\n\n"
        "```js\na[1][2]\n"
    )
    expected = r"""Findings [1] [2] [4]. Details [2] [3] [5].

`a[1][2]` and ``a`[1][2]`` and `a
[1][2]`.

- ```
  before

  [1][2]
  ```

> ~~~
> [1][2]
> ~~~

```js
a[1][2]
```

## Sources

1. [Guide \[v2\]][1]
2. [Final notes][2]
3. [Report][3]
4. [Summary \| Daily][4]
5. [Appendix \<draft\>][5]

[1]: <https://example.org/a(b)?x=1&y=2#part>
[2]: <https://example.org/b>
[3]: <https://example.org/c>
[4]: <https://example.org/d>
[5]: <https://example.org/e>"""

    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        page = browser.new_page()
        page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async text => {window.copied = text}}
        })""")
        page.route(
            "http://portal.test/",
            lambda route: route.fulfill(content_type="text/html", body=html),
        )
        page.route(
            "**/marked.min.js",
            lambda route: route.fulfill(
                content_type="application/javascript",
                body="window.marked = {parse: text => text, lexer: () => ({links: {}})};",
            ),
        )
        page.goto("http://portal.test/")
        copy = page.locator("#copyAnswer")
        requests = []

        def respond(route):
            requests.append(route.request.url)
            expect(copy).to_be_hidden()
            if len(requests) == 1:
                page.locator(".recent-item").first.dispatch_event("click")
            events = [
                {"type": "sources_pending", "sources": sources},
                {"type": "sources_pending", "sources": sources[-1:]},
                {
                    "type": "done",
                    "result": answer,
                    "sources": urls,
                    "source_details": final_sources,
                },
            ]
            route.fulfill(
                content_type="text/event-stream",
                body="".join(f"data: {json.dumps(event)}\n\n" for event in events),
            )

        page.route("http://portal.test/ask", respond)
        page.route("http://portal.test/ask/deep", respond)
        page.locator("#queryInput").fill("first query")
        page.locator("#deepBtn").click()
        copy.click()
        expect(page.get_by_role("link", name=titles[-1])).to_be_visible()
        copied = page.evaluate("window.copied")
        assert copied == expected
        links = [
            child.attrGet("href")
            for token in MarkdownIt("commonmark").parse(copied)
            for child in token.children or []
            if child.type == "link_open"
        ]
        assert links == [urls[i - 1] for i in (1, 2, 4, 2, 3, 5)] + urls

        answer = "[1]: <https://example.org/old>\n\nUpdated finding [1]."
        urls = ["https://example.org/new"]
        final_sources = [{"url": urls[0], "title": "New source"}]
        sources = []
        parsed = {}
        MarkdownIt("commonmark").parse(answer, parsed)
        page.evaluate(
            "links => { window.marked.lexer = () => ({links}); }", parsed["references"]
        )
        page.locator("#queryInput").fill("second query")
        page.locator("#deepBtn").click()
        copy.click()
        copied = page.evaluate("window.copied")
        assert copied.startswith(f"[1]: <{urls[0]}>\n\n{answer}")
        assert "1. [New source][1]" in copied
        parsed = {}
        MarkdownIt("commonmark").parse(copied, parsed)
        assert parsed["references"]["1"]["href"] == urls[0]

        answer = "No references"
        urls = []
        final_sources = []
        page.locator("#queryInput").fill("third query")
        page.locator("#deepBtn").click()
        expect(page.locator("#answerArea")).to_have_text(answer)
        copy.click()
        assert page.evaluate("window.copied") == answer
        assert requests == ["http://portal.test/ask/deep"] * 3
        browser.close()
