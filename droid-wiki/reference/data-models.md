# Data models

Public request and response schemas are Pydantic models in `agent-svc/agent/models.py`; route-specific models are also defined in the corresponding `agent-svc/agent/routes/` modules. The running FastAPI app publishes OpenAPI at `/openapi.json`, which is the canonical complete schema for a deployed revision.

## API and job records

Shared models include scrape options and normalized API error responses. Async job state is stored by `agent-svc/agent/store.py`; it includes lifecycle status, progress, result/error information and internal execution ownership metadata. The internal lease marker is not part of the public API contract. Webhook delivery records live in the Valkey outbox and carry stable event IDs.

## Research records

Durable research schemas, migrations and operation receipts are owned by `agent-svc/agent/experimental/` and the associated PostgreSQL migrations. Research-memory artifact metadata lives in Valkey while vectors are managed by the configured vector backend. Do not infer table shapes from API names; use the migration and owning model files.

## Configuration and inventory

`docs/reference/public-surface.md` provides the checked route and Compose service inventories. [API reference](../api/index.md) summarizes route families, while [Background design decisions](../background/design-decisions.md) explains durability distinctions.
