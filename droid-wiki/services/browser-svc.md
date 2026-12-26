# browser-svc

Active contributors: Magnus Hedemark

## Purpose and boundary

`browser-svc` owns isolated Playwright/Chromium execution. Its network-facing controller forwards a bounded, fixed set of browser API routes over a Unix-domain socket to a separate renderer process, which runs Playwright and enforces the capture proxy policy. The controller and renderer implementations are in `browser-svc/browser_svc/controller.py` and `browser-svc/browser_svc/app.py`.

## Session API and lifecycle

The public controller accepts only health, metrics and browser-session paths, limits request bodies, strips hop-by-hop headers, and connects only to the configured local renderer socket. It does not import or run Playwright. The renderer app in `browser-svc/browser_svc/app.py` owns session creation, enumeration, action execution, deletion and destination checks. Each session has an isolated browser context and bounded lifecycle. `browser-svc/browser_svc/lifecycle.py` owns browser lifecycle abstractions; `browser-svc/browser_svc/recovery.py` and `browser-svc/browser_svc/process_health.py` provide process recovery and capacity/health support.

```mermaid
sequenceDiagram
    participant Caller
    participant Controller as Controller API
    participant Socket as Fixed Unix socket
    participant Renderer as Renderer API
    participant Chromium
    Caller->>Controller: Browser API request
    Controller->>Controller: Allowlist path and bound body
    Controller->>Socket: Forward request
    Socket->>Renderer: Request to renderer
    Renderer->>Chromium: Validated browser action
    Chromium-->>Renderer: Result
    Renderer-->>Controller: Response
    Controller-->>Caller: Stream response
```

| Source | Responsibility |
|---|---|
| `browser-svc/browser_svc/app.py` | Browser session HTTP API, destination checks and action dispatch |
| `browser-svc/browser_svc/lifecycle.py` | Browser ownership and session lifecycle |
| `browser-svc/browser_svc/controller.py` | Network-facing API controller, route allowlist, body limits and fixed Unix-socket forwarding |
| `browser-svc/browser_svc/controller_entrypoint.py`, `browser-svc/browser_svc/renderer_entrypoint.py` | Isolated process entrypoints |
| `browser-svc/Dockerfile` | Browser service image and Playwright/Chromium installation |
| `browser-svc/browser_svc/recovery.py` | Container/process recycling behavior |
| `browser-svc/browser_svc/capacity_metrics.py` | Capacity instrumentation |

## Integrations and security

`scraper-svc` uses browser rendering for JavaScript-dependent content; agent routes proxy interactive sessions through the controller. The renderer validates destinations and sends eligible browser traffic through the protected capture proxy, using shared destination parsing from `common/capture_destination.py` and URL helpers from `common/url.py`. Preserve the controller's fixed-socket boundary, DNS/private-destination defenses, session isolation, capacity limits and private service networking when changing browser behavior. See [Browser sessions](../features/browser-sessions.md) and [Security and capture egress](../features/security-capture-egress.md).
