# mcp-svc

Active contributors: Magnus Hedemark

## Purpose

`mcp-svc` exposes GroktoCrawl capabilities to Model Context Protocol clients through the official Python MCP SDK and Streamable HTTP transport. Its tool handlers call agent-svc through `mcp-svc/groktocrawl_client.py`; the MCP process does not reimplement the underlying research/crawl work. `mcp-svc/mcp_server.py` declares the tool surface and annotations, while `mcp-svc/pagination.py` and session/browser handlers support specialized tools.

## Tool and transport design

The server maps expressible agent `/v2` operations to MCP tools, with explicit exemptions for routes that need SSE, two-phase upload or internal admission semantics. Read-only and destructive annotations communicate tool intent. Host/origin validation is fail-closed: `MCP_ALLOWED_HOSTS` extends the default loopback host allowlist and does not disable DNS-rebinding protection. API endpoint availability and MCP tool coverage can differ by design.

| Source | Responsibility |
|---|---|
| `mcp-svc/mcp_server.py` | FastMCP server, tool declarations, transport and policy |
| `mcp-svc/groktocrawl_client.py` | HTTP API client |
| `mcp-svc/pagination.py` | Tool pagination response adaptation |
| `mcp-svc/browser_handler.py` | Browser-session MCP actions |
| `mcp-svc/session_store.py` | MCP-side browser/session bookkeeping |
| `scripts/check-mcp-coverage.py` | Enforced tool/API coverage policy |

## Integration

The MCP server targets `GROKTOCRAWL_URL` (or the documented fallback) and may pass its configured API credential to the upstream client. It has its own session bookkeeping for browser tools; authoritative browser execution remains with agent/browser services. See [API, CLI and MCP surfaces](../features/api-cli-mcp.md) and [Browser sessions](../features/browser-sessions.md).
