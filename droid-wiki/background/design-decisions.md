# Background design decisions

GroktoCrawl's operational contracts are captured in accepted ADRs. This page highlights decisions that affect integrations and operators; the ADR index at `docs/adr/README.md` distinguishes accepted, proposed and superseded records.

## Separate service boundaries

The agent API coordinates scraping, search and optional semantic work. Internal service ports and credentials are not public API. Scraping uses a multi-stage pipeline with adapters, content gates and guarded egress; browser rendering is isolated. See `docs/adr/0010-five-tier-scraper-with-llm-recovery.md`, `docs/adr/0020-proxy-support-with-guardrails.md`, `docs/adr/0080-recycle-quarantined-browser-containers.md` and `docs/adr/0082-bound-embedded-browser-lifecycle.md`.

## Honest recovery for legacy jobs

Legacy async jobs still execute in the API process. Valkey leases permit recovery only for jobs still queued and never claimed. Claimed jobs are not replayed after a crash because external calls may have succeeded; expiry yields `OUTCOME_UNKNOWN`. Terminal webhook intents are durable and retried at least once with stable IDs. This is not exactly-once execution or general resumability. See `docs/adr/0072-valkey-leased-legacy-job-recovery.md` and `docs/runbooks/interrupted-jobs.md`.

## Durable live research

The `/experimental/research/v1` path persists operation intents and receipts, uses fencing for ownership and atomically publishes report sets in PostgreSQL. Ambiguous external dispatch is not automatically retried. This contract is separate from legacy jobs. See `docs/adr/0070-execute-live-durable-research.md` and `docs/guides/durable-research.md`.

## Schema ownership and migrations

Persistent schema updates must be versioned, additive and owned by their service. Verification-only mode does not perform DDL; migrations serialize writers and never automatically downgrade. Initialization SQL by itself does not upgrade populated volumes. Read `docs/adr/0087-automatic-additive-migrations.md` before schema changes.

## Optional index modes

Qdrant remains the default in existing vector paths unless an operator explicitly performs the documented backfill, parity and cutover. Semantic page-index and research-memory vector modes are separate switches. A mode flag alone does not establish migration readiness. Refer to `docs/adr/0069-adopt-bounded-research-substrate.md`, `docs/adr/0071-use-pgvector-for-research-memory-with-reversible-rollback.md` and their runbooks.

## Related pages

- [API reference](../api/index.md) describes job and retry behavior.
- [Deployment](../deployment.md) covers storage preservation and upgrade procedure.
- [Security](../security.md) describes URL validation and internal credentials.
