# Search pipeline

Active contributors: Magnus Hedemark

## Search modes

The public endpoints are implemented in `agent-svc/agent/routes/search.py`; backend category/source translation is in `agent-svc/agent/searxng_client.py`. V1 search returns a compatibility shape, while v2 supports fast/deep search types and multiple retrieval modes described by request schemas. Fast keyword search returns search-backend results. Other paths can scrape/enrich results, invoke research synthesis, use semantic retrieval or query the vector index. Parameter combinations are constrained; inspect validation in `agent-svc/agent/models.py` and route handling instead of assuming every mode supports paging, streaming, image sources and offset continuation.

Semantic/vector requests call semantic-svc through `agent-svc/agent/semantic_client.py`; hybrid modes merge data sources and deduplicate by URL. Search can stream selected workflows, but stream events vary by path. This feature is distinct from grounded answer synthesis, described in [Search and grounded answers](search-answer.md).

| Source | Purpose |
|---|---|
| `agent-svc/agent/routes/search.py` | V1/v2 route behavior and mode selection |
| `agent-svc/agent/searxng_client.py` | Search backend client and category translation |
| `agent-svc/agent/research/search.py` | Research search helpers |
| `agent-svc/agent/research/loop.py` | Rich/deep synthesis workflows |
| `agent-svc/agent/semantic_client.py` | Vector and semantic-service operations |
| `semantic-svc/router_search.py` | Vector search and semantic retrieval |
| `agent-svc/agent/models.py` | Request/response validation |

See [Research memory and vector stores](research-memory-vectors.md) to distinguish page-index retrieval from research-memory reuse, and [MCP surfaces](api-cli-mcp.md) for alternate API access.
