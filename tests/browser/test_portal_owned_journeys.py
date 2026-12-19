"""Browser acceptance for the real portal and delegated owner boundary.

The upstream data is a contract fixture. Native datastore and provider
acceptance is exercised separately by the live-adapter integration lane.
"""

from hashlib import sha256
from urllib.parse import urlsplit

import httpx
import pytest
from agent import auth
from agent.portal_owner import portal_scope, retained_owner_middleware
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
from portal import retained_proxy
from portal.app import app as portal

from common.portal_owner import OWNER_TOKEN_HEADER, PROXY_TOKEN_HEADER, SUBJECT_HEADER

ORIGIN = "http://portal.test"
NATIVE = "/experimental/research/v1"
API = "/research/api"


class BrowserIngress:
    """Use Playwright's network route to reach ASGI without a listening port."""

    def __init__(self, proxy_token):
        self.client = TestClient(portal, base_url=ORIGIN)
        self.proxy_token = proxy_token

    def route(self, subject):
        def respond(route):
            request = route.request
            url = urlsplit(request.url)
            if url.path.endswith("/marked.min.js"):
                route.fulfill(
                    content_type="application/javascript",
                    body="window.marked = {parse: text => '<p>' + text + '</p>'};",
                )
                return
            if f"{url.scheme}://{url.netloc}" != ORIGIN:
                route.abort()
                return
            headers = request.all_headers()
            for header in (OWNER_TOKEN_HEADER, PROXY_TOKEN_HEADER, SUBJECT_HEADER):
                headers.pop(header.lower(), None)
            headers[SUBJECT_HEADER] = subject
            headers[PROXY_TOKEN_HEADER] = self.proxy_token
            response = self.client.request(
                request.method,
                request.url,
                headers=headers,
                content=request.post_data_buffer,
            )
            forwarded = {
                key: response.headers[key]
                for key in ("content-type", "cache-control", "content-disposition")
                if key in response.headers
            }
            route.fulfill(
                status=response.status_code, headers=forwarded, body=response.content
            )

        return respond


def _scope(subject):
    return "portal-owner:v1:" + sha256(subject.encode("ascii")).hexdigest()


@pytest.fixture
def owner_stack(monkeypatch, tmp_path):
    secrets = {
        "PORTAL_RESEARCH_OWNER_TOKEN_FILE": "fixture-private-agent-grant-for-browser-tests",
        "PORTAL_RESEARCH_PROXY_TOKEN_FILE": "fixture-private-ingress-token-for-browser-tests",
        "PORTAL_AGENT_API_KEY_FILE": "fixture-shared-agent-key",
    }
    for variable, value in secrets.items():
        path = tmp_path / variable
        path.write_text(value)
        monkeypatch.setenv(variable, str(path))
    monkeypatch.setenv("PORTAL_PUBLIC_ORIGIN", ORIGIN)
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH", "true")
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_OWNERS", "true")
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "API_KEY", secrets["PORTAL_AGENT_API_KEY_FILE"])
    agent = FastAPI(dependencies=[Depends(auth.verify_api_key)])
    agent.middleware("http")(retained_owner_middleware)
    records = {
        "alice-run": (_scope("alice"), "Alice’s private question"),
        "bob-run": (_scope("bob"), "Bob’s private question"),
    }
    mutations = []

    def visible_record(identity, request):
        record = records.get(identity)
        if not record or record[0] != portal_scope(request):
            raise HTTPException(404, "Unavailable")
        return record[1]

    @agent.get(NATIVE + "/capabilities")
    async def capabilities():
        return {"operations": {}}

    @agent.get(NATIVE + "/workspace")
    async def history(request: Request):
        items = [
            {
                "run_id": identity,
                "research_id": identity,
                "objective": title,
                "profile": "ask",
                "state": "completed",
            }
            for identity, (owner, title) in records.items()
            if owner == portal_scope(request)
        ]
        return {"items": items}

    @agent.get(NATIVE + "/workspace/{identity}")
    async def read(identity: str, request: Request):
        title = visible_record(identity, request)
        return {
            "run_id": identity,
            "research_id": identity,
            "objective": title,
            "state": "completed",
            "presentation": {
                "schema_version": "portal-research-result/1",
                "run_id": identity,
                "research_id": identity,
                "objective": title,
                "profile": "ask",
                "answer_markdown": "A private retained answer for " + title,
                "copy_markdown": "A private retained answer for " + title,
                "citations": [],
                "sources": [],
                "verification": "citation_validated",
            },
        }

    @agent.delete(NATIVE + "/research/{identity}", status_code=202)
    async def delete(identity: str, request: Request):
        visible_record(identity, request)
        mutations.append((portal_scope(request), identity))
        del records[identity]
        return {"deleted": True}

    original = httpx.AsyncClient
    monkeypatch.setattr(
        retained_proxy.httpx,
        "AsyncClient",
        lambda **options: original(transport=httpx.ASGITransport(app=agent), **options),
    )
    return BrowserIngress(secrets["PORTAL_RESEARCH_PROXY_TOKEN_FILE"]), mutations


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
def test_browser_owner_can_reopen_and_delete_only_owned_research(engine, owner_stack):
    ingress, mutations = owner_stack
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        alice = browser.new_page()
        bob = browser.new_page()
        alice.route("**/*", ingress.route("alice"))
        bob.route("**/*", ingress.route("bob"))
        assert ingress.client.get("/").status_code == 403

        alice.goto(ORIGIN)
        bob.goto(ORIGIN)
        alice_row = alice.get_by_role(
            "button", name="Alice’s private question", exact=False
        )
        bob_row = bob.get_by_role("button", name="Bob’s private question", exact=False)
        expect(alice_row).to_be_visible()
        expect(bob_row).to_be_visible()
        assert (
            bob.get_by_role(
                "button", name="Alice’s private question", exact=False
            ).count()
            == 0
        )

        alice_row.click()
        expect(alice.locator("#answer")).to_have_text(
            "A private retained answer for Alice’s private question"
        )
        alice.reload()
        expect(alice.locator("#answer")).to_have_text(
            "A private retained answer for Alice’s private question"
        )

        bob.goto(ORIGIN + "/?run=alice-run")
        expect(bob.get_by_text("This item is unavailable.")).to_be_visible()
        forbidden = bob.evaluate(
            "path => fetch(path, {method: 'DELETE'}).then(response => response.status)",
            API + "/research/alice-run",
        )
        assert forbidden == 404
        assert mutations == []

        alice.get_by_role("button", name="Delete research").click()
        alice.get_by_role("button", name="Delete", exact=True).click()
        expect(alice.get_by_text("Research deleted.", exact=True)).to_be_visible()
        assert mutations == [(_scope("alice"), "alice-run")]
        bob.reload()
        expect(bob_row).to_be_visible()
        browser.close()
