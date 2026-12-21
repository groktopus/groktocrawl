"""Run explicitly against disposable PostgreSQL and Valkey with loopback twins."""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from zipfile import ZipFile

import pytest
from agent import auth
from agent.experimental.offline_startup import start_offline
from agent.experimental.portal_startup import (
    start_bundled_research,
    start_portal_presentation,
)
from agent.job_execution import JobExecutionCoordinator
from agent.outputs.service import OutputService
from agent.routes import experimental_research, offline_exports
from agent.store import JobStore
from agent.tasks import TaskTracker
from playwright.async_api import async_playwright, expect
from portal import retained_proxy
from portal.app import app as portal

from common.portal_owner import PROXY_TOKEN_HEADER, SUBJECT_HEADER
from tests.integration import test_live_research_http_adapters as live_http

API = "/research/api/"
durable_apps = live_http.durable_apps
provider_twin = live_http.provider_twin
KEY = "fixture-browser-shared-service-key"
PROOF = "fixture-browser-ingress-proof-not-a-deployment-secret"


def configure_sign_in(monkeypatch, tmp_path, redis_url, identity):
    credentials = {
        "PORTAL_RESEARCH_OWNER_TOKEN_FILE": "fixture-browser-agent-proof-not-a-deployment-secret",
    }
    if identity == "proxy":
        credentials.update(
            PORTAL_AGENT_API_KEY_FILE=KEY, PORTAL_RESEARCH_PROXY_TOKEN_FILE=PROOF
        )
    for name, value in credentials.items():
        secret = tmp_path / name
        secret.write_text(value)
        monkeypatch.setenv(name, str(secret))
    monkeypatch.setattr(auth, "API_KEY", KEY if identity == "proxy" else "")
    monkeypatch.setattr(auth, "AUTH_ENABLED", identity == "proxy")
    # The legacy durable_apps fixture enables its old activation chain.
    # Exercise the bundled agent and portal settings without rollout overrides.
    for name in os.environ.copy():
        if name.startswith(("FEATURE_EXPERIMENTAL_RESEARCH", "FEATURE_PORTAL_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GROKTOCRAWL_BUNDLED_RESEARCH", "1")
    monkeypatch.setenv("PORTAL_RESEARCH_SESSION_VALKEY_URL", redis_url)
    monkeypatch.setenv("GROKTOCRAWL_MIGRATIONS", "auto")


@asynccontextmanager
async def configured_agent(app, archive_dir):
    app.include_router(offline_exports.router)
    state = app.state
    state.output_service = OutputService(
        state.valkey_url,
        json.dumps(
            {
                "artifact_destination": {
                    "type": "private_download",
                    "name": "portal-journey",
                    "directory": str(archive_dir),
                }
            }
        ),
    )
    state.job_store = JobStore(state.valkey_url)
    state.task_tracker = tracker = TaskTracker()
    state.job_executor = JobExecutionCoordinator(state.job_store, tracker, app)
    try:
        await start_bundled_research(app)
        await start_portal_presentation(app)
        await start_offline(app, state.output_service.artifact_destination)
        assert state.portal_presentation_ready
        assert state.offline_ready
        yield
    finally:
        await experimental_research.stop_research_runs(app)
        await tracker.shutdown()


async def open_browser_owner(browser, origin, subject=None):
    context = await browser.new_context(
        accept_downloads=True,
        extra_http_headers={SUBJECT_HEADER: subject, PROXY_TOKEN_HEADER: PROOF}
        if subject
        else None,
    )
    await context.add_init_script(
        """Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async text => {window.copiedMarkdown = text}}
        });"""
    )
    page = await context.new_page()

    async def local_only(route):
        if route.request.url.startswith(origin + "/"):
            await route.continue_()
        elif route.request.url.endswith("/marked.min.js"):
            await route.fulfill(
                content_type="application/javascript",
                body="window.marked = {parse: text => '<p>' + text + '</p>'};",
            )
        else:
            await route.abort()

    await page.route("**/*", local_only)
    return context, page


async def copy_result(page):
    await page.get_by_role("button", name="Copy Markdown with sources").click()
    await expect(page.get_by_text("Copied Markdown with sources.")).to_be_visible()
    return await page.evaluate("window.copiedMarkdown")


async def download_result(page):
    async with (
        page.expect_response(
            lambda response: (
                response.url.endswith(API + "exports")
                and response.request.method == "POST"
            )
        ) as accepted,
        page.expect_download(timeout=30_000) as ready,
    ):
        await page.get_by_role(
            "button", name="Download research archive (.zip)"
        ).click()
    response = await accepted.value
    assert response.status == 202
    archive_id = (await response.json())["export_id"]
    archive = await ready.value
    return archive_id, Path(await archive.path()).read_bytes()


def assert_archive(archive, copied_markdown, run_id):
    with ZipFile(BytesIO(archive)) as bundle:
        assert bundle.read("research.md") == copied_markdown.encode("utf-8")
        manifest = json.loads(bundle.read("manifest.json"))
        assert manifest["scope"] == "whole_run"
        assert manifest["completeness"] == "complete"
        assert manifest["research"]["run_id"] == run_id
        cited = {
            citation["snapshot_id"]
            for citation in manifest["research"]["citations"]
            if citation["snapshot_id"] is not None
        }
        assert cited and cited <= manifest["snapshot_paths"].keys()
        assert all(
            manifest["snapshot_paths"][snapshot] in bundle.namelist()
            for snapshot in cited
        )
        checksums = {
            member: digest
            for digest, member in (
                line.split(maxsplit=1)
                for line in bundle.read("checksums.sha256").decode().splitlines()
            )
        }
        assert checksums.keys() == set(bundle.namelist()) - {"checksums.sha256"}
        assert all(
            sha256(bundle.read(member)).hexdigest() == digest
            for member, digest in checksums.items()
        )


def provider_counts(twin):
    return tuple(
        len(entries)
        for entries in (
            twin.search_requests,
            twin.capture_requests,
            twin.model_requests,
        )
    )


@pytest.mark.parametrize("engine", ["firefox", "chromium"])
@pytest.mark.parametrize("profile", ["ask", "deep"])
@pytest.mark.parametrize("identity", ["browser", "proxy"])
@pytest.mark.asyncio
async def test_native_portal_reopen_export_repeat_and_delete(
    engine, profile, identity, durable_apps, provider_twin, monkeypatch, tmp_path
):
    apps, _, redis, ledgers, make_app, _, _ = durable_apps
    native = apps[0]
    configure_sign_in(monkeypatch, tmp_path, native.state.valkey_url, identity)
    provider_twin.portal_ask = profile == "ask"
    release = asyncio.Event()
    if profile == "ask":
        publish = experimental_research._publish_run

        async def delayed_publish(*args, **kwargs):
            # No committed presentation can exist until the browser has copied it.
            await asyncio.wait_for(release.wait(), timeout=45)
            await publish(*args, **kwargs)

        monkeypatch.setattr(experimental_research, "_publish_run", delayed_publish)
    destination = ""
    original_forward = retained_proxy._forward

    async def forward_to_twin(method, url, *args):
        return await original_forward(method, destination + urlsplit(url).path, *args)

    monkeypatch.setattr(retained_proxy, "_forward", forward_to_twin)
    objective = next(iter(live_http.OBJECTIVES))
    actor = uuid4().hex
    label = "Ask" if profile == "ask" else "Deep Research"

    async with (
        live_http.local_http_api(portal) as origin,
        async_playwright() as playwright,
    ):
        monkeypatch.setenv("PORTAL_PUBLIC_ORIGIN", origin)
        browser = await getattr(playwright, engine).launch()
        alice_subject = "alice-" + actor if identity == "proxy" else None
        bob_subject = "bob-" + actor if identity == "proxy" else None
        owner, page = await open_browser_owner(browser, origin, alice_subject)
        foreign, bob = await open_browser_owner(browser, origin, bob_subject)
        async with (
            configured_agent(native, tmp_path / "private"),
            live_http.local_http_api(native) as destination,
        ):
            await page.goto(origin)
            await page.get_by_role("textbox", name="Research question").fill(objective)
            submit = page.get_by_role("button", name=label, exact=True)
            await expect(submit).to_be_enabled()
            before_first = provider_counts(provider_twin)
            await submit.click()
            await expect(page.locator("#answer")).not_to_be_empty(timeout=30_000)
            first_id = parse_qs(urlsplit(page.url).query)["run"][0]
            before_reads = provider_counts(provider_twin)
            if profile == "ask":
                assert before_reads[2] - before_first[2] == 1
            saved_markdown = await copy_result(page)
            if profile == "ask":
                await expect(page.locator("#progress")).to_have_text("Saving…")
                await expect(page.locator("#download")).to_be_disabled()
                release.set()
                await expect(page.locator("#progress")).to_have_text("Saved")
                await expect(page.locator("#download")).to_be_enabled()
                assert await copy_result(page) == saved_markdown
            archive_id, archive = await download_result(page)
            assert_archive(archive, saved_markdown, first_id)
            assert provider_counts(provider_twin) == before_reads

        ledger = next(store for store in ledgers if store.get(first_id) is not None)
        assert redis.delete(ledger._run_key(first_id)) == 1
        experimental_research._RUNS.clear()
        experimental_research._IDEMPOTENCY.clear()
        experimental_research._DURABLE_LEDGERS.clear()
        experimental_research._ARTIFACT_AUTHORITIES.clear()

        restarted = make_app()
        apps.append(restarted)
        try:
            async with (
                configured_agent(restarted, tmp_path / "private"),
                live_http.local_http_api(restarted) as destination,
            ):
                await page.reload()
                await expect(page.locator("#answer")).not_to_be_empty(timeout=30_000)
                assert await copy_result(page) == saved_markdown
                assert provider_counts(provider_twin) == before_reads
                await bob.goto(origin + "/?run=" + first_id)
                await expect(
                    bob.get_by_text("This item is unavailable.")
                ).to_be_visible()
                assert (
                    await foreign.request.get(
                        origin + API + f"exports/{archive_id}/download"
                    )
                ).status == 404
                saved_root = await owner.request.get(
                    origin + API + f"workspace/{first_id}"
                )
                root = (await saved_root.json())["research_id"]
                denied = await bob.evaluate(
                    "path => fetch(path, {method: 'DELETE'}).then(response => response.status)",
                    API + "research/" + root,
                )
                assert denied == 404

                retries = []
                repeated_ids = []

                async def lose_first_reply(route):
                    response = await route.fetch()
                    assert response.status == 202
                    retries.append(route.request.headers["idempotency-key"])
                    repeated_ids.append((await response.json())["run_id"])
                    if len(retries) == 1:
                        await route.abort()
                    else:
                        await route.fulfill(response=response)

                await page.route("**/research/api/runs", lose_first_reply)
                await page.get_by_role("button", name="Run again").click()
                await page.get_by_role("button", name="Retry submission").click()
                await expect(page).to_have_url(origin + "/?run=" + repeated_ids[0])
                await expect(page.locator("#answer")).not_to_be_empty(timeout=30_000)
                assert len(retries) == 2 and retries[0] == retries[1]
                assert len(set(repeated_ids)) == 1 and repeated_ids[0] != first_id
                fresh_calls = provider_counts(provider_twin)
                assert tuple(
                    after - prior
                    for after, prior in zip(fresh_calls, before_reads, strict=True)
                ) == tuple(
                    after - prior
                    for after, prior in zip(before_reads, before_first, strict=True)
                )

                prior_zip = await owner.request.get(
                    origin + API + f"exports/{archive_id}/download"
                )
                assert await prior_zip.body() == archive
                await page.goto(origin + "/?run=" + first_id)
                await expect(page.locator("#answer")).not_to_be_empty()
                await page.get_by_role("button", name="Delete research").click()
                await page.get_by_role("button", name="Delete", exact=True).click()
                await expect(
                    page.get_by_text("Research deleted.", exact=True)
                ).to_be_visible()
                assert (
                    await owner.request.get(
                        origin + API + f"exports/{archive_id}/download"
                    )
                ).status == 404
                assert provider_counts(provider_twin) == fresh_calls
                if identity == "browser":
                    page.once("dialog", lambda dialog: dialog.accept())
                    await page.get_by_text("Private research and retention").click()
                    await page.get_by_role("button", name="End browser session").click()
                    await expect(page.locator("#sessionStatus")).to_contain_text(
                        "Browser session ended"
                    )
                    assert (
                        await owner.request.get(origin + API + "workspace")
                    ).status == 401
        finally:
            await browser.close()
