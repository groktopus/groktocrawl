# portal-svc

Active contributors: Magnus Hedemark

## Purpose and UI

`portal-svc` is the browser-facing web interface. The root/workspace/run pages use `portal-svc/portal/templates/index.html`; the FastAPI app in `portal-svc/portal/app.py` provides the UI, grounded-answer proxy and metrics. The basic answer experience streams agent-svc `/v2/answer` results. The retained research workspace is a separate owner-scoped interface routed through `portal-svc/portal/retained_proxy.py` and `portal-svc/portal/retained_owner.py`.

## Retained research facade

The portal forwards only an allowlisted set of retained-research operations to the agent's `/experimental/research/v1` API. It enforces owner/session identity, feature gating, request-body constraints, idempotency keys and private/no-store response headers. Research submission, event streaming, export and deletion are distinct from browser local history and from the simple search interface. See [Portal saved research](../features/portal-saved-research.md).

| Source | Responsibility |
|---|---|
| `portal-svc/portal/app.py` | UI routes, answer proxy, origin handling and circuit breaker |
| `portal-svc/portal/retained_proxy.py` | Allowlisted retained-research API proxy |
| `portal-svc/portal/retained_owner.py` | Owner/session scope handling |
| `portal-svc/portal/templates/index.html` | Portal shell and UI |
| `portal-svc/portal/templates/retained_api.js` | Retained-workspace API client |
| `portal-svc/portal/templates/retained_stream.js` | Research event stream presentation |
| `agent-svc/agent/routes/experimental_research.py` | Upstream durable research route |

## Integration and safeguards

The portal calls `agent-svc` using `AGENT_BASE_URL`; configured server credentials are restricted to intended research actions and are not taken from browser-supplied authorization headers. Cross-origin requests and owner context are guarded. The portal does not make all retained-research runtime behavior available unconditionally: agent-side feature/configuration gates remain authoritative.
