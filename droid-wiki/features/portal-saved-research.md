# Portal saved research

Active contributors: Magnus Hedemark

## User-facing workspace

The portal supports both simple grounded-answer streaming and a retained research workspace. The latter is an owner-scoped facade in `portal-svc/portal/retained_proxy.py`, with identity/session logic in `portal-svc/portal/retained_owner.py` and UI behavior under `portal-svc/portal/templates/`. It forwards an allowlisted subset of operations to the agent's durable research API; it is not just browser localStorage history.

The facade constrains paths and request schemas, requires submission idempotency keys, enforces owner context and returns private/no-store responses. Research operations can include capability discovery, run submission/status/events, ask-stream, cancellation, evidence, workspace actions and exports, subject to feature/configuration gates. The agent remains authoritative for admission, execution and retention.

| Source | Responsibility |
|---|---|
| `portal-svc/portal/app.py` | Portal UI and answer proxy |
| `portal-svc/portal/retained_proxy.py` | Allowlisted research API proxy and body validation |
| `portal-svc/portal/retained_owner.py` | Retained owner and session context |
| `portal-svc/portal/templates/index.html` | Workspace shell |
| `portal-svc/portal/templates/retained_api.js` | Workspace API calls |
| `portal-svc/portal/templates/retained_actions.js` | User actions and presentation |
| `portal-svc/portal/templates/retained_stream.js` | Live event stream handling |
| `agent-svc/agent/routes/experimental_research.py` | Upstream durable research API |
| `common/portal_owner.py`, `common/research_config.py` | Shared owner and feature contracts |

## Execution and limits

The interface does not enable durable research by itself. Research deployment controls, owner identity and the durable execution contract apply. Durable research preserves source/evidence authority and avoids replaying ambiguous external operations; terminal callback handling is separate. See [Research and durable execution](research-durable-execution.md) and [Portal service](../services/portal-svc.md).
