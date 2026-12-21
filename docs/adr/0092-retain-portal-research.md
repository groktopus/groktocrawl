# Deliver retained research through one portal

- Status: proposed
- Date: 2026-12-18
- Revised: 2026-12-21 for the [1.2.2 correction](../plans/release-1.2.2.md)
- Deciders: GroktoCrawl maintainers
- Tracking: [#854](https://github.com/groktopus/groktocrawl/issues/854) and [#783](https://github.com/groktopus/groktocrawl/issues/783)

## Context

Version 1.2.1 advertised saved research actions while the default home still
streamed transient v2 answers. A switch selected a separate interface. Users
could upgrade successfully and see none of the saved actions. The durable research
service already has the persisted execution, ownership, replay, and artifact
primitives needed to let a user return to the exact answer. The durable deep
policy and the fast Ask pipeline have different costs and provenance.

## Decision

**Requested features ship enabled by default.** A feature request includes
implementation, integration, upgrade support and delivery through the normal
user workflow. This applies to every GroktoCrawl release, beginning with the
portal correction in 1.2.2.

Maintain one portal, extending [ADR-0021](0021-web-portal.md). One home,
result renderer, action set and browser test suite serve every deployment.
Ask and Deep are execution profiles. Available capabilities change what a
control can do, never which portal a user gets. Remove the home selector and
duplicate implementation. Keep existing API clients and links working.

Apply [ADR-0069](0069-adopt-bounded-research-substrate.md) to fresh installs
and upgrades. Standard Compose supplies durable research, private storage and
owner isolation by default. An upgrade must never silently share personal
history or require a list of rollout switches. Explain unavailable actions in
place and expose remediation in diagnostics. Preserve usable functions during
partial outages. Never silently resubmit a request or relax source constraints.

Use the existing durable research authority for portal-owned runs. Admit
Ask under a distinct, versioned execution policy that uses the bounded Ask
discovery, acquisition and citation-checked synthesis. Keep the existing
durable Deep policy and omitted-profile admission contract. Route portal
history and offline export to the owned retained publication. Reuse the same
canonical Copy Markdown in the UI and ZIP; retain it at publication so updates
to formatting cannot rewrite history. Keep legacy v2 clients compatible.

For [#887](https://github.com/groktopus/groktocrawl/issues/887), new
`durable-ask/2` admissions may continue after a missing source receipt.
The owner records a fenced exclusion alongside the unresolved intent.
Dependent work uses only confirmed receipts. A missing search or model
receipt still fails the run. Never repeat an ambiguous operation. Preserve
the original failure rules for earlier admissions. See the
[execution policy](../experiments/portal-quick-ask-policy.md) for the
fallback cutoff and coverage reporting.

A portal service credential identifies the application at the retained API.
The bundled portal establishes private browser owners through server-issued
credentials with a 90-day lifetime and server-side revocation. A configured
authenticating proxy continues to select a stable owner from its existing
subject. Failed proxy authentication closes access to that request. Browser,
proxy and caller-key owners use distinct scopes. Existing caller-key clients
continue to use their existing scopes. Store changes follow
[ADR-0087](0087-automatic-additive-migrations.md).
The authorization and publication boundaries in
[ADR-0069](0069-adopt-bounded-research-substrate.md),
[ADR-0070](0070-execute-live-durable-research.md) and
[ADR-0073](0073-publish-source-bounded-research.md) continue to apply.

## Alternatives considered

Persisting browser prompts cannot reopen a saved result. Wrapping the v2
streams in an automatic retry worker would hide ambiguous provider dispatch
and leave no precise publication point. Running every question under Deep
would impose planning and review cost on Ask. Preserve the v2 API for existing clients. Fix qualification failures in the
single portal.

## Consequences

The [implementation contract](../plans/portal-retained-research-contracts.md)
specifies compatibility, source controls, owner enforcement and result
lifetime. Verify Ask and Deep with [targeted release checks](../experiments/portal-retained-research.md).
Use deterministic regression tests for release decisions. Never require a
large live benchmark for delivery or research changes. Any live investigation
must follow the shared small budget and stop rules.
A failed gate keeps the feature open and blocks the planned release. Rehearse recovery using
compatible workers and prior images. Maintaining a second portal for rollback
would duplicate UI fixes and leave the default user journey untested.

## Release policy

- Start with the requested outcomes. For each one, record the user action,
  expected result and acceptance test before implementation. Verify the
  release candidate on a fresh standard install and a populated upgrade
  without rollout overrides. Track the request through publication and
  verification of the released artifacts. Only then mark it delivered.
- Implement features directly in the standard product. Do not introduce a
  release flag, parallel interface or opt-in rollout unless the requester
  explicitly asks for or approves that exception. Record the approval,
  owner, expiry, removal issue and rollback test. Remove temporary switches
  before general release. Fail release checks on expired or unowned switches.
- If a check fails, fix the defect and rerun the check. Keep the request open.
  Only the requester can approve deferring, narrowing or reclassifying the
  requested behavior as experimental. Record that decision on the request.
  Editing release notes cannot change scope or satisfy a delivery requirement.
- Enforce permissions, private storage and explicit operator restrictions.
  Supply safe defaults for bundled dependencies. Explain any unavoidable
  external prerequisite at the point of use. Test operational stops separately
  and preserve authorized reads where safe.
- The [1.2.2 plan](../plans/release-1.2.2.md) defines the first acceptance
  matrix. Future releases extend it for every requested outcome.
