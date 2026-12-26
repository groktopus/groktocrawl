# Dependencies

The deployment combines Python services with storage engines and external model/search providers. Compose service names, profiles and image declarations are in `docker-compose.yml`; Python package dependencies are declared in each service's project metadata and lock files. Dependency updates are reviewed through the repository's CI and dependency triage process.

## Runtime dependencies

| Dependency | Role | Configuration or service |
|---|---|---|
| Valkey | Jobs, sessions, cache, coordination and outbox state | `valkey` Compose service; `VALKEY_URL` |
| PostgreSQL with pgvector | Durable research authority and optional vector projections | `research-postgres`; `DURABLE_RESEARCH_POSTGRES_DSN` |
| Qdrant | Default semantic page index and research-memory vector store | Optional `indexing` profile; `QDRANT_URL` |
| SlopSearX | Search provider interface | `slopsearx`; `SEARXNG_URL`, external engine keys |
| LLM provider | Research, extraction and recovery model calls | `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` |
| Browser and capture services | Isolated rendering and controlled source egress | `browser-svc`, renderer and capture egress services |

Other service containers include agent, scraper, semantic, parser, portal, MCP and fixture services; full current enumeration is in `docs/reference/public-surface.md`. External APIs and model endpoints can incur cost and have their own availability and retention policies. See [Deployment](../deployment.md).
