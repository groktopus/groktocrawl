# Features

Cross-service implementation topics, organized around user-visible behavior and its actual runtime boundaries. [Services](../services/index.md) describes deployable units.

- [Crawl jobs and audits](crawl-jobs-audits.md) — BFS crawling, bounds, durable observations and reports
- [Scraping pipeline](scraping-pipeline.md) — conditional acquisition, recovery and quality gates
- [Site adapters](adapters.md) — site-specific extraction hooks
- [API, CLI and MCP surfaces](api-cli-mcp.md) — public API and client/tool entry points
- [Research and durable execution](research-durable-execution.md) — research loops and separately durable live runs
- [Search and grounded answers](search-answer.md) — retrieval modes, synthesis, citations and SSE
- [Research memory and vector stores](research-memory-vectors.md) — two distinct vector-backed capabilities
- [Browser sessions](browser-sessions.md) — interactive browser lifecycle and policy
- [Monitors and webhooks](monitors-webhooks.md) — scheduled checks and terminal notifications
- [Document extraction and parsing](extraction-parse.md) — structured extraction and uploaded files
- [Portal saved research](portal-saved-research.md) — owner-scoped retained workspace
- [Security and capture egress](security-capture-egress.md) — URL policy, internal auth and bounded outbound paths
- [Scrape caching](scrape-cache.md) — freshness-aware cache behavior
