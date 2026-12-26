# semantic-svc

Active contributors: Magnus Hedemark

## Purpose

`semantic-svc` provides embedding, cross-encoder reranking and page-index operations. `semantic-svc/app.py` exposes the service API; `semantic-svc/inference.py` manages model execution, while `semantic-svc/router_index.py` and `semantic-svc/router_search.py` contain index and retrieval paths. Qdrant is the default page-vector backend; explicit pgvector shadow/only modes are separate, configured operating choices.

## Index and inference

Embedding and reranking requests are handled by model inference components; page indexing stores URL/content metadata and vectors for later semantic retrieval. The service has retention/access logic and model migration support, including named-vector coexistence and explicit migration controls. See [Research memory and vector stores](../features/research-memory-vectors.md) for the distinction between the page index and research-memory vectors.

| Source | Responsibility |
|---|---|
| `semantic-svc/app.py` | FastAPI service, API composition and service authentication |
| `semantic-svc/inference.py` | Model loading and bounded inference |
| `semantic-svc/models.py` | Request/response models |
| `semantic-svc/router_index.py` | Index lifecycle, retention and migration routes |
| `semantic-svc/router_search.py` | Semantic query and rerank routes |
| `semantic-svc/retention.py` | Retention policy implementation |
| `semantic-svc/shadow_pgvector.py`, `semantic-svc/router_migration.py` | Explicit shadow/migration support |
| `agent-svc/agent/semantic_client.py` | Agent-side transport client |

## Integration

The agent's `SemanticClient` uses this service for indexing and semantic retrieval; indexing can be best-effort and should not be confused with the primary scrape result. Qdrant deployment and explicit PostgreSQL mode are operationally distinct. Consult [Vector indexing](../features/research-memory-vectors.md) and the project’s pgvector runbook before changing backend modes.
