# API, CLI and MCP surfaces

Active contributors: Magnus Hedemark

## HTTP API

The agent FastAPI application composes domain routers in `agent-svc/agent/routes/__init__.py`; implementations are grouped by feature under `agent-svc/agent/routes/`, with contracts in `agent-svc/agent/models.py`. Routes include scrape, crawl, search, agent/answer, extract, parse, browser, monitors, map, sessions/documents, research-memory and separately gated experimental research functionality. Versioned v1 compatibility and `/v2` APIs coexist. Not all endpoints share synchronous/job/SSE behavior: inspect the route and model contract for the operation in question.

## CLI and MCP

The `groktocrawl` executable is the repository-root script `groktocrawl`; `scripts/check-cli-coverage.py` checks its dispatch coverage against API routes and records endpoint exemptions. Use its documented flags rather than assuming every API option maps one-for-one. The MCP server in `mcp-svc/mcp_server.py` exposes tools through Streamable HTTP and invokes the API through `mcp-svc/groktocrawl_client.py`. A coverage checker documents/enforces which expressible v2 routes have tools and which are excluded because of streaming, staged upload or internal admission requirements. MCP tool annotations communicate read-only/destructive intent; transport host/origin policy is independently enforced.

| Source | Purpose |
|---|---|
| `agent-svc/agent/app.py` | FastAPI application and router mounting |
| `agent-svc/agent/routes/__init__.py` | Route domain composition |
| `agent-svc/agent/models.py` | Request/response contracts |
| `groktocrawl` | User CLI command implementations and API client |
| `scripts/check-cli-coverage.py` | CLI route coverage verification |
| `mcp-svc/mcp_server.py` | MCP tool surface and server transport |
| `mcp-svc/groktocrawl_client.py` | MCP upstream API client |
| `scripts/check-mcp-coverage.py` | MCP coverage policy verification |

These are alternate interfaces to underlying behaviors, not independent implementations. See [agent-svc](../services/agent-svc.md), [MCP service](../services/mcp-svc.md), and [Browser sessions](browser-sessions.md).
