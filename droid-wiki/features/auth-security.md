# Authentication and security

Active contributors: Magnus Hedemark

Security controls are distributed by trust boundary. `agent-svc/agent/auth.py` handles public API-key authentication and warning behavior; internal calls use service authentication from `common/service_auth.py`. URL acquisition and outbound callbacks validate destinations using shared URL and capture-destination helpers. The browser service applies destination restrictions to browser navigation; MCP has separate host/origin validation; portal retained research enforces owner scope and its own origin/request constraints.

| Source | Boundary |
|---|---|
| `agent-svc/agent/auth.py` | Public API key verification |
| `common/service_auth.py` | Internal service authentication |
| `common/capture_destination.py` | DNS validation and pinned outbound connection primitives |
| `common/url.py` | URL and webhook destination utilities |
| `browser-svc/browser_svc/app.py` | Browser navigation checks |
| `mcp-svc/mcp_server.py` | MCP DNS-rebinding host/origin checks and tool annotations |
| `portal-svc/portal/retained_proxy.py` | Owner-scoped and constrained retained-research proxy |

These protections are complementary. Read [Security and capture egress](security-capture-egress.md), [Common libraries](../services/common.md) and the repository [security overview](../security.md); do not imply one guard substitutes for the others.
