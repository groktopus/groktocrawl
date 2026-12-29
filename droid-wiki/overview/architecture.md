# Architecture

GroktoCrawl is a collection of Python services coordinated by a FastAPI agent service and deployed with Docker Compose. This page summarizes service boundaries and the main data flows; `docs/architecture.md` is the detailed source for runtime contracts and storage modes.

## Service map

```mermaid
flowchart LR
    clients["CLI / API clients / portal / MCP"] --> agent["agent-svc\npublic API and coordinator"]
    agent <--> valkey[("Valkey\njobs, cache, research state")]
    agent --> scraper["scraper-svc\nfetch and extraction"]
    scraper --> browser["browser-svc\nrendering control"]
    scraper --> egress["capture-egress-svc\nguarded outbound capture"]
    agent --> search["SlopSearX\nsearch"]
    agent --> llm["OpenAI-compatible model"]
    agent --> parse["parse-svc\ndocuments"]
    agent --> semantic["semantic-svc\nembeddings and retrieval"]
    semantic -. configured vector mode .-> qdrant[("Qdrant")]
    semantic -. configured vector mode .-> postgres[("PostgreSQL + pgvector")]
    agent <-->|durable research| postgres
    portal["portal-svc"] --> agent
    mcp["mcp-svc"] --> agent
    ofelia["Ofelia"] -. scheduled monitors .-> agent
```

The diagram is a capability view: selected Compose profiles and environment settings determine which optional services and storage edges are active. In particular, the semantic page index and research-memory vectors have separate modes. Compose definitions are in `docker-compose.yml`; the central app wiring is in `agent-svc/agent/app.py`.

## Request and job flow

`agent-svc/agent/routes/` groups the public endpoints by feature. The route package assembles those routers in `agent-svc/agent/routes/__init__.py`, and `agent-svc/agent/app.py` mounts the API router with authentication dependencies. A route either performs synchronous work through a service client or creates a Valkey job and tracks an in-process task. Crawl execution is orchestrated by `agent-svc/agent/crawler.py`; general job execution and recovery are coordinated by the worker and job-execution modules.

Valkey persists job status, ownership leases, and terminal webhook intent. Startup may redispatch an unclaimed queued job; it does not blindly replay claimed work after a crash. A claimed job can become `OUTCOME_UNKNOWN` after its lease expires, and partial writes across services are not rolled back. Webhook delivery is at-least-once, with stable event IDs for receiver-side deduplication. These guarantees apply to legacy API jobs, not as a substitute for the durable-research contract. See `docs/adr/0072-valkey-leased-legacy-job-recovery.md` and `docs/adr/0070-execute-live-durable-research.md`.

## Scrape flow

The scraper first checks specialized adapters and then follows the configured generic acquisition path. That path can use lightweight text endpoints, browser rendering, and optional recovery services, with quality checks before returning content. `scraper-svc/scraper/fetch.py` orchestrates acquisition, while `scraper-svc/scraper/extract.py` applies HTML-to-Markdown extraction and content-quality gates. The browser control service and renderer are distinct containers; capture egress is routed through the dedicated service in the protected topology. `docs/adr/0036-split-scraper-fetch-modules.md` tracks the split between orchestration modules.

## Storage boundaries

| Data | Authority | Notes |
|---|---|---|
| Legacy jobs, caches, and research-memory artifacts | Valkey | Job recovery is fenced; research-memory vector projection is separate. |
| Durable research sources and reports | PostgreSQL | Captured source bytes and publications follow the `/experimental/research/v1` contract. |
| Semantic page vectors | Qdrant or PostgreSQL | Selected by `VECTOR_STORE_MODE`; PostgreSQL-only mode is `pgvector_only`. |
| Research-memory vectors | Qdrant or PostgreSQL | Selected independently by `RESEARCH_MEMORY_VECTOR_MODE`. |
| Private offline archives | Private volume and PostgreSQL records | Export is owner-scoped; refer to `docs/guides/offline-evidence.md`. |

Qdrant remains the default for unmigrated deployments. PostgreSQL vector modes require their own backfill and parity checks; enabling one does not migrate the other index. Use `docs/runbooks/research-memory-pgvector.md` and `docs/adr/0071-use-pgvector-for-research-memory-with-reversible-rollback.md` before changing deployed storage.

## Runtime inventory

The project uses Python 3.12 and FastAPI for its HTTP services. The root workspace in `pyproject.toml` includes eight Python service packages; the full repository also has the CLI, MCP service, capture-egress and Flare helper services, fixtures, and tests. The source is mostly Python with a small JavaScript portal. The `services/` wiki section links service-specific pages.

## Related pages

For service responsibilities, see [Services](../services/index.md).
