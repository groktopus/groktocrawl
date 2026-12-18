# GroktoCrawl architecture

## System context

This is a capability map, not an inventory of a running deployment. Dashed
storage edges depend on the selected vector modes; Qdrant is not a required
service in the [PostgreSQL-only topology](#postgresql-only-vector-topology).
The repository keeps Qdrant defaults for installations that have not migrated.

```mermaid
flowchart LR
    client["API clients / CLI / portal / MCP clients"] --> agent["agent-svc\nFastAPI public API"]
    agent <--> valkey[("Valkey\njobs, sessions, cache")]
    agent --> scraper["scraper-svc\nfetch and extraction"]
    agent --> search["SlopSearX\nweb discovery"]
    agent --> llm["OpenAI-compatible LLM"]
    agent --> parse["parse-svc\ndocument parsing"]
    agent --> semantic["semantic-svc\nembeddings and reranking"]
    semantic -. Qdrant modes .-> qdrant[("Qdrant\noptional vector service")]
    semantic -. PostgreSQL modes .-> postgres[("PostgreSQL\nretained research and vector projections")]
    agent <-->|durable research| postgres
    agent -. PostgreSQL research-memory modes .-> postgres
    agent -. Qdrant research-memory modes .-> qdrant
    scraper --> browser["browser-svc\nPlaywright sessions"]
    scraper -. optional .-> flare["FlareSolverr"]
    portal["portal-svc"] --> agent
    mcp["mcp-svc"] --> agent
    ofelia["Ofelia scheduler"] -. monitor runs .-> agent
```

`agent-svc` owns the public `/v2` API, authorization, request IDs, health and metrics. It composes domain routers from `agent/routes/`, owns background tasks through `TaskTracker`, and stores persistent job records in Valkey. Jobs are processed in-process with `asyncio.create_task()`; there is no external job owner or worker queue.

## Existing API job execution

```mermaid
flowchart TD
    request["Request"] --> route["Domain route"]
    route --> direct{"Synchronous?"}
    direct -->|yes| client["Service client / domain module"]
    direct -->|no| store["Create Valkey job"] --> task["TaskTracker background task"]
    task --> worker["worker.py / CrawlEngine / monitor"]
    worker --> store
    worker --> hook["Webhook or SSE event"]
    client --> response["Response"]
    store --> response
```

### Asynchronous job durability contract

Valkey stores job metadata, status, completed results, execution leases, and a webhook outbox. `TaskTracker` gives in-flight work a five-second grace period during an orderly shutdown, then cancels remaining tasks. At startup, only jobs still queued and never claimed are reconstructed from their normalized request. A claimed job whose owner disappears is not replayed; after lease expiry it becomes `failed` with `OUTCOME_UNKNOWN`.

After process loss:

- An old record without an execution marker is treated as `OUTCOME_UNKNOWN`; a newly queued record may be dispatched once through the fenced owner.
- A cancellation request atomically records cancellation and revokes the current fence. The worker task itself remains process-local.
- Partial artifacts already written to Valkey, the selected vector store, or another downstream system can remain; there is no transaction or rollback across those stores.
- Completion and failure webhook intent is committed with the terminal state and replayed at-least-once with the original `webhookId`; receivers must deduplicate it.

This is fail-closed recovery, not general resumability or exactly-once execution. The owner and remaining consistency limits are specified in [ADR-0072](adr/0072-valkey-leased-legacy-job-recovery.md), which updates the historical decision in [ADR-0047](adr/0047-defer-restart-safe-execution.md). Operators should follow the [Interrupted Jobs runbook](runbooks/interrupted-jobs.md). This boundary extends the best-effort decision in [ADR-0035](adr/0035-graceful-shutdown.md).

Research code lives in `agent/research/`: it plans a query, discovers sources, scrapes them, synthesizes with the LLM, optionally detects gaps for another pass, and can stream progress and tokens. Research memory keeps artifacts and their TTL in Valkey; its vectors default to Qdrant, with explicit PostgreSQL shadow and PostgreSQL-only modes. The semantic page index is a separate projection with its own Qdrant/pgvector modes and backfill. PostgreSQL does not replace Valkey artifacts, and enabling one pgvector mode does not migrate the other index. See [ADR-0071](adr/0071-use-pgvector-for-research-memory-with-reversible-rollback.md) and the [storage migration runbook](runbooks/research-memory-pgvector.md). Crawl uses a breadth-first engine with sitemap discovery, path filters, concurrency, cache controls, robots/politeness handling, canonical/content deduplication, and SSE progress.

## Durable research and retained evidence

The separate `/experimental/research/v1` API uses
`agent/experimental/live_runner.py`. With all four research flags enabled,
schema 16 available, and the development fixture flag disabled, it plans bounded
queries, acquires sources through the configured search and scraper clients,
and uses the configured model to construct and check research outputs.
Valkey retains admission, ownership, external-call receipts and callback state;
PostgreSQL retains exact sources, knowledge and report artifacts. Completed
receipts can be reused after interruption. A dispatched call without a retained
response is reported as `outcome_unknown` instead of being silently repeated.
See [ADR-0070](adr/0070-execute-live-durable-research.md) and the
[durable research guide](guides/durable-research.md) for budgets, time semantics,
publication fencing and callback limits.

Sessions can link to selected retained research sources or attach documents
parsed by `parse-svc`. Questions resolve those selected bytes and return
retrievable citations. Links are checked again when used; deleted, expired or
changed source records are not silently replaced. An explicit follow-up starts
a separate investigation; previewing one does not run research. These paths
share the API through CLI and MCP clients.

## Pagewise PDF extraction target

[ADR-0079](adr/0079-extract-pdf-evidence-page-by-page.md) establishes the next parse
architecture before implementation: native text or local Tesseract OCR selected per
page, parse-owned durable page checkpoints on a single-host volume, one shared OCR
admission lane, and explicit partial/interrupted coverage. The agent forwards authenticated scope through the existing synchronous parse API;
parse-svc owns source bytes, execution and ordered page receipts. Re-submission reuses
committed pages; this is not a new background job API. This does not change the generic legacy
job recovery or research ledger contracts above. See the [interface and failure
contract](specs/pagewise-pdf-extraction.md) and [rollout runbook](runbooks/pagewise-pdf-extraction.md).
These are target contracts until the implementation and production verification
are recorded; the current synchronous parse route alone is not resumable.

## Database upgrades

[ADR-0087](adr/0087-automatic-additive-migrations.md) requires every persistent
schema change to include a versioned upgrade and read-only verification path.
The agent uses `experimental/migration_runner.py` at startup for registered
additions. Offline evidence v1 is the first step. See the
[upgrade and rollback guide](guides/offline-evidence.md#upgrading-an-existing-installation).

## Output destinations

[ADR-0085](adr/0085-add-opt-in-output-destination-adapters.md) proposes an opt-in
dispatcher for published syntheses and extracted pages. Its diagram shows the
handoff from scheduled research or direct collection to a LightRAG adapter.
The [output destination specification](specs/output-destinations.spec.md)
defines the proposed routing and delivery behavior.

[Offline evidence](guides/offline-evidence.md) uses an independent private
destination in the same output configuration. Opt-in HTML capture stores bytes
in the schema 16 offline extension and a reference in the acquisition receipt.
A leased Valkey job builds a deterministic ZIP on a private volume. PostgreSQL
tracks generation, publication and the current research lifetime. Each download
checks scope, retention and file integrity. The API, CLI and MCP use the same
export record. The text queue never transports archives. See
[ADR-0086](adr/0086-package-retained-evidence-offline.md) for the tradeoffs.

## Scraping pipeline

```mermaid
flowchart LR
    url["URL"] --> adapter{"Adapter match?"}
    adapter -->|yes| specialized["Specialized adapter chain"]
    specialized --> accepted{"Quality acceptable?"}
    adapter -->|no| cache["Cache and politeness"]
    accepted -->|no/failure| cache
    cache --> tier1["Tier 1: llms.txt"] --> tier2["Tier 2: text/markdown negotiation"] --> tier3["Tier 3: Playwright / browser service"]
    tier3 --> shield["Optional FlareSolverr / recovery"]
    shield --> quality["Quality gates + metadata"]
    accepted -->|yes| quality
    quality --> result["Markdown, formats, quality, metadata"]
```

Adapters cover publishing and media, source code and GitHub social content, recruitment, commerce, public-domain books, and security/threat intelligence. They are registered in-process and use per-adapter fallback chains; the generic pipeline remains the final fallback.

## Semantic retrieval

`semantic-svc` loads its embedding model during application lifespan and exposes embedding, reranking, index, migration, retention, and search routers. The page index uses the configured `VECTOR_STORE_MODE`; it does not always require Qdrant. `GET /ready` gates readiness on the active serving store. In `pgvector` mode it also reports Qdrant's rollback-copy readiness, while `pgvector_only` makes no Qdrant probes or writes. Compose uses `/ready` for routing readiness. `agent-svc` treats indexing as best effort, so a semantic-service outage does not fail a scrape or crawl request.

### Storage modes

The two vector indexes are configured and migrated independently. In
particular, `pgvector` has different Qdrant dependencies in the two services:

| Index and setting | Mode | Serving store | Write path / Qdrant dependency |
|---|---|---|---|
| Semantic pages: `VECTOR_STORE_MODE` | `qdrant` (default) | Qdrant | Qdrant |
| Semantic pages: `VECTOR_STORE_MODE` | `shadow_pgvector` | Qdrant | Qdrant plus a PostgreSQL shadow projection |
| Semantic pages: `VECTOR_STORE_MODE` | `pgvector` | PostgreSQL | PostgreSQL plus Qdrant writes for rollback; Qdrant is still contacted |
| Semantic pages: `VECTOR_STORE_MODE` | `pgvector_only` | PostgreSQL | PostgreSQL only; no Qdrant probes or writes |
| Research memory: `RESEARCH_MEMORY_VECTOR_MODE` | `qdrant` (default) | Qdrant | Qdrant |
| Research memory: `RESEARCH_MEMORY_VECTOR_MODE` | `shadow_pgvector` | Qdrant | Qdrant plus a PostgreSQL shadow projection |
| Research memory: `RESEARCH_MEMORY_VECTOR_MODE` | `pgvector` | PostgreSQL | PostgreSQL only; no Qdrant access |

These are vector projections, not the full research artifacts. Research-memory
artifact JSON and TTL remain in Valkey in every mode. Durable research sources,
knowledge and reports have their own PostgreSQL storage contract.

### PostgreSQL-only vector topology

After each index's backfill and parity checks, the combination below removes
Qdrant from both vector paths. It describes an explicitly configured topology,
not an assertion that an existing deployment has completed its migration.

```mermaid
flowchart LR
    agent["agent-svc\nRESEARCH_MEMORY_VECTOR_MODE=pgvector"]
    semantic["semantic-svc\nVECTOR_STORE_MODE=pgvector_only"]
    valkey[("Valkey\njobs, sessions, cache\nresearch-memory artifacts and TTL")]
    postgres[("PostgreSQL + pgvector")]
    agent <-->|artifact storage| valkey
    agent -->|embeddings and page retrieval| semantic
    agent <-->|research-memory vector projection| postgres
    semantic <-->|semantic page projection| postgres
    agent <-->|durable research sources and reports| postgres
```

Use the `pgvector-only` Compose profile to enable PostgreSQL and `semantic-svc`
without enabling Qdrant. Profiles select services; they do **not** change either
mode setting. The `indexing` and `durable-research` profiles still enable Qdrant
for compatibility and rollback-copy modes. The PostgreSQL-only profile does
not stop an already running Qdrant container or delete its data.

Check the effective service settings and readiness, and retain a verified
migration receipt before describing a deployment as migrated. Follow
[ADR-0071](adr/0071-use-pgvector-for-research-memory-with-reversible-rollback.md)
and the [storage migration runbook](runbooks/research-memory-pgvector.md) for
separate backfills, parity verification and reverse-copy rollback. Selecting
one PostgreSQL mode does not migrate the other index or authorize deleting
Qdrant data.

## Performance telemetry

Stage-level latency and capacity signals are recorded with bounded labels and exported as `groktocrawl_*` metrics (see [ADR-0048](adr/0048-stage-level-telemetry.md) and `docs/observability.md`). Research stages, cache lookups, browser semaphore saturation, scrape-tier/adapter outcomes, active-work/cancellation counts, and streaming time-to-first-event/token are all observable per service. `benchmarks/run_benchmarks.py` reproduces p50/p95 across cold/warm/lightweight/browser fixtures and writes a portable, checked-in baseline artifact — the evidence gate for future browser-process-reuse and adapter-investment decisions.

## Operational boundaries

- Valkey is the shared state boundary for jobs, monitor/session data, caches, research execution receipts and callback delivery.
- PostgreSQL is the authority for durable research sources, knowledge and reports. Its vector projections are separate from that retained-evidence contract.
- The configured vector stores own the two vector projections. Qdrant remains the compatibility default and a supported migration/rollback store, but is not a runtime dependency when research memory uses `pgvector` and semantic pages use `pgvector_only`. The indexes have separate schemas, modes, and backfills as documented in ADR-0071.
- SlopSearX and the configured LLM are external capabilities; their availability is surfaced through health checks and request failures/degradation.
- `portal-svc` and `mcp-svc` are thin clients of the public agent API; they do not own duplicate business logic.
- `ofelia` triggers scheduled monitor execution through the agent service.

## Decisions

Accepted decisions describe the architecture currently relied upon; proposed ADRs describe possible future work and are not implementation commitments. See the [ADR index](adr/README.md), especially accepted ADRs for adapters, webhooks, observability, crawl, settings, lifecycle management, and SlopSearX migration.

## Crawl audit design

[ADR-0088](adr/0088-retain-crawl-observations.md) and
[ADR-0089](adr/0089-render-versioned-crawl-audits.md) describe the
[whole-crawl reporting contract](specs/crawl-audit.spec.md).

```mermaid
sequenceDiagram
    participant Client
    participant Agent
    participant Crawler
    participant Valkey
    Client->>Agent: Submit crawl with optional capture
    Agent->>Crawler: Existing leased crawl worker
    Crawler->>Crawler: Observe before deduplication and filtering
    Crawler->>Valkey: Complete job with optional observations
    Client->>Agent: Request audit by ID and format
    Agent->>Valkey: Check parent and read all retained evidence
    alt Expired, unfinished or capacity unavailable
        Agent-->>Client: Typed error
    else Observations or historical page summaries
        Agent->>Agent: Analyze once and render selected format
        Agent-->>Client: Stream complete report with explicit coverage
    end
```
