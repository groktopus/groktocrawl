# Automate reviewed additive database migrations

- Status: accepted
- Date: 2026-12-17
- Deciders: GroktoCrawl maintainers

## Context

PostgreSQL initialization scripts populate an empty volume. Existing volumes survive
image updates and skip those scripts. The optional offline evidence extension
introduced a second manual installation path. A routine upgrade can therefore
leave an enabled feature unusable. Some operators manage their own databases
and require exclusive control over schema changes.

## Decision drivers

Preserve existing data and running clients, respect administrative boundaries,
support concurrent replicas and keep unrelated features available. Make the
upgrade path discoverable to every contributor and coding agent.

## Considered options

- Manual SQL for every upgrade leaves existing volumes behind.
- Replaying initialization scripts risks applying unrelated changes and breaks
  deployments that deliberately disable an optional component.
- A versioned startup runner can verify the target, serialize writers and
  isolate failures within each service that owns a database.

## Decision outcome

Choose the startup runner. **Every new persistent database schema change must
follow this contract.** Each service owns its migrations. Reuse the shared
agent runner for agent PostgreSQL components. Other services must implement
equivalent safeguards for their storage engine. Document exceptions in a
superseding or explicitly scoped ADR before merging them.

1. Register an ordered, image-bundled step with its owning component, supported
   source versions, target version and verification contract. Preserve released
   steps. Cover both empty and populated volumes. Never discover executable
   migrations by scanning a directory at startup.
2. Automate only bounded, backward-compatible, transactional additions. Require
   a separate operator procedure for destructive changes, long backfills,
   engine upgrades, incompatible rewrites and privilege changes.
3. Default bundled storage to auto for enabled components. External storage
   defaults to verify unless explicitly authorized. Verify performs no writes.
   Skip disabled components without opening migration connections. Never infer
   authority from a hostname or enable features by migrating.
4. Verify before dependent work. Serialize writers in the database, reread
   state under lock and commit schema and version together after validation.
   Reject unknown, newer or partially installed state. Reconcile uncertain
   commits by reading committed state. Bound waits and retries. Keep DDL out
   of request handlers, imports, probes and job execution.
5. Expose sanitized readiness and remediation. Block affected work until
   ready, including queued work. Respect existing claim and retention rules.
   A failed optional component must leave unrelated services usable.
6. Document backup, manual verification, upgrade, mixed-version operation and
   rollback. Roll back application code while retaining compatible additions.
   Never automatically downgrade a database.

## Consequences

Each schema PR needs isolated tests for upgrade with retained data, repeat
startup, concurrent writers, verification without DDL, interruption, drift and
rollback compatibility. Feature-gated changes also need a disabled-path test.
Reviewers must check this evidence before merge. Existing schemas remain at
their current versions until a reviewed path is registered. This decision
does not authorize a live deployment or retrospective schema rewrite.

## Links

- [Research substrate](0069-adopt-bounded-research-substrate.md)
- [Job recovery](0072-valkey-leased-legacy-job-recovery.md)
- [Offline evidence](0086-package-retained-evidence-offline.md)
- [First implementation plan](../plans/automatic-migrations.md)
