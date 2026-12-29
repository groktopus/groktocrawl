# Research memory and vector stores

Active contributors: Magnus Hedemark

## Keep the two vector features distinct

The codebase has both a semantic page index and research-memory retrieval. The page index lives in semantic-svc and typically uses Qdrant for scraped-page vectors. Research memory stores research artifacts in Valkey and uses a vector projection for similarity lookup. Their collections, payloads, ownership and backend settings are not interchangeable.

## Semantic page index

`semantic-svc/app.py`, `semantic-svc/router_index.py` and `semantic-svc/router_search.py` expose embedding, reranking, indexing, retention and search behavior. `agent-svc/agent/semantic_client.py` calls the service. Qdrant is the default. The optional `VECTOR_STORE_MODE=pgvector_only` is a page-index mode and means that this service does not require Qdrant at runtime. Model migration uses named vectors and explicit backfill/dual-write/cutover behavior; operators should use the service's migration controls.

## Research memory

`agent-svc/agent/research_memory.py` stores bounded artifacts in Valkey and searches similar queries through vector support. By default, Qdrant collection `research_memory` is authoritative, with semantic-svc supplying embeddings. Explicit `RESEARCH_MEMORY_VECTOR_MODE=shadow_pgvector` mirrors vectors while Qdrant remains authoritative; `pgvector` mode reads and writes the PostgreSQL projection without contacting Qdrant. These settings are separate from the semantic page index's `VECTOR_STORE_MODE`.

| Source | Concern |
|---|---|
| `agent-svc/agent/research_memory.py` | Memory artifact storage, lookup and lifecycle |
| `agent-svc/agent/research_memory_pgvector.py` | PostgreSQL vector projection/store |
| `agent-svc/agent/research_memory_migration.py` | Explicit migration and verification commands |
| `agent-svc/agent/routes/research_memory.py` | Memory API operations |
| `semantic-svc/router_index.py` | Page index lifecycle |
| `semantic-svc/router_search.py` | Semantic query operations |
| `semantic-svc/shadow_pgvector.py`, `semantic-svc/router_migration.py` | Page-index shadow/migration paths |
| `docs/runbooks/research-memory-pgvector.md` | Research-memory backfill, parity and rollback procedure |

Do not select PostgreSQL backends solely because code or environment variables exist. Follow the runbook's backfill, parity and rollback procedure. For query-time behavior see [Search and grounded answers](search-answer.md); for the owning process see [Semantic service](../services/semantic-svc.md).
