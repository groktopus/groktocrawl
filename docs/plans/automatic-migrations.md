# Automatic database migrations

[Issue #839](https://github.com/groktopus/groktocrawl/issues/839) implements
[ADR-0087](../adr/0087-automatic-additive-migrations.md). The first component
is private offline evidence v1 on research core 16. The existing manual
installer remains available. No other database version is upgraded here.

## PR 1 — Adopt the convention

Land the decision, index, contributor and agent instructions and PR checklist.
Check links and ADR structure. Merge through normal review before integrating
the implementation into main. The decision survives completion of this plan.

## PR 2 — Apply the convention to offline evidence

1. Extract a reusable runner and register offline v1. Reuse the manual
   installer transaction and schema lock. Check core, version, table shape
   and constraints. Verify existing installations without DDL privileges.
2. Resolve auto versus verify before Compose substitutes its bundled DSN.
   Require explicit auto for overrides. Skip absent destinations even on
   deployments without PostgreSQL. Reject invalid modes.
3. Run preflight before cleanup and job recovery. Limit attempts to 30 seconds
   and retry transient outages with bounded backoff and shutdown cancellation.
   Keep unrelated work running. Block unauthorized or unverified downloads,
   preservation and export admission. Surface status through health and
   capabilities. Ensure CLI and MCP callers receive actionable failures.
4. Test on isolated PostgreSQL and Valkey. Exercise clean bootstrap, populated
   upgrade, manual v1 adoption, concurrent starts, repeat verification,
   failed transactions, uncertain commits, drift, missing grants and disabled
   deployments. Verify old core reads, queued work, cleanup and rollback.
5. Update environment examples and operator instructions. Back up the volume
   and database together. To roll back, drain affected jobs and revert the
   agent image while retaining additive objects. Keep cleanup running or use
   the documented manual sweep. Never run tests against a live deployment.

## Merge and verification

For each PR use signed-off commits, the repository PR template, a published
review pass, resolved findings and threads, and passing Code Quality Gate
and Runtime Gate on the final head. Merge normally and verify the resulting
tree on main. Close #839 only with the implementation. No deployment is part
of these PRs.
