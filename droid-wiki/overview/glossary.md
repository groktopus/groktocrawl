# Glossary

This glossary defines the service and data terms used in the GroktoCrawl wiki. For behavior and ownership, follow the linked architecture and decision documents rather than treating a term as a deployment guarantee.

| Term | Meaning |
|---|---|
| Agent service | `agent-svc`, the public FastAPI API and coordinator for requests, jobs, and service clients. |
| Adapter | Site-specific acquisition or extraction logic called before the generic scraper path; see `scraper-svc/scraper/adapters/` and `docs/adr/0001-adapter-registry-pre-pipeline-hook.md`. |
| Capture egress | Guarded outbound network path used by browser and downloader capture components, implemented by `capture-egress-svc/`. |
| Durable research | The distinct `/experimental/research/v1` execution path that records external-call receipts in Valkey and retains source and report data in PostgreSQL; see `docs/adr/0070-execute-live-durable-research.md`. |
| Firecrawl v2-compatible | The project aims to implement the Firecrawl v2 API surface; compatibility is described in `docs/guides/api.md`, not a claim that every upstream feature behaves identically. |
| Job lease | A time-bounded ownership marker for a worker. It prevents blind replay of claimed work; expiry can surface `OUTCOME_UNKNOWN` under `docs/adr/0072-valkey-leased-legacy-job-recovery.md`. |
| MCP | Model Context Protocol. `mcp-svc/` exposes GroktoCrawl tools through the public agent API; the optional SlopSearX companion is a separate service. |
| pgvector | PostgreSQL vector extension. Semantic page vectors and research-memory vectors use independent settings, schemas, and migration procedures. |
| Research memory | Reusable research artifacts stored in Valkey, with a separately configured vector index for lookup. It is distinct from durable research. |
| Semantic page index | Embedding-backed index used for semantic retrieval; its store is configured with `VECTOR_STORE_MODE` in `semantic-svc/`. |
| SlopSearX | The search backend used by the agent for web discovery; Compose configures it as a separate service. |
| Valkey | Redis-compatible data store used for jobs and other operational state. It also stores research-memory artifacts and durable execution receipts. |
| Webhook ID | Stable identifier for an outbound event across at-least-once retries; receivers should deduplicate it. |
| `OUTCOME_UNKNOWN` | A fail-closed status for work that may have caused external effects but has no safely reusable completion receipt. It does not mean the work definitely failed. |

## Related pages

See the [architecture](architecture.md) page for the service relationships behind these terms.
