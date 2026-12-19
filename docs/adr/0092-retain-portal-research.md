# Retain portal research with explicit execution profiles

- Status: proposed
- Date: 2026-12-18
- Deciders: GroktoCrawl maintainers
- Tracking: [#854](https://github.com/groktopus/groktocrawl/issues/854) and [#783](https://github.com/groktopus/groktocrawl/issues/783)

## Context

The portal currently streams transient v2 answers. The durable research
service already has the persisted execution, ownership, replay, and artifact
primitives needed to let a user return to the exact answer. The durable deep
policy and the fast Ask pipeline have different costs and provenance.

## Decision

Use the existing durable research authority for portal-owned runs. Admit
Ask under a distinct, versioned execution policy that uses the bounded Ask
discovery, acquisition and citation-checked synthesis. Keep the existing
durable Deep policy and omitted-profile admission contract. Route portal
history and offline export to the owned retained publication. Reuse the same
canonical Copy Markdown in the UI and ZIP; retain it at publication so updates
to formatting cannot rewrite history. Keep legacy v2 clients compatible.

A portal service credential alone identifies the application. A stable,
authenticated proxy subject selects a separate backend owner scope.
Existing caller-key clients continue to use their existing scopes. Store
changes follow [ADR-0087](0087-automatic-additive-migrations.md).
The authorization and publication boundaries in
[ADR-0069](0069-adopt-bounded-research-substrate.md),
[ADR-0070](0070-execute-live-durable-research.md) and
[ADR-0073](0073-publish-source-bounded-research.md) continue to apply.

## Alternatives considered

Persisting browser prompts cannot reopen a saved result. Wrapping the v2
streams in an automatic retry worker would hide ambiguous provider dispatch
and leave no precise publication point. Running every question under Deep
would impose planning and review cost on Ask. Keep the existing v2 Ask
routing available if the retained path misses qualification.

## Consequences

The [implementation contract](../plans/portal-retained-research-contracts.md)
specifies compatibility, source controls, owner enforcement and result
lifetime. Ship each mode disabled, qualify it independently under the
[frozen protocol](../experiments/portal-retained-research.md), and rehearse
rollback before activation. Private offline downloads require verified
storage and can be switched off independently.
