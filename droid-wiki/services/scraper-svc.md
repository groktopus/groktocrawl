# scraper-svc

Active contributors: Magnus Hedemark

## Purpose

The scraper service turns a source URL into structured metadata and markdown. Its FastAPI boundary is implemented in `scraper-svc/scraper/app.py`; agent-svc calls it through `agent-svc/agent/scraper_client.py`. The orchestration source is `scraper-svc/scraper/fetch.py`, supported by split tier, quality, cache, browser and recovery modules. It is not a fixed linear ladder: cache, adapters, binary handling, politeness, quality gates, barriers, explicit lightweight/force-browser modes and conditional recovery change which operations run.

## Request flow

`smart_scrape()` first validates destination policy and handles cache/adapters and request-specific modes before deciding which normal fetch/recovery stages apply. Normal acquisition can use llms.txt discovery, HTTP content negotiation, Playwright, FlareSolverr, and LLM-assisted recovery; a conditional Substack browser-service fallback also exists. `scraper-svc/scraper/fetch_tiers.py` contains acquisition tier implementations, `scraper-svc/scraper/fetch_quality.py` assesses extraction output and rendered barriers, `scraper-svc/scraper/barrier.py` classifies challenge signals, and `scraper-svc/scraper/barrier_recovery.py` coordinates barrier-aware recovery. Block-page checks distinguish challenge headlines and standalone access notices from ordinary wording in substantial article text. Successful rendered articles are not automatically rejected for incidental CAPTCHA scripts, score-only badges, or form widgets if article and page-level checks are healthy; actual challenges and widget-bearing HTTP errors remain classified as barriers. See [Scraping pipeline](../features/scraping-pipeline.md) and `tests/unit/test_barrier_false_positives.py`.

| Source | Responsibility |
|---|---|
| `scraper-svc/scraper/app.py` | HTTP service and scrape request boundary |
| `scraper-svc/scraper/fetch.py` | Main dispatch, cache/politeness/recovery orchestration |
| `scraper-svc/scraper/fetch_tiers.py` | HTTP, llms.txt, browser and FlareSolverr fetch operations |
| `scraper-svc/scraper/extract.py` | HTML-to-markdown extraction and quality gates |
| `scraper-svc/scraper/fetch_quality.py` | Quality and barrier outcome decisions |
| `scraper-svc/scraper/cache.py` | Valkey freshness/revalidation cache |
| `scraper-svc/scraper/politeness.py` | Domain-level robots and pacing behavior |
| `scraper-svc/scraper/adapters/base.py` | Adapter protocol, registry and dispatch |
| `scraper-svc/scraper/public_source.py`, `scraper-svc/scraper/source_http.py` | Source transport and destination-policy integration |
| `scraper-svc/Dockerfile` | Scraper image and Playwright/Chromium installation |
| `tests/unit/test_playwright_image_build.py` | Regression checks for browser installation in service images |

## Adapters and extraction outcomes

Adapters are loaded from `scraper-svc/scraper/adapters/` and can provide tailored acquisition or normalization for supported sites. An adapter is an early hook, not a guarantee that all standard-path defenses are bypassed: adapter failures can fall back to normal processing, and shared destination controls still matter. Quality gates and machine-readable errors can mark an extraction incomplete or blocked rather than returning misleading page content. See [Site adapters](../features/adapters.md).

## Integrations

The scraper may use `browser-svc` for rendered pages and `capture-egress-svc`-backed source transports where configured. Valkey supports caching, politeness and coordination. LLM recovery is conditional and uses configured model transport. Request limits, private-address defenses, response-size bounds and failure modes are distributed across fetch orchestration, transport and shared common primitives; avoid describing the scraper as unrestricted arbitrary URL fetching.
