# Scraping pipeline

Active contributors: Magnus Hedemark

## Dispatch is conditional

The current orchestration source is `smart_scrape()` in `scraper-svc/scraper/fetch.py`. It combines destination checks, cache behavior, adapters, binary handling, politeness, quality evaluation and recovery decisions. Therefore there is no guarantee that every request passes through every named tier. `force_browser` and `lightweight_only` alter the path, adapters run before normal acquisition, and barrier recovery is coordinated separately.

The ordinary acquisition mechanisms include llms.txt, HTTP content negotiation, Playwright rendering, FlareSolverr and LLM-assisted extraction recovery. A conditional Substack browser-service fallback also exists. Implementations are split across `scraper-svc/scraper/fetch_tiers.py`, `scraper-svc/scraper/fetch_quality.py`, `scraper-svc/scraper/barrier.py`, `scraper-svc/scraper/barrier_recovery.py` and `scraper-svc/scraper/recovery.py`. Quality gates distinguish useful content from block pages, boilerplate and incomplete results; output metadata communicates source and quality. The post-extraction block-page gate avoids treating technology terms or error-like wording in the body of substantial articles as proof of an interstitial: those patterns are checked as headlines/title evidence, while standalone access notices can still flag a gated preview. Rendered-page barrier handling also tolerates incidental CAPTCHA scripts, badges or widgets when the successful response contains healthy article text and page-level checks do not identify a challenge; challenge pages and widget-bearing HTTP errors retain barrier classification and provider diagnostics. Google Tag Manager's `noscript` iframe is not considered a Substack redirect. See `scraper-svc/scraper/extract.py`, `scraper-svc/scraper/fetch_quality.py`, `scraper-svc/scraper/fetch_tiers.py`, `scraper-svc/scraper/barrier.py` and regression coverage in `tests/unit/test_barrier_false_positives.py`.

The Valkey control helper in `scraper-svc/scraper/valkey_control.py` exposes a restricted Redis-compatible operation set over a Unix socket. The standalone helper serves that socket for cache and politeness operations when `VALKEY_RPC_SOCKET` is configured; it does not manage browser cookies or browser session state.

## Adapter and output boundaries

Site adapters in `scraper-svc/scraper/adapters/` may fetch site-specific APIs or normalize specialized formats. The adapter registry in `scraper-svc/scraper/adapters/base.py` performs ordered matching. Adapter failures can permit standard-path fallback; adapter presence does not justify dropping common destination controls. See [Site adapters](adapters.md).

| Source | Purpose |
|---|---|
| `scraper-svc/scraper/fetch.py` | Main orchestration, dispatch and recovery integration |
| `scraper-svc/scraper/fetch_tiers.py` | Acquisition mechanisms and browser paths |
| `scraper-svc/scraper/extract.py` | HTML-to-markdown conversion and quality assessment entrypoints |
| `scraper-svc/scraper/fetch_quality.py` | Quality acceptance and barrier classification |
| `scraper-svc/scraper/barrier_recovery.py` | Conditional recovery planning and attempt tracking |
| `scraper-svc/scraper/cache.py` | Cache/revalidation integration |
| `scraper-svc/scraper/politeness.py` | Robots and domain pacing |
| `scraper-svc/scraper/app.py` | Service endpoint and request models |
| `scraper-svc/scraper/valkey_control.py` | Restricted local Valkey control client and server |
| `agent-svc/agent/scraper_client.py` | Agent-facing scraper transport |
| `common/capture_destination.py` | Shared source destination validation and pinned connections |

The public `POST /v2/scrape` path is in `agent-svc/agent/routes/scrape.py`; it delegates actual acquisition to scraper-svc. Browser rendering uses [Browser sessions](browser-sessions.md) only for its respective workflows; regular scraping can use a browser service render without creating a user-managed browser session.
