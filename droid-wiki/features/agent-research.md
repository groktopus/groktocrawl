# Agent research

Active contributors: Magnus Hedemark

## Standard `/v2/agent` and answer flows

The standard agent research capability searches for evidence, acquires source pages through scraper-svc, builds bounded evidence, synthesizes through the configured LLM client and validates citations. `agent-svc/agent/routes/agent.py` owns request/job and SSE route behavior; `agent-svc/agent/research/loop.py` coordinates standard agent, answer and extraction research loops. Non-streaming agent calls use a Valkey-backed job lifecycle; streaming calls run inline and emit discovery events before synthesis output. Streaming synthesis is validated before accepted answer tokens are delivered, with at most bounded corrective generation.

`agent-svc/agent/research/prompts.py` contains the fixed system prompts; supporting modules cover discovery, source registry, evidence, citations and recovery. Grounded Q&A is the synchronous `/v2/answer` workflow. URL-based structured extraction is a separate job path. See [Search and grounded answers](search-answer.md) and [Document extraction and parsing](extraction-parse.md).

## Durable research is separate

The `/experimental/research/v1` feature has PostgreSQL source/evidence authority and Valkey admission/ownership/operation receipts, with leases and publication fencing. Its explicit configuration and no-blind-replay contract are not shared with ordinary `/v2/agent` jobs. See [Research and durable execution](research-durable-execution.md) before discussing or changing it.

| Source | Purpose |
|---|---|
| `agent-svc/agent/routes/agent.py` | Standard agent and answer HTTP endpoints |
| `agent-svc/agent/research/loop.py` | Main research and answer loops |
| `agent-svc/agent/research/prompts.py` | System prompt constants |
| `agent-svc/agent/research/discovery.py` | Search and source acquisition orchestration |
| `agent-svc/agent/research/evidence.py` | Evidence selection and budget handling |
| `agent-svc/agent/research/citations.py` | Citation validation helpers |
| `agent-svc/agent/worker.py` | Job processors |
| `agent-svc/agent/llm.py` | OpenAI-compatible model client |
| `agent-svc/agent/experimental/live_runner.py` | Durable live execution (separate contract) |
