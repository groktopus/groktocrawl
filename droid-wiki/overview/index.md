# GroktoCrawl

GroktoCrawl is a self-hosted web data and research platform with a Firecrawl v2-compatible API surface. A Docker Compose deployment connects scraping, search, browser rendering, document parsing, semantic retrieval, background jobs, and LLM-assisted research; the [architecture](architecture.md) page maps their boundaries.

## Start here

- [Architecture](architecture.md): services, persistence, and request flows.
- [Getting started](getting-started.md): fixture demo, production minimum, and local tests.
- [Glossary](glossary.md): names used across the codebase.
- [Service pages](../services/index.md): deployed components and ownership boundaries.
- [Feature pages](../features/index.md): scraping, research, search, and storage capabilities.
- [API overview](../api/index.md): where to find the HTTP and client contracts.
- [Deployment guide](../deployment.md): Compose profiles, service configuration, and operations.
- [Contribution guide](../how-to-contribute/index.md): changes, tests, and review.

## What it does

The public API is implemented by `agent-svc`, which coordinates scraping, crawling, search, sessions, research, and integrations. The repository also includes the CLI, a portal, an MCP server, and internal services for browser rendering, document parsing, and semantic retrieval. The overview in `README.md` lists the current capability groups; the public HTTP contracts are documented in `docs/guides/api.md` and generated at runtime as OpenAPI by `agent-svc/agent/app.py`.

The deployment can use a local fixture profile for deterministic development or external search and model providers for real-world use. Model configuration is OpenAI-compatible through `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL`; search is provided by SlopSearX. See `docker-compose.yml` and `.env.sample` for the actual service wiring and settings.

## Project map

| Area | Location | Role |
|---|---|---|
| Public API and coordination | `agent-svc/agent/` | FastAPI routes, workers, crawling, research, and job state |
| Scraping | `scraper-svc/scraper/` | URL acquisition, extraction, adapters, and quality checks |
| Browser rendering | `browser-svc/browser_svc/` | Browser control and isolated renderer |
| Search and retrieval | `semantic-svc/`, `agent-svc/agent/research/` | Embeddings, vector search, web search, and synthesis |
| User interfaces and integrations | `portal-svc/`, `mcp-svc/`, `groktocrawl` | Browser portal, MCP tools, and command-line client |
| Operations | `docker-compose.yml`, `docs/guides/`, `docs/runbooks/` | Deployment, configuration, and support procedures |

## Current boundaries

The ordinary API jobs are in-process tasks coordinated and persisted through Valkey. Restart recovery can redispatch queued work that was never claimed; work already claimed is not replayed automatically and can fail as `OUTCOME_UNKNOWN`. This is not exactly-once execution. See `docs/adr/0072-valkey-leased-legacy-job-recovery.md` and `docs/runbooks/interrupted-jobs.md`.

Durable research under `/experimental/research/v1` has a separate execution contract, with external-call receipts in Valkey and retained evidence in PostgreSQL. Research-memory artifacts and the two vector indexes have distinct storage and migration boundaries. The [architecture page](architecture.md) explains these distinctions; `docs/adr/README.md` identifies which decisions are accepted or proposed.
