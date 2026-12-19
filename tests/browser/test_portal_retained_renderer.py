"""Rendering regressions for saved citation links."""

import pytest
from playwright.sync_api import expect, sync_playwright

from tests.browser.test_portal_retained import BASE, ResearchFixture


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
def test_only_bracketed_numbers_become_citation_links(engine):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        page = browser.new_page()
        fixture = ResearchFixture(page)
        fixture.answer_markdown = "a1b[1] 1 "
        page.goto(BASE + "/?run=saved-1")
        expect(page.locator("#answer")).to_have_text("a1b[1] 1")
        links = page.locator("#answer a")
        expect(links).to_have_count(1)
        expect(links).to_have_text("[1]")
        expect(links).to_have_attribute("href", "https://example.org/")
        browser.close()
