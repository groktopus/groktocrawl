"""Legitimate pages must not be refused as block pages (#950).

Sanitized fixtures: long articles that use block-page vocabulary or carry
CAPTCHA page furniture, next to the genuine interstitials that must still fail.
"""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

SCRAPER_SVC = Path(__file__).resolve().parents[2] / "scraper-svc"
if str(SCRAPER_SVC) not in sys.path:
    sys.path.insert(0, str(SCRAPER_SVC))

from scraper.extract import _check_block_page
from scraper.fetch_quality import _add_quality, _is_substack_redirect

URL = "https://example.test/article"

PARAGRAPHS = [
    f"Section {i}: the committee reviewed how the service behaves under load "
    "and recorded its observations for later comparison."
    for i in range(200)
]
ARTICLE = "\n\n".join(PARAGRAPHS)
ARTICLE_BODY = "".join(f"<p>{paragraph}</p>" for paragraph in PARAGRAPHS)


def _page(extra: str = "", *, title: str = "Field notes", head: str = "") -> str:
    return (
        f"<html><head><title>{title}</title>{head}</head><body>"
        f"<article><h1>Field notes</h1>{ARTICLE_BODY}</article>{extra}</body></html>"
    )


# reCAPTCHA v3 as the browser sees it after the script has run: no checkbox or
# challenge, only the loader, the floating badge and its hidden response field.
RECAPTCHA_V3_HEAD = (
    '<script src="https://www.google.com/recaptcha/api.js?render=site-key"></script>'
)
RECAPTCHA_V3_BADGE = (
    '<div><div class="grecaptcha-badge"><div class="grecaptcha-logo">'
    '<iframe title="reCAPTCHA" '
    'src="https://www.google.com/recaptcha/api2/anchor?size=invisible"></iframe>'
    '</div><textarea id="g-recaptcha-response-100000" '
    'name="g-recaptcha-response"></textarea></div></div>'
)
TURNSTILE_HEAD = (
    '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>'
)
TURNSTILE_FORM = (
    '<form action="/subscribe"><input type="email" name="email">'
    '<div class="cf-turnstile" data-sitekey="site-key"></div>'
    '<input type="hidden" name="cf-turnstile-response">'
    "<button>Subscribe</button></form>"
)
GTM_NOSCRIPT = (
    "<noscript><iframe "
    'src="https://www.googletagmanager.com/ns.html?id=GTM-EXAMPLE"></iframe>'
    "</noscript>"
)
INCIDENTAL_PAGES = {
    "recaptcha-v3-script": _page(head=RECAPTCHA_V3_HEAD),
    "recaptcha-v3-badge": _page(RECAPTCHA_V3_BADGE, head=RECAPTCHA_V3_HEAD),
    "turnstile-form-widget": _page(TURNSTILE_FORM, head=TURNSTILE_HEAD),
    "tag-manager-noscript": _page(GTM_NOSCRIPT),
}


# ── Post-extraction text gate ───────────────────────────────────


@pytest.mark.parametrize(
    "mention",
    [
        "Many sites sit behind Cloudflare.",
        "The form is protected by reCAPTCHA.",
        "A CAPTCHA tries to tell people and programs apart.",
        "The API documents a rate limit for every key.",
        "Rejected callers see an access denied message.",
        "The banner asks for cookie consent.",
        "Users complained that something went wrong.",
        "The mirror was temporarily unavailable last spring.",
        "The venue was closed to everyone except members only.",
    ],
)
def test_long_article_using_block_vocabulary_is_accepted(mention):
    result = _add_quality(
        {"markdown": f"# Field notes\n\n{ARTICLE}\n\n{mention}", "url": URL}
    )

    assert result["quality"]["checks"]["block_detected"] == "pass"
    assert "warning" not in result


@pytest.mark.parametrize("topic", ["Cloudflare", "CAPTCHA", "reCAPTCHA"])
def test_long_article_headed_by_its_technology_subject_is_accepted(topic):
    article = f"# {topic}\n\n{ARTICLE}\n\nMore about {topic}."

    assert _check_block_page(article, title=topic) == (1.0, "pass")


# ── Genuine interstitials stay refused ──────────────────────────


