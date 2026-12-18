# Require a reason for every workload limit

- Status: accepted
- Date: 2026-12-18
- Deciders: GroktoCrawl maintainers
- Scope: project-wide design and review policy for new or changed workload limits

## Context

In v1.2.0, session import accepts 256 one-byte Markdown sources but rejects
257 before synthesis. The recovery script sends the entire snapshot in one
request. A transport constraint therefore determines whether someone can
finish a report. ADR-0090 records the number without establishing why that
many sources exhaust a resource. A single large source can also cost more
than hundreds of small ones.

## Decision drivers

People should be able to finish work they already paid for. Operators need
predictable memory, storage, execution time and provider costs. Clients need
to distinguish a complete result from a partial result or a failed operation.

## Considered options

- Raise the constant or expose it as a setting. Either approach leaves the
  underlying constraint unexplained.
- Remove all limits. Unbounded admission can exhaust shared resources.
- Bound the constrained operation and preserve progress across operations.
  This requires more state but keeps large, valid jobs possible.

## Decision

GroktoCrawl must not impose arbitrary workload caps. For each new or changed
limit, document the resource or invariant protected, its unit and scope
(request, operation, job or deployment), the basis for the threshold and
what happens at the boundary. Cite measurements, a capacity calculation,
an upstream contract, a safety requirement or an explicit user or operator
budget. A count is appropriate when the count itself matters or evidence
shows it reliably bounds the cost. A convenient round number is insufficient.

Keep batch sizes separate from total job limits. Where work is divisible,
use pagination, streaming, batching or checkpoints to continue within the
budget. Preserve source identity, ordering where significant, and coverage.
Never silently truncate or present partial work as complete. When safe
continuation is impossible, identify the constraint, explain what was
retained and give an actionable recovery path. Preserve authorization,
retention, cancellation and explicit consent for uncertain paid retries.

This supersedes only the unexplained 256-source ceiling as a design
requirement in [ADR-0090](0090-resumable-chunked-session-synthesis.md).
Its other proposals retain their prior status. Review existing limits when
changing the affected path. Keep current protections until a safe replacement
is verified.

## Consequences

Reviewers should require evidence at, below and above the boundary, including
many small items and a few large ones. For resumable work, test interruption,
duplicates and complete coverage across batches. Account for metadata and
downstream limits such as the outline prompt, even if the input bodies fit.

This decision changes review policy only. The v1.2.0 import validator and
single-request recovery script remain unchanged. The runtime correction
and its acceptance tests are tracked separately.

## Links

- [Bug #850 and reproduction](https://github.com/groktopus/groktocrawl/issues/850)
- [Released import validator](https://github.com/groktopus/groktocrawl/blob/v1.2.0/agent-svc/agent/models.py#L1538-L1552)
- [Session recovery guide](../guides/api.md)
