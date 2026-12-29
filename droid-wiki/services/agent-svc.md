# agent-svc

Active contributors: Magnus Hedemark

## Purpose and boundary

`agent-svc` is the public FastAPI API and orchestration process. It assembles dependencies at startup, registers domain route modules, owns synchronous search/scrape/answer flows, and submits longer work through the Valkey-backed job store and tracked background execution. It delegates URL fetching to `scraper-svc`, search discovery to SlopSearX through its SearXNG-compatible API client, model calls to the configured OpenAI-compatible client, and vector operations to `semantic-svc`. Its broad route surface includes legacy-compatible v1/v2 endpoints and separately gated durable research routes.

## Runtime composition

`create_app()` in `agent-svc/agent/app.py` loads settings and constructs shared clients and stores in app state. `agent-svc/agent/routes/__init__.py` combines feature routers; route handlers live by domain under `agent-svc/agent/routes/`. Request schemas are in `agent-svc/agent/models.py`. `agent-svc/agent/worker.py`, `agent-svc/agent/job_execution.py` and `agent-svc/agent/tasks.py` mediate job execution and tracking; Valkey job state and its lease/fencing transitions are implemented by `agent-svc/agent/store.py`.

| Concern | Source | Responsibility |
|---|---|---|
| App and dependency wiring | `agent-svc/agent/app.py` | Startup, middleware, clients, feature wiring, health and metrics |
| Route composition | `agent-svc/agent/routes/__init__.py` | Combines per-domain routers |
| API schemas | `agent-svc/agent/models.py` | Request and response contracts |
| Job processing | `agent-svc/agent/worker.py`, `agent-svc/agent/job_execution.py` | Job processors and claim/dispatch integration |
| Persistent job state | `agent-svc/agent/store.py` | Valkey records, execution fencing, terminal state and webhook intents |
| Client configuration | `agent-svc/agent/settings.py` | Service URLs, model and operational settings |
| Model client | `agent-svc/agent/llm.py` | Configured LLM transport |
| Service clients | `agent-svc/agent/scraper_client.py`, `agent-svc/agent/searxng_client.py`, `agent-svc/agent/semantic_client.py` | Scraping, search and semantic-service calls |

## HTTP and job patterns

Most externally exposed API routes are composed under the `/v2` surface. Synchronous paths return inline responses or SSE. Job-oriented APIs persist a job and submit work; callers poll status or use the relevant stream endpoint. This is not a general-purpose durable queue: legacy inline jobs have explicit lease/recovery semantics and partial artifacts across services do not form a distributed transaction. See [crawl jobs and audits](../features/crawl-jobs-audits.md) and [webhooks and monitors](../features/monitors-webhooks.md).

The route package currently includes scrape, agent, crawl, search, map, extract, monitor, browser, webhook, llmstxt, citations, planning, sessions/documents, research memory, parse, similarity, enrichment, experimental research, offline exports and follow-up handlers. The route composition file is the canonical locator for this surface.

## Research and retrieval

The standard research loops are in `agent-svc/agent/research/`; `agent-svc/agent/research/loop.py` coordinates discovery/acquisition, evidence building, LLM synthesis, citation checks and streaming events. `agent-svc/agent/routes/search.py` exposes search modes; `agent-svc/agent/research_memory.py` implements research-artifact reuse. Experimental durable research uses separately scoped modules in `agent-svc/agent/experimental/`, including `agent-svc/agent/experimental/live_runner.py` and durable-ledger contracts. Read [Research and durable execution](../features/research-durable-execution.md), [Search and grounded answers](../features/search-answer.md), and [Research memory and vectors](../features/research-memory-vectors.md).

## Security and operations

`agent-svc/agent/auth.py` and app middleware govern API-key behavior; common request middleware and service authentication are shared from `common/`. Source-facing operations must preserve destination validation, scoped access and bounded resource policies. Health and metrics are wired by the app and service clients. Runtime flags are controls, not proof that a feature is enabled or deployment-ready; consult the relevant ADR and deployment configuration.