@pytest.mark.parametrize(
    "headline",
    [
        "Just a moment...",
        "Attention Required! | Cloudflare",
        "Access denied",
        "429 Too Many Requests",
        "Rate limit exceeded",
        "Sorry, something went wrong",
        "Site temporarily unavailable",
    ],
)
@pytest.mark.parametrize("position", ["lead", "title"])
def test_challenge_headline_on_long_boilerplate_is_refused(headline, position):
    if position == "lead":
        status = _check_block_page(f"# {headline}\n\n{ARTICLE}")[1]
    else:
        status = _check_block_page(ARTICLE, title=headline)[1]

    assert status != "pass"


@pytest.mark.parametrize(
    "markdown",
    [
        "# Access Denied\n\nYou don't have permission to access "
        '"http://www.example.test/products/widgets?" on this server.\n\n'
        "Reference #18.2f3b1002.1700000000.1a2b3c4d\n\n"
        "https://errors.example.test/18.2f3b1002.1700000000.1a2b3c4d",
        "# example.test\n\nChecking your browser before accessing example.test. "
        "This process is automatic. Your browser will redirect to your requested "
        "content shortly. Please allow up to 5 seconds.",
        # Explanatory interstitial: longer than a bare error, and the only
        # marker is ordinary vocabulary in the body.
        "# Hold on\n\n"
        + "We could not complete your request from this network. " * 12
        + "Access denied.",
    ],
)
def test_short_interstitial_is_refused(markdown):
    assert _check_block_page(markdown)[1] != "pass"


PREVIEW = "# Field notes\n\n" + "\n\n".join(PARAGRAPHS[:35])


@pytest.mark.parametrize(
    "notice",
    ["Members only", "**Members only**", "🔒 Members only.", "## Members-only"],
)
def test_standalone_access_notice_after_long_preview_is_refused(notice):
    assert len(PREVIEW) > 3600
    result = _add_quality({"markdown": f"{PREVIEW}\n\n{notice}", "url": URL})

    assert result["quality"]["checks"]["block_detected"] != "pass"


def test_access_notice_wording_inside_a_sentence_after_long_preview_is_accepted():
    sentence = "The lounge on the second floor is members only during events."
    result = _add_quality({"markdown": f"{PREVIEW}\n\n{sentence}", "url": URL})

    assert result["quality"]["checks"]["block_detected"] == "pass"


# ── Browser tier ────────────────────────────────────────────────


async def _browser_fetch(
    monkeypatch, html: str, *, title: str = "Field notes", status: int = 200
) -> dict:
    """Run the real browser-svc tier against a controlled rendered DOM."""
    import scraper.fetch_tiers as tiers

    class Client:
        async def post(self, path, json):
            if path.endswith("/browsers"):
                payload = {"id": "test"}
            elif json["action"] == "navigate":
                payload = {
                    "success": True,
                    "result": {"http_status": status, "title": title},
                }
            elif json["action"] == "getContent":
                payload = {"success": True, "result": {"html_length": len(html)}}
            else:
                payload = {"success": True, "result": {"script_result": html}}
            return httpx.Response(200, json=payload)

        async def delete(self, path):
            pass

    @asynccontextmanager
    async def client(**kwargs):
        yield Client()

    monkeypatch.setattr(tiers, "trusted_control_httpx_client", client)
    return await tiers._fetch_via_browser_svc(URL)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", INCIDENTAL_PAGES)
async def test_browser_tier_returns_article_with_page_furniture(monkeypatch, name):
    result = await _browser_fetch(monkeypatch, INCIDENTAL_PAGES[name])

    assert "barrier" not in result
    assert "Section 199" in result["markdown"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("html", "title"),
    [
        pytest.param(
            "<html><head><title>Just a moment...</title>"
            '<script src="/cdn-cgi/challenge-platform/h/g/orchestrate.js"></script>'
            f"{TURNSTILE_HEAD}</head><body><h1>example.test</h1>"
            "<p>Verifying you are human. This may take a few seconds.</p>"
            '<div class="cf-turnstile"></div></body></html>',
            "Just a moment...",
            id="cloudflare-just-a-moment",
        ),
        pytest.param(
            _page(
                '<iframe src="https://geo.captcha-delivery.com/captcha/?t=bv"></iframe>'
            ),
            "Field notes",
            id="datadome-frame",
        ),
        pytest.param(
            _page('<div class="g-recaptcha" data-sitekey="site-key"></div>'),
            "Field notes",
            id="standalone-widget",
        ),
        pytest.param(
            f"<html><head><title>Continue</title>{RECAPTCHA_V3_HEAD}</head><body>"
            f"<p>One more step.</p>{RECAPTCHA_V3_BADGE}</body></html>",
            "Continue",
            id="widget-without-content",
        ),
    ],
)
async def test_browser_tier_refuses_genuine_challenge(monkeypatch, html, title):
    result = await _browser_fetch(monkeypatch, html, title=title)

    assert result["barrier"]["detected"] is True
    assert result["markdown"] == ""


