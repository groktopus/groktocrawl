# Render crawl audits from a single versioned model

- Status: proposed
- Date: 2026-12-17
- Deciders: GroktoCrawl maintainers

## Context

Operators and CI need comparable results from the same evidence. Different
renderers or clients calculating their own findings would drift.

## Decision drivers

Determinism, machine validation, safe readable output, bounded synchronous
work and independent delivery choices.

## Considered options

Client analysis duplicates policy. A new asynchronous reporting service needs
leases and a second lifecycle. Persisting rendered copies complicates expiry.
A pure, bounded on-demand calculation reuses the existing API process.

## Decision outcome

Choose on-demand analysis in the agent. Validate one strict typed model, derive
its JSON Schema and render Markdown with YAML front matter or JSON. Use stable
identifiers and source evidence. Versions cover semantics as well as fields.
Keep format separate from destination. A read has no outbound delivery effects.
Serve clients through one authenticated route with bounded retrieval.

## Consequences

Each read recomputes the report. Limit concurrent work, stream complete documents,
and keep blocking storage and analysis off the event loop. Fail explicitly
when resources are unavailable. Never sample the observed graph to fit
a response buffer. No silent truncation
or inference of success from missing observations.

## Links

[Observation ownership](0088-retain-crawl-observations.md) ·
[Routing precedent](0085-add-opt-in-output-destination-adapters.md) ·
[Specification](../specs/crawl-audit.spec.md)
