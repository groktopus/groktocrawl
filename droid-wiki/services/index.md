# Services

The service lens describes deployable processes and shared libraries in the current stack. The central API/orchestrator is `agent-svc`; it delegates page acquisition, browser execution, document parsing and semantic inference to focused services. [Feature pages](../features/index.md) trace behavior across these boundaries.

- [Agent service](agent-svc.md) — API routing, jobs, search and research orchestration
- [Scraper service](scraper-svc.md) — URL acquisition, adapters and quality-gated extraction
- [Browser service](browser-svc.md) — isolated Playwright sessions and controlled rendering
- [Capture egress service](capture-egress-svc.md) — constrained outbound proxy for source capture and model traffic
- [Parse service](parse-svc.md) — uploaded document conversion and OCR
- [Semantic service](semantic-svc.md) — embeddings, reranking and semantic page index
- [Portal service](portal-svc.md) — human-facing search and retained-research workspace
- [MCP service](mcp-svc.md) — Model Context Protocol tools over the API
- [LLM fixture service](llm-svc.md) — deterministic OpenAI-compatible test endpoint
- [Common libraries](common.md) — shared security, network, telemetry and configuration primitives