@pytest.mark.asyncio
async def test_browser_tier_refuses_widget_page_titled_as_block_page(monkeypatch):
    html = _page(TURNSTILE_FORM, title="Access denied", head=TURNSTILE_HEAD)

    result = await _browser_fetch(monkeypatch, html, title="Access denied")

    assert result["error_code"] == "BARRIER_DETECTED"
    assert result["barrier"]["provider"] == "turnstile"
    assert result["markdown"] == ""


@pytest.mark.asyncio
async def test_browser_tier_keeps_challenge_diagnostics_on_http_error(monkeypatch):
    html = _page(TURNSTILE_FORM, head=TURNSTILE_HEAD)

    result = await _browser_fetch(monkeypatch, html, status=403)

    assert result["error_code"] == "BARRIER_DETECTED"
    assert result["barrier"]["provider"] == "turnstile"
    assert result["http_status"] == 403
    assert result["markdown"] == ""


@pytest.mark.asyncio
async def test_flaresolverr_keeps_challenge_diagnostics_on_http_error(monkeypatch):
    import scraper.fetch_tiers as tiers

    html = _page(TURNSTILE_FORM, head=TURNSTILE_HEAD)

    class Client:
        async def post(self, path, json):
            solution = {"status": 403, "response": html}
            return httpx.Response(200, json={"status": "ok", "solution": solution})

    @asynccontextmanager
    async def client(**kwargs):
        yield Client()

    monkeypatch.setattr(tiers, "guarded_flare_control", lambda: True)
    monkeypatch.setattr(
        tiers, "trusted_control_base_url", lambda *_: "http://flare.test/v1"
    )
    monkeypatch.setattr(tiers, "trusted_control_httpx_client", client)

    result = await tiers.fetch_via_flaresolverr(URL)

    assert result["error_code"] == "BARRIER_DETECTED"
    assert result["barrier"]["provider"] == "turnstile"
    assert result["http_status"] == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("force_browser", [False, True])
@pytest.mark.parametrize("name", INCIDENTAL_PAGES)
async def test_smart_scrape_accepts_article_with_page_furniture(
    monkeypatch, name, force_browser
):
    import scraper.fetch as fetch

    monkeypatch.setattr(
        fetch._settings, "scraper_private_url_allowlist", "example.test"
    )

    async def proceed(*_args, **_kwargs):
        return True, None

    async def nothing(*_args, **_kwargs):
        return None

    async def probe(url, _client):
        return {"redirect_url": url, "shielded": True, "is_binary": False}

    async def unchanged(result, _url):
        return result

    async def playwright(url):
        return {
            "markdown": f"# Field notes\n\n{ARTICLE}",
            "source": "browser-svc",
            "url": url,
            "raw_html_start": INCIDENTAL_PAGES[name],
        }

    monkeypatch.setattr(fetch, "_politeness_check_and_delay", proceed)
    monkeypatch.setattr(fetch, "_check_cache", nothing)
    monkeypatch.setattr(fetch, "_set_cache", nothing)
    monkeypatch.setattr(fetch, "_head_probe", probe)
    monkeypatch.setattr(fetch, "_enrich_with_politeness", unchanged)
    monkeypatch.setattr(fetch, "fetch_via_playwright", playwright)
    monkeypatch.setattr(fetch, "fetch_via_flaresolverr", nothing)
    monkeypatch.setattr(fetch, "_fetch_via_browser_svc", nothing)
    monkeypatch.setattr("scraper.recovery.attempt_llm_recovery", nothing)

    result = await fetch.smart_scrape(URL, force_browser=force_browser)

    assert "error" not in result
    assert "Section 199" in result["markdown"]


def test_tag_manager_noscript_frame_is_not_a_substack_redirect():
    assert not _is_substack_redirect(INCIDENTAL_PAGES["tag-manager-noscript"])
