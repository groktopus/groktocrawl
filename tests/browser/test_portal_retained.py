"""Retained portal interactions against intercepted native research contracts."""

import json
from copy import deepcopy
from pathlib import Path
from time import perf_counter
from urllib.parse import parse_qs, urlsplit

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect, sync_playwright

TEMPLATES = Path(__file__).resolve().parents[2] / "portal-svc/portal/templates"
BASE = "http://portal.test"
API = "/research/api/"
QUESTION = "How does the prototype work?"
COPY = "A saved answer [1].\n\n## Sources\n\n[1]: <https://example.org/>"
CAPABILITIES = {
    "operations": {
        "runs": {
            "profiles": {
                "ask": {"available": True, "source_scope_modes": ["open"]},
                "deep": {
                    "available": True,
                    "source_scope_modes": ["open", "allowlist", "seeds_only"],
                },
            }
        },
        "offline_exports": {"available": True, "scopes": ["whole_run"]},
    }
}


class ResearchFixture:
    def __init__(self, page, *, legacy_fallback=False):
        self.page = page
        environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True)
        self.html = environment.get_template("retained_home.html").render(
            legacy_fallback=legacy_fallback
        )
        self.capabilities = deepcopy(CAPABILITIES)
        self.disable_on_admission = None
        self.legacy_submissions = []
        self.requests = []
        self.admissions = []
        self.advanced = []
        self.states = {"saved-1": "completed", "saved-2": "completed"}
        self.archive_status_reads = 0
        self.archived_run = None
        self.fail_next = False
        self.finish_on_events = False
        self.replay_requests = []
        self.answer_markdown = "A saved answer [1]."
        self.verification = "citation_validated"
        page.add_init_script(
            """localStorage.setItem('groktocrawl_recent', JSON.stringify(['Legacy question']));
            Object.defineProperty(navigator, 'clipboard', {
                value: {writeText: async text => {window.copiedMarkdown = text}}
            });
            window.progressTicks = [];
            const fetchRequest = window.fetch;
            window.fetch = (path, options) => {
                if (path.split('?')[0].endsWith('/new-1/events')) window.progressTicks.push(performance.now());
                return fetchRequest(path, options);
            };"""
        )
        page.route("**/*", self.respond)

    def row(self, identity):
        return {
            "run_id": identity,
            "research_id": "root-" + identity,
            "objective": QUESTION,
            "profile": "deep" if identity.startswith("new-") else "ask",
            "state": self.states[identity],
            "actions": {"cancel": {"method": "POST"}},
            "completed_at": {
                "saved-1": "2026-12-18T14:30:00Z",
                "saved-2": "2026-12-18T13:24:00Z",
            }.get(identity),
        }

    def presentation(self, identity):
        row = self.row(identity)
        result = {
            **row,
            "schema_version": "portal-research-result/1",
            "source_scope": None,
            "admitted_at": "2026-12-18T14:28:00Z",
            "expires_at": "2027-01-18T14:30:00Z",
            "verification": self.verification,
            "answer_markdown": self.answer_markdown,
            "copy_markdown": COPY,
            "sources": [
                {
                    "url": "https://example.org/",
                    "title": "Guide <draft>",
                    "snapshot_id": "snap-1",
                    "availability": "retained",
                },
            ],
            "citations": [
                {"index": 1, "url": "https://example.org/", "source_index": 1}
            ],
        }

        if identity == "saved-2":
            result["sources"].append(
                {
                    "url": None,
                    "title": None,
                    "snapshot_id": None,
                    "availability": "unavailable",
                }
            )
        if self.verification == "insufficient_evidence":
            result.update(sources=[], citations=[], copy_markdown=self.answer_markdown)
        return result

    def respond(self, route):
        request = route.request
        url = urlsplit(request.url)
        if request.url.startswith(BASE) and url.path == "/":
            route.fulfill(content_type="text/html", body=self.html)
            return
        if url.path.endswith("/marked.min.js"):
            route.fulfill(
                content_type="application/javascript",
                body="window.marked = {parse: text => '<p>' + text + '</p>'};",
            )
            return
        if url.path in {"/ask", "/ask/deep"}:
            self.legacy_submissions.append(url.path)
            url = "https://example.org/"
            answer = "An unsaved fixture response [1]."
            events = [
                {
                    "type": "sources_pending",
                    "sources": [{"title": "Guide [v2]", "url": url}],
                },
                {
                    "type": "done",
                    "answer": answer,
                    "citations": [{"index": 1, "url": url}],
                }
                if self.legacy_submissions[-1] == "/ask"
                else {"type": "done", "result": answer, "sources": [url]},
            ]
            route.fulfill(
                content_type="text/event-stream",
                body="".join(f"data: {json.dumps(event)}\n\n" for event in events),
            )
            return
        if not url.path.startswith(API):
            route.abort()
            return
        path = url.path.removeprefix(API)
        self.requests.append((request.method, path))
        if path == "capabilities":
            route.fulfill(json=self.capabilities)
        elif path == "workspace":
            route.fulfill(
                json={"items": [self.row(identity) for identity in self.states]}
            )
        elif path.startswith("workspace/"):
            identity = path.split("/")[1]
            row = self.row(identity)
            if row["state"] == "completed":
                row["presentation"] = self.presentation(identity)
            route.fulfill(json=row)
        elif path == "runs" and request.method == "POST":
            self.admissions.append(request.headers.get("idempotency-key"))
            if self.disable_on_admission:
                self.capabilities["operations"]["runs"]["profiles"][
                    self.disable_on_admission
                ]["available"] = False
                route.fulfill(
                    status=503, json={"detail": "Retained research profile unavailable"}
                )
                return
            self.advanced.append(request.post_data_json)
            if self.fail_next:
                self.fail_next = False
                route.fulfill(status=503, json={"detail": "Temporarily unavailable"})
                return
            self.states["new-1"] = "accepted"
            route.fulfill(status=202, json=self.row("new-1"))
        elif path.endswith("/cancel"):
            self.states["new-1"] = "cancelled"
            route.fulfill(status=202, json=self.row("new-1"))
        elif path.endswith("/events"):
            cursor = request.headers.get("last-event-id")
            self.replay_requests.append((parse_qs(url.query).get("wait_ms"), cursor))
            payload = {
                "run_id": "new-1",
                "sequence": 1,
                "event": "progress",
                "stage": "Planning",
            }
            if self.finish_on_events and cursor:
                self.states["new-1"] = "completed"
                payload.update(
                    sequence=2,
                    event="done",
                    state="completed",
                    result={
                        "answer_markdown": "Only the saved presentation is authoritative."
                    },
                )
            route.fulfill(
                content_type="text/event-stream",
                body=f"id: new-1:{payload['sequence']}\nevent: {payload['event']}\ndata: "
                + json.dumps(payload)
                + "\n\n",
            )
        elif path == "runs/new-1":
            route.fulfill(json=self.row("new-1"))
        elif path == "exports" and request.method == "POST":
            assert request.post_data_json["scope"] == "whole_run"
            assert "formats" not in request.post_data_json
            self.archived_run = request.post_data_json["run_id"]
            route.fulfill(status=202, json={"export_id": "export-1"})
        elif path == "exports/export-1":
            self.archive_status_reads += 1
            complete = self.archived_run == "saved-1"
            body = (
                {"delivery": "pending"}
                if self.archive_status_reads == 1
                else {
                    "delivery": "available",
                    "completeness": "complete" if complete else "partial",
                    "omissions": []
                    if complete
                    else [
                        {"source_index": 2, "omissions": ["source body unavailable"]}
                    ],
                }
            )
            route.fulfill(json=body)
        elif path == "exports/export-1/download":
            route.fulfill(content_type="application/zip", body=b"PK fixture")
        elif path.endswith("/evidence/snap-1"):
            route.fulfill(json={"body": "Captured <figure> evidence"})
        elif request.method == "DELETE" and path.startswith("research/root-"):
            self.states.pop(path.removeprefix("research/root-"))
            route.fulfill(status=202, json={"deleted": True})
        else:
            route.fulfill(status=404, json={"detail": "Unavailable"})


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
def test_reopen_copy_download_retry_and_reload(engine):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        page = browser.new_page(
            viewport={"width": 375, "height": 812}, accept_downloads=True
        )
        fixture = ResearchFixture(page)
        page.goto(BASE)
        history = page.locator("#history").get_by_role(
            "button", name=QUESTION, exact=False
        )
        expect(history).to_have_count(2)
        history.nth(1).focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(BASE + "/?run=saved-2")
        expect(history.nth(1)).to_have_attribute("aria-current", "true")
        expect(page.locator("#answer")).to_have_text("A saved answer [1].")
        expect(page.get_by_role("link", name="Guide <draft>")).to_have_count(1)
        expect(page.get_by_text("Evidence unavailable")).to_be_visible()
        page.get_by_text("View captured evidence").click()
        expect(page.get_by_text("Captured <figure> evidence")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") == 375
        assert fixture.admissions == []

        copy = page.get_by_role("button", name="Copy Markdown with sources")
        archive = page.get_by_role("button", name="Download research archive (.zip)")
        again = page.get_by_role("button", name="Run again")
        copy.focus()
        page.keyboard.press("Enter")
        expect(page.get_by_text("Copied Markdown with sources.")).to_be_visible()
        assert page.evaluate("window.copiedMarkdown") == COPY
        page.keyboard.press("Tab")
        expect(archive).to_be_focused()
        with page.expect_download() as download:
            page.keyboard.press("Enter")
        assert download.value.suggested_filename == "research-export-1.zip"
        expect(
            page.get_by_text("Archive downloaded with missing evidence listed inside.")
        ).to_be_visible()
        page.keyboard.press("Tab")
        expect(again).to_be_focused()
        fixture.fail_next = True
        page.keyboard.press("Enter")
        page.get_by_role("button", name="Retry submission").click()
        expect(page).to_have_url(BASE + "/?run=new-1")
        assert len(fixture.admissions) == 2
        assert fixture.admissions[0] == fixture.admissions[1]
        assert fixture.advanced[0] == {"objective": QUESTION, "profile": "ask"}

        page.reload()
        expect(page.locator("#progress")).to_contain_text("Planning")
        assert len(fixture.admissions) == 2
        history.nth(1).click()
        expect(page).to_have_url(BASE + "/?run=saved-2")
        expect(history.nth(1)).to_have_attribute("aria-current", "true")
        expect(page.locator("#answer")).to_have_text("A saved answer [1].")
        assert len(fixture.admissions) == 2
        browser.close()


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
def test_advanced_cancel_and_confirm_delete(engine):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        page = browser.new_page()
        fixture = ResearchFixture(page)
        page.goto(BASE)
        page.get_by_role("button", name="Legacy question").click()
        expect(page.get_by_role("textbox", name="Research question")).to_have_value(
            "Legacy question"
        )
        assert fixture.admissions == []

        page.get_by_text("Advanced", exact=True).click()
        page.get_by_label("Source selection for Deep Research").select_option(
            "seeds_only"
        )
        page.get_by_label("Seed URLs, one per line").fill("https://example.org/article")
        expect(page.locator("#scopeSummary")).to_contain_text(
            "https://example.org/article"
        )
        page.get_by_role("button", name="Ask", exact=True).click()
        expect(
            page.get_by_text("Choose Deep Research or select Open discovery for Ask.")
        ).to_be_visible()
        assert fixture.admissions == []

        page.get_by_role("button", name="Deep Research", exact=True).click()
        expect(page.locator("#progress")).to_contain_text("Planning")
        assert fixture.advanced == [
            {
                "objective": "Legacy question",
                "profile": "deep",
                "source_scope": {
                    "mode": "seeds_only",
                    "seed_urls": ["https://example.org/article"],
                },
            }
        ]
        page.wait_for_function("window.progressTicks.length >= 4", timeout=6000)
        ticks = page.evaluate("window.progressTicks.slice(0, 4)")
        assert ticks[2] - ticks[0] >= 300
        assert ticks[3] - ticks[2] >= 600
        page.locator('[data-run-id="saved-1"]').click()
        expect(page.locator("#answer")).to_have_text("A saved answer [1].")
        assert ("POST", "runs/new-1/cancel") not in fixture.requests
        page.locator('[data-run-id="new-1"]').click()
        page.get_by_role("button", name="Cancel research").click()
        expect(page.get_by_text("Research cancelled.", exact=True)).to_be_visible()
        page.get_by_role("button", name="Delete research").click()
        expect(page.get_by_role("dialog")).to_be_visible()
        page.get_by_role("button", name="Keep research").click()
        assert ("DELETE", "research/root-new-1") not in fixture.requests
        page.get_by_role("button", name="Delete research").click()
        page.get_by_role("button", name="Delete", exact=True).click()
        expect(page.locator("#result")).to_be_hidden()
        assert ("DELETE", "research/root-new-1") in fixture.requests
        assert fixture.states == {"saved-1": "completed", "saved-2": "completed"}

        page.locator("#history").get_by_role(
            "button", name=QUESTION, exact=False
        ).first.click()
        with page.expect_download():
            page.get_by_role("button", name="Download research archive (.zip)").click()
        expect(
            page.get_by_text("Research archive downloaded.", exact=True)
        ).to_be_visible()
        browser.close()


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
@pytest.mark.parametrize("mode", ["Ask", "Deep Research"])
def test_notification_reads_saved_result_immediately_and_safely(engine, mode):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        page = browser.new_page()
        fixture = ResearchFixture(page)
        fixture.finish_on_events = True
        fixture.answer_markdown = (
            'Saved markdown <em>with context</em>. <a href="https://other.example/">1</a> '
            '<code>[1]</code> <a href="mailto:editor@example.org">Contact</a> '
            '<script type="application/json">"inert fixture"</script>'
        )
        page.goto(BASE)
        page.get_by_role("textbox", name="Research question").fill("Quick fixture")
        submit = page.get_by_role("button", name=mode, exact=True)
        expect(submit).to_be_enabled()
        start = perf_counter()
        submit.click()
        expect(page.locator("#answer em")).to_have_text("with context", timeout=1000)
        assert perf_counter() - start < 1.1
        assert ("GET", "runs/new-1") not in fixture.requests
        assert fixture.replay_requests == [(["800"], None), (["800"], "new-1:1")]
        expect(page.locator("#answer a")).to_have_count(1)
        expect(page.locator("#answer a")).to_have_attribute(
            "href", "https://example.org/"
        )
        expect(page.locator("#answer code")).to_have_text("[1]")
        expect(page.locator("#answer")).to_contain_text("Contact")
        assert page.locator("#answer script").count() == 0
        browser.close()


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
@pytest.mark.parametrize(
    ("profile", "label", "path"),
    [("ask", "Ask", "/ask"), ("deep", "Deep Research", "/ask/deep")],
)
def test_operator_can_opt_in_to_per_mode_legacy_fallback(engine, profile, label, path):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        page = browser.new_page()
        fixture = ResearchFixture(page, legacy_fallback=True)
        fixture.capabilities["operations"]["runs"]["profiles"][profile]["available"] = (
            False
        )
        page.goto(BASE + "/?run=saved-1")
        expect(page.locator("#answer")).to_have_text("A saved answer [1].")
        if profile == "ask":
            expect(page.get_by_role("button", name="Run again")).to_be_hidden()
        retained = "Deep Research" if profile == "ask" else "Ask"
        expect(page.get_by_role("button", name=retained, exact=True)).to_be_enabled()
        page.get_by_role("textbox", name="Research question").fill("Open discovery")
        page.get_by_role("button", name=label + " without saving").click()
        expect(page.locator("#answer")).to_have_text("An unsaved fixture response [1].")
        expect(page.locator("#resultMetadata")).to_contain_text("Unsaved answer")
        expect(page.get_by_role("button", name="Run again")).to_be_hidden()
        page.get_by_role("button", name="Copy Markdown with sources").click()
        assert page.evaluate("window.copiedMarkdown") == (
            "An unsaved fixture response [1].\n\n## Sources\n\n"
            r"1. [Guide \[v2\]][1]" + "\n\n[1]: <https://example.org/>"
        )
        expect(
            page.get_by_role("button", name="Download research archive (.zip)")
        ).to_be_hidden()
        assert fixture.legacy_submissions == [path]
        assert fixture.admissions == []
        page.locator("#history").get_by_role(
            "button", name=QUESTION, exact=False
        ).first.click()
        expect(page.locator("#answer")).to_have_text("A saved answer [1].")
        assert fixture.legacy_submissions == [path]
        browser.close()


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
def test_unavailable_retained_admission_does_not_fall_back(engine):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        page = browser.new_page()
        fixture = ResearchFixture(page)
        fixture.disable_on_admission = "ask"
        page.goto(BASE + "/?run=saved-1")
        page.get_by_role("button", name="Run again").click()
        expect(
            page.get_by_text("This retained research mode is unavailable.")
        ).to_be_visible()
        expect(page.get_by_role("button", name="Run again")).to_be_hidden()
        expect(page.get_by_role("button", name="Ask", exact=True)).to_be_disabled()
        expect(
            page.get_by_role("button", name="Deep Research", exact=True)
        ).to_be_enabled()
        expect(page.locator("#answer")).to_have_text("A saved answer [1].")
        assert fixture.legacy_submissions == []
        assert len(fixture.admissions) == 1
        browser.close()


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
def test_completed_ask_can_report_insufficient_evidence(engine):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        page = browser.new_page()
        fixture = ResearchFixture(page)
        fixture.verification = "insufficient_evidence"
        fixture.answer_markdown = "The captured evidence was insufficient."
        page.goto(BASE + "/?run=saved-1")
        expect(page.locator("#resultMetadata")).to_contain_text("Insufficient evidence")
        expect(page.locator("#sourceSection")).to_be_hidden()
        page.get_by_role("button", name="Copy Markdown with sources").click()
        assert page.evaluate("window.copiedMarkdown") == fixture.answer_markdown
        browser.close()


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
@pytest.mark.parametrize("outcome", ["saved", "failed", "disconnect", "unsaved"])
def test_direct_ask_copy_before_publication_and_reconnect(engine, outcome):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        page = browser.new_page()
        fixture = ResearchFixture(page)
        fixture.capabilities["operations"]["runs"]["profiles"]["ask"][
            "direct_stream"
        ] = True
        result = fixture.presentation("saved-1") | {"run_id": "new-1"}
        page.add_init_script(
            """
            const previousFetch = window.fetch;
            window.fetch = (url, options) => {
              if (!url.endsWith('/new-1/ask-stream')) return previousFetch(url, options);
              const body = new ReadableStream({
                start(controller) {
                  window.sendFrame = (kind, data) => {
                    const encoded = new TextEncoder().encode(
                      'event: ' + kind + '\\r\\ndata: ' + JSON.stringify(data) + '\\r\\n\\r\\n'
                    );
                    controller.enqueue(encoded.slice(0, -1));
                    controller.enqueue(encoded.slice(-1));
                  };
                  window.disconnect = () => controller.close();
                }
              });
              return Promise.resolve(new Response(body, {headers: {'Content-Type':'text/event-stream'}}));
            };
            """
        )
        page.goto(BASE)
        page.locator("#question").fill(QUESTION)
        page.locator("#ask").click()
        page.wait_for_function("typeof window.sendFrame === 'function'")
        payload = {
            "run_id": "new-1",
            "research_id": "root-new-1",
            "presentation": result,
        }
        draft = {
            key: value
            for key, value in result.items()
            if key
            not in {
                "schema_version",
                "run_id",
                "research_id",
                "completed_at",
                "expires_at",
            }
        }
        page.evaluate(
            "data => window.sendFrame('answer', data)",
            payload
            | {
                "state": "unsaved" if outcome == "unsaved" else "saving",
                "presentation": draft,
            },
        )
        if outcome == "unsaved":
            expect(page.locator("#progress")).to_contain_text("Answer not saved")
            expect(page.locator("#download")).to_be_hidden()
            page.locator("#copy").click()
            assert page.evaluate("window.copiedMarkdown") == COPY
            browser.close()
            return
        expect(page.locator("#progress")).to_have_text("Saving…")
        expect(page.locator("#download")).to_be_disabled()
        expect(page.locator("#again")).to_be_enabled()
        page.locator("#copy").click()
        assert page.evaluate("window.copiedMarkdown") == COPY
        assert ("GET", "workspace/new-1") not in fixture.requests
        assert not fixture.replay_requests
        assert fixture.requests.count(("GET", "workspace")) == 1
        if outcome == "saved":
            page.evaluate(
                "data => window.sendFrame('saved', data)", payload | {"state": "saved"}
            )
            assert ("GET", "workspace/new-1") not in fixture.requests
        else:
            fixture.states["new-1"] = "failed" if outcome == "failed" else "completed"
            page.evaluate("window.disconnect()")
        if outcome == "failed":
            expect(page.locator("#progress")).to_contain_text("Answer not saved")
            expect(page.locator("#download")).to_be_hidden()
            expect(page.locator("#copy")).to_be_enabled()
        else:
            expect(page.locator("#progress")).to_have_text("Saved")
            expect(page.locator("#download")).to_be_enabled()
        assert len(fixture.admissions) == 1
        assert not fixture.archived_run
        browser.close()
