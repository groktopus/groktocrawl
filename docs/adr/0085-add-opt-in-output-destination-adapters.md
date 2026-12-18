# ADR-0085 — Add opt-in output destination adapters

- Status: proposed
- Scope: operator-configured export of GroktoCrawl output
- Decision authority: GroktoCrawl maintainers

## Context and Problem Statement

Self-hosters want scheduled research to build a searchable corpus without a calling agent forwarding each report. A deployment may also want to export extracted pages. GroktoCrawl needs a way to deliver both while keeping destination-specific request formats and credentials out of research and scraping code.

## Decision Drivers

- Operators opt in and choose destinations and content independently.
- Destination downtime cannot stall a scrape, synthesis, or subsequent scheduled run.
- Destination acceptance ends GroktoCrawl's responsibility for a submission.
- A contributor can add a destination without editing producers or dispatch policy.

## Considered Options

| Option | Benefit | Cost |
| --- | --- | --- |
| Submit from each producer | Small first integration | Producers depend on LightRAG's API and availability. Each path needs its own delivery and recovery behavior. |
| In-repository adapters with a shared dispatcher | One place for delivery policy. A destination can ship with the existing deployment. | The team must operate a bounded queue and verify coverage across producers. |
| Standalone export service | Independent deployment and scaling | Adds a service, a network boundary, and an operational dependency for self-hosters. |

## Decision Outcome

Propose a shared dispatcher with a registry of in-repository adapters. LightRAG is the sole production adapter in the first release. Operators configure named instances of an adapter and can set instance-wide defaults once. Scheduled and on-demand workloads inherit those defaults automatically when they omit an explicit selection. Producers publish destination-neutral content. The dispatcher applies operator routing and content preferences, creates independent delivery records, and calls the adapter. The adapter validates its own settings, translates and submits documents, and classifies the result.

```mermaid
flowchart LR
    S[Schedule trigger] --> R[Research execution]
    R --> P[Published synthesis and acquired pages]
    C[Standalone scrape and crawl] --> P
    P --> D[Routing and durable delivery queue]
    O[Operator destination configuration] --> D
    D --> A[LightRAG adapter]
    A --> L[LightRAG ingestion API]
```

## Consequences

GroktoCrawl owns export selection, delivery attempts, and visibility into failed handoffs. LightRAG owns indexing after acceptance. Delivery is independent per destination and resumes from persisted queue records after restart. Submission may repeat after an ambiguous response. Queue saturation is observable and can result in missed export while the primary operation succeeds. Cross-store atomicity and a gap-free archive require a stronger contract than this proposal.

## Confirmation

Planned evidence includes a scheduled briefing, standalone page export, a destination outage followed by queue recovery, and a second test adapter registered without producer or dispatcher edits. The [specification](../specs/output-destinations.spec.md) defines the acceptance cases and records outstanding contract decisions.

## Links

- [ADR-0005 — In-repository scraper adapters](0005-in-repo-adapters-with-entry-point-path-reserved.md)
- [ADR-0070 — Durable research publication](0070-execute-live-durable-research.md)
- [Webhook discovery issue draft](../plans/explore-webhook-destinations.issue.md)
