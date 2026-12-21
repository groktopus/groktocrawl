"""Exercise the deployed portal through real browser controls and private sessions."""

import hashlib
import json
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from playwright.sync_api import BrowserContext, Page, expect

API = "/research/api"
ENGINES = ("chromium", "firefox")
_DEADLINE_MS = 120_000


@dataclass(frozen=True)
class SavedRun:
    identity: str
    research: str
    profile: str
    copy: bytes
    export: str
    archive: bytes

    def evidence(self) -> dict[str, str]:
        return {
            "profile": self.profile,
            "copy_sha256": hashlib.sha256(self.copy).hexdigest(),
            "zip_sha256": hashlib.sha256(self.archive).hexdigest(),
        }


def open_portal(context: BrowserContext) -> Page:
    context.add_init_script(
        """Object.defineProperty(navigator, 'clipboard', {
          value: {writeText: async text => {window.rehearsalCopy = text}}
        });"""
    )

    def local_only(route):
        url = urlsplit(route.request.url)
        if url.scheme == "http" and url.hostname == "127.0.0.1":
            route.continue_()
        else:
            route.abort()

    context.route("**/*", local_only)
    return context.new_page()


def copy_markdown(page: Page) -> bytes:
    page.evaluate("window.rehearsalCopy = undefined")
    page.get_by_role("button", name="Copy Markdown with sources").click()
    page.wait_for_function("typeof window.rehearsalCopy === 'string'")
    return page.evaluate("window.rehearsalCopy").encode()


def assert_archive(archive: bytes, copy: bytes, identity: str) -> None:
    with ZipFile(BytesIO(archive)) as bundle:
        assert bundle.read("research.md") == copy
        assert "index.html" in bundle.namelist()
        manifest = json.loads(bundle.read("manifest.json"))
        assert manifest["scope"] == "whole_run"
        assert manifest["completeness"] == "complete"
        assert manifest["research"]["run_id"] == identity
        snapshots = {
            citation["snapshot_id"] for citation in manifest["research"]["citations"]
        }
        assert snapshots and snapshots <= manifest["snapshot_paths"].keys()
        assert all(
            manifest["snapshot_paths"][snapshot] in bundle.namelist()
            for snapshot in snapshots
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
            hashlib.sha256(bundle.read(member)).hexdigest() == digest
            for member, digest in checksums.items()
        )


def _saved(page: Page, identity: str, verification: str) -> bytes:
    expect(page).to_have_url(re.compile(r"[?&]run=" + re.escape(identity) + r"(?:&|$)"))
    expect(page.locator("#progress")).to_have_text("Saved", timeout=_DEADLINE_MS)
    expect(page.locator("#resultMetadata")).to_contain_text(verification)
    expect(page.locator("#answer")).to_contain_text("nine")
    return copy_markdown(page)


def _admit(page: Page, control):
    with page.expect_response(
        lambda response: (
            response.url.endswith(API + "/runs") and response.request.method == "POST"
        ),
        timeout=_DEADLINE_MS,
    ) as admission:
        control.click()
    response = admission.value
    assert response.status == 202, f"Research admission returned HTTP {response.status}"
    return (
        response.json(),
        response.request.post_data_json,
        response.request.headers["idempotency-key"],
    )


def _download(page: Page, run, profile: str, copy: bytes) -> SavedRun:
    with page.expect_download(timeout=_DEADLINE_MS) as ready:
        with page.expect_response(
            lambda response: (
                response.url.endswith(API + "/exports")
                and response.request.method == "POST"
            )
        ) as accepted:
            page.get_by_role("button", name="Download research archive (.zip)").click()
        response = accepted.value
        assert response.status == 202, (
            f"Archive admission returned HTTP {response.status}"
        )
    export = response.json()["export_id"]
    download = ready.value
    assert download.suggested_filename == f"research-{export}.zip"
    archive = Path(download.path()).read_bytes()
    identity = run["run_id"]
    assert_archive(archive, copy, identity)
    return SavedRun(identity, run["research_id"], profile, copy, export, archive)


def _archive_path(run: SavedRun) -> str:
    return f"{API}/exports/{run.export}/download"


def _check_saved_archive(page: Page, origin: str, run: SavedRun) -> None:
    response = page.context.request.get(
        origin + _archive_path(run), max_redirects=0, timeout=_DEADLINE_MS
    )
    assert response.status == 200
    assert response.body() == run.archive


def exercise_portal(
    page: Page, origin: str, question: str, source_host: str, evidence: dict
) -> tuple[SavedRun, SavedRun]:
    page.goto(origin)
    question_field = page.get_by_role("textbox", name="Research question")
    question_field.fill(question)
    ask = page.get_by_role("button", name="Ask", exact=True)
    expect(ask).to_be_enabled(timeout=_DEADLINE_MS)
    evidence["phase"] = "ask"
    admitted, body, ask_key = _admit(page, ask)
    assert body == {"objective": question, "profile": "ask"}
    first = _download(
        page, admitted, "ask", _saved(page, admitted["run_id"], "Citations validated")
    )
    evidence["ask"] = first.evidence()

    evidence["phase"] = "deep"
    page.get_by_text("Advanced", exact=True).click()
    page.get_by_label("Source selection for Deep Research").select_option("allowlist")
    page.get_by_label("Allowed hosts, one per line").fill(source_host)
    deep = page.get_by_role("button", name="Deep Research", exact=True)
    admitted, body, deep_key = _admit(page, deep)
    assert body == {
        "objective": question,
        "profile": "deep",
        "source_scope": {"mode": "allowlist", "allowed_hosts": [source_host]},
    }
    second = _download(
        page, admitted, "deep", _saved(page, admitted["run_id"], "Sources reviewed")
    )
    evidence["deep"] = second.evidence()

    evidence["phase"] = "run_again"
    repeated, repeated_body, repeated_key = _admit(
        page, page.get_by_role("button", name="Run again")
    )
    repeated_scope = repeated_body["source_scope"]
    assert repeated_scope.pop("seed_urls", []) == []
    assert repeated_body == body
    assert len({ask_key, deep_key, repeated_key}) == 3
    assert len({first.identity, second.identity, repeated["run_id"]}) == 3
    _saved(page, repeated["run_id"], "Sources reviewed")
    evidence["run_again_preserved_source_scope"] = True
    _check_saved_archive(page, origin, second)
    return first, second


def verify_reopened(page: Page, origin: str, runs: tuple[SavedRun, SavedRun]) -> None:
    for run in runs:
        page.goto(f"{origin}/?run={run.identity}")
        verification = (
            "Citations validated" if run.profile == "ask" else "Sources reviewed"
        )
        assert _saved(page, run.identity, verification) == run.copy
        _check_saved_archive(page, origin, run)
