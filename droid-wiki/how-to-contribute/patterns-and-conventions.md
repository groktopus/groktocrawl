# Patterns and conventions

GroktoCrawl uses typed asynchronous Python services, explicit contracts across service boundaries, and tests for user-visible behavior. This page captures conventions that affect everyday changes; `CONTRIBUTING.md` and `AGENTS.md` remain the full contributor and agent instructions.

## Python and service boundaries

- Use Python 3.12+, type hints, FastAPI for HTTP services, and async I/O for network-bound work. The root `pyproject.toml` configures Ruff for the Python 3.12 target and an 88-character formatter line width.
- Keep each service's runtime dependencies in its own project configuration. Shared code belongs in `common/` only when multiple services need the same behavior.
- Treat internal service authentication separately from public API authentication. Compose provisions service credentials for the scraper and semantic services; do not forward these secrets through public options or logs. See `docs/guides/deployment.md`.
- For errors, raise the owning service's typed exception and let its FastAPI handler produce the public response shape. Do not turn an upstream failure into a success response with an error embedded in the payload. Exception definitions are in `agent-svc/agent/exceptions.py` and `scraper-svc/scraper/exceptions.py`.

## Jobs and side effects

Legacy asynchronous endpoints must persist the request and job state, accept webhook configuration where applicable, and atomically persist terminal webhook intent with the stable event ID. Background work runs in-process under `TaskTracker`; use the job store's fencing and transition helpers rather than dispatching a free-running task. Claimed jobs are not blindly replayed after a crash, and cross-service partial writes do not roll back. Read `docs/adr/0072-valkey-leased-legacy-job-recovery.md` and `docs/runbooks/interrupted-jobs.md` before changing this path.

Durable research has a separate contract. Preserve admission, owner-generation fencing, recorded external-operation receipts, and the rule against silently retrying ambiguous paid dispatches. For changes to this subsystem, read `docs/adr/0070-execute-live-durable-research.md` and test through the public HTTP route with isolated stores as well as interruption boundaries.

## Data and schema changes

Before changing persistent schema, follow `docs/adr/0087-automatic-additive-migrations.md`: register a versioned migration and a read-only verifier with the owning service. Initialization SQL alone does not cover upgrades to populated volumes. Include migration, failure, concurrency, disabled-path, and rollback evidence; keep destructive data work operator-controlled.

Vector stores are not interchangeable by a single flag. `VECTOR_STORE_MODE` controls the semantic page index; `RESEARCH_MEMORY_VECTOR_MODE` controls only research-memory vector projection. Both require separately verified backfills and parity checks before switching a deployment. Follow `docs/runbooks/research-memory-pgvector.md`.

## Public surface and compatibility

When changing an API route, top-level CLI command, Compose service, or `.env.sample` variable, update `docs/reference/public-surface.md` and run:

```bash
python3 scripts/check-docs-surface.py
```

The script compares inventories to source names. It does not verify that behavioral explanations or examples are correct, so test examples against the changed interface. Keep API and CLI changes aligned per `docs/adr/0039-api-cli-surface-ship-together.md`.

Write significant architectural decisions as immutable, sequential ADRs under `docs/adr/`; check the index and status before relying on an older decision. Do not treat proposed ADRs as implemented behavior. Update the relevant guide and changelog when public behavior changes.

## Testing and review

Add or update unit and service contracts for local behavior, plus integration acceptance for user workflows and service boundaries. Never point acceptance tests at production state. Keep fixtures deterministic and isolated from credentials. Follow `CONTRIBUTING.md` for the fast test command and CI workflow boundaries.

Use Conventional Commit messages (`feat:`, `fix:`, `docs:`, and related types). Merges to `main` require the repository's named quality and runtime gates and review policy as documented in `CONTRIBUTING.md` and `docs/adr/0046-enforce-qa-checks-and-review-policy-on-main.md`.

## Related pages

See [Testing](testing.md) for the repository test layers and checks.
