# Search and grounded answers

Active contributors: Magnus Hedemark

## Search retrieval

The public search routes are in `agent-svc/agent/routes/search.py`; `agent-svc/agent/searxng_client.py` translates requests into the configured search backend. Search supports source/category constraints and metadata such as date filters. Fast keyword retrieval is distinct from richer/deep synthesis paths and from retrieval modes that use semantic/vector stores. The request model in `agent-svc/agent/models.py` defines combinations and validation constraints; do not assume every paging, streaming, image or retrieval combination is accepted.

Semantic retrieval delegates through `agent-svc/agent/semantic_client.py` to semantic-svc; keyword search, scraped/enriched results, and vector results have separate data sources. See [Research memory and vector stores](research-memory-vectors.md).

## Grounded answer

`POST /v2/answer` is served by the agent route and research loop: discover sources, scrape selected pages, build bounded evidence, synthesize an answer and validate citations. Answer requests can stream SSE events. In streaming mode, discovery/source events precede token events; generated text is validated and correction is bounded before accepted output is emitted. The final event includes the result, source/citation details and timing. A failed or invalid synthesis is not equivalent to a successful grounded answer.

| Source | Responsibility |
|---|---|
| `agent-svc/agent/routes/search.py` | Search endpoint modes and stream path |
| `agent-svc/agent/routes/agent.py` | `/v2/answer` and agent request routes |
| `agent-svc/agent/research/loop.py` | Discovery/acquisition, evidence and synthesis orchestration |
| `agent-svc/agent/research/discovery.py` | Search-result acquisition and scraping coordination |
| `agent-svc/agent/discovery.py` | Destination-validated HTTP transport for homepage and sitemap discovery, including bounded document decoding |
| `agent-svc/agent/research/evidence.py` | Evidence construction and budget checks |
| `agent-svc/agent/research/citations.py` | Citation interpretation/validation helpers |
| `agent-svc/agent/research/citation_recovery.py` | Bounded recovery for invalid output |
| `agent-svc/agent/searxng_client.py` | Search backend client |
| `agent-svc/agent/semantic_client.py` | Semantic service client |
| `portal-svc/portal/app.py` | Portal's answer proxy and SSE forwarding |

The Portal and MCP interfaces consume related API capabilities but do not replace API contracts. See [API, CLI and MCP surfaces](api-cli-mcp.md) and [Portal saved research](portal-saved-research.md).
