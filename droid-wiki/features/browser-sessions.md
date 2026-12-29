# Browser sessions

Active contributors: Magnus Hedemark

## Interactive sessions

The agent API proxies interactive browser operations through `/v2/browser` routes in `agent-svc/agent/routes/browser.py`. The `browser-svc` endpoints create, list, execute actions against and destroy sessions. `browser-svc/browser_svc/app.py` owns HTTP validation and browser actions; `browser-svc/browser_svc/lifecycle.py` manages session/browser ownership. Session lifecycle is bounded, and process health/capacity recovery is handled by supporting browser modules.

Navigation and action routes validate destination policy; arbitrary access to internal networks is not an intended capability. The browser service uses shared `common/capture_destination.py` and `common/url.py` functions, and is privately networked in deployment. See [Security and capture egress](security-capture-egress.md).

## Browser rendering is a separate path

Scraper-svc can request browser rendering for a scrape, but that should not be conflated with a user-created browser session. The scraping workflow is orchestrated through `scraper-svc/scraper/fetch.py` and browser tier implementations in `scraper-svc/scraper/fetch_tiers.py`; see [Scraping pipeline](scraping-pipeline.md).

| Source | Responsibility |
|---|---|
| `agent-svc/agent/routes/browser.py` | Public browser-session proxy routes |
| `agent-svc/agent/routes/_helpers.py` | Internal browser-service proxy helper |
| `browser-svc/browser_svc/app.py` | Browser service API, action validation and dispatch |
| `browser-svc/browser_svc/lifecycle.py` | Session lifecycle ownership |
| `browser-svc/browser_svc/controller.py` | Browser process coordination |
| `browser-svc/browser_svc/recovery.py` | Process recovery/recycling |
| `mcp-svc/browser_handler.py` | MCP browser-tool adapter |

MCP session bookkeeping is not the browser process itself. See [MCP service](../services/mcp-svc.md).
