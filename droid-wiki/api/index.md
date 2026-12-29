# API reference

The public HTTP API is implemented by the FastAPI application in `agent-svc/agent/app.py`; routers are assembled in `agent-svc/agent/routes/__init__.py`. The route inventory is checked against source by `docs/reference/public-surface.md` and `scripts/check-docs-surface.py`. Use `/openapi.json` on a running deployment for request and response schemas.

## Route groups

| Capability | Routes |
|---|---|
| Scraping and crawl | `POST /v2/scrape`, `POST /v2/batch/scrape`, `GET/DELETE /v2/batch/scrape/{job_id}`, `POST /v2/crawl`, `GET/DELETE /v2/crawl/{job_id}`, crawl active/errors/audit/stream and params-preview routes, `POST /v2/map`, llms.txt generation routes |
| Search and research | `POST /v2/search`, `POST /v1/search`, `POST /v2/agent`, agent status/cancel, `POST /v2/answer`, plan and follow-up routes, citations and enrichment |
| Extraction | `/v2/extract`, `/v2/parse` and parse upload routes, `/v2/find-similar` |
| Stateful capabilities | Browser, monitors, sessions and documents, memory and research-memory routes |
| Durable research | `/experimental/research/v1` capabilities, runs, events, artifacts, evidence, workspace, attachments and exports |

The full method/path inventory, including all subroutes, is in `docs/reference/public-surface.md`. Its route groups correspond to routers under `agent-svc/agent/routes/`. Pydantic request and response models are in `agent-svc/agent/models.py` and route modules.

## Authentication and errors

When `API_KEY` is configured, send `Authorization: Bearer <key>` or `X-API-Key: <key>`. Basic `/health` is intentionally reachable without a key; authenticated probes include more diagnostics. `/metrics` is protected when API key auth is active. Authentication and response behavior are implemented in `agent-svc/agent/auth.py` and `agent-svc/agent/app.py`.

Errors follow the common `success: false`, `error`, `error_code` shape, with optional structured details. Rate limits may include `Retry-After` and retry metadata. See the OpenAPI document from the running deployment for exact schemas.

## Jobs and streams

Async job families include crawl, agent, extract, batch scrape, llms.txt and plan execution. Create responses provide IDs for status polling. Streaming is supported by selected agent, answer, and crawl operations. Claimed jobs are not automatically replayed after uncertain interruption; lease expiry yields `OUTCOME_UNKNOWN`. Webhook delivery is at-least-once, so receivers deduplicate by `webhookId`. See [Background design decisions](../background/design-decisions.md).

## Search options

`POST /v2/search` supports `query`, `limit`, `search_type` (`fast` or `rich`), retrieval modes, sources, categories, optional JSON schema and synthesis prompt. Search behavior is covered in `agent-svc/agent/routes/search.py` and [search architecture](../features/search-pipeline.md).

## Related pages

- [Deployment](../deployment.md)
- [Security](../security.md)
- [Configuration reference](../reference/configuration.md)
- [Monitoring](../how-to-monitor/index.md)
