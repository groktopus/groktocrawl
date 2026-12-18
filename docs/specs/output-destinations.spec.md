# Specification — LightRAG output destination

## Status

Implementation candidate 0.2.0. Decision owner is the GroktoCrawl maintainers. See [proposed ADR-0085](../adr/0085-add-opt-in-output-destination-adapters.md) and [implementation verification](../verification/output-destinations.md).

## Problem Statement

Self-hosters need scheduled reports and their source pages to reach their own knowledge base automatically. They also need a reusable extension point for future destinations.

## Success Criteria

An operator can enable LightRAG once and have eligible results sent automatically. A daily research briefing exports every completed report to the configured destination without a forwarding agent or a destination choice on each run. The demonstration covers optional source documents and recovery from a destination outage.

## Scope

### In Scope

- An opt-in registry, named LightRAG instances, independent synthesis and source switches, and a shared background dispatcher.
- A scheduled, synthesis-capable run and an on-demand run using the same publication path. Operators configure instance-wide defaults once. Supported producers automatically export eligible finalized syntheses and successfully extracted pages to those destinations, subject to the destination's content switches and the deployment's authorization rules.
- Operator setup documentation, an entry-point coverage matrix, and a contributor example using a test adapter.

### Out of Scope

- Other production adapters, changes to webhook behavior, and webhook migration. See the [webhook discovery issue draft](../plans/explore-webhook-destinations.issue.md).
- Post-acceptance indexing status, historical backfill, and downstream deletion synchronization.
- A new scheduler service or changes to existing monitor schedules. The built-in monitor scheduler currently dispatches scrape and search checks. [Monitor implementation](https://github.com/groktopus/groktocrawl/blob/41590db4b0cc6f42c4fd2c8313c571830f3bdba2/agent-svc/agent/monitor.py#L287-L343)

## User Stories

- **US-001** As a self-hoster, I can opt in to named destinations and choose which documents each receives.
- **US-002** As a research operator, I can route a recurring briefing and its optional evidence without a delivery failure repeating or blocking research.
- **US-003** As a contributor, I can add a destination at the adapter boundary and test its behavior.

## Acceptance Criteria

| ID | Story | Pass condition |
| --- | --- | --- |
| AC-001 | US-001 | With absent or empty destination configuration, an end-to-end scrape and research run succeed with zero output queue writes and zero destination requests. |
| AC-002 | US-001 | Validation rejects duplicate names, unknown adapter types or default names, missing or empty credentials, invalid URLs, and a destination with both switches disabled. Diagnostics identify the setting without exposing its secret. |
| AC-003 | US-001 | Given two named instances with different content settings, a run routed to both sends only the selected kinds to each. An explicit selection replaces defaults, an explicit empty selection disables routing for that workload, and an omitted selection uses the configured defaults. |
| AC-004 | US-002 | After the operator configures a default destination once, two successive scheduled runs with omitted destination selection each send their own final report with citations, schedule name, run ID, and timestamp. With both switches enabled, successful underlying pages arrive as separate documents with source URLs. With sources disabled, the receiver gets zero page documents for that destination. |
| AC-005 | US-001 | A verification matrix exercises the producer paths for standalone scrape, crawl, legacy agent and answer including SSE where supported, and durable research. Configured defaults receive their successful page extractions or published syntheses as applicable. Rejected drafts, failed extractions and scraped content outside the authorized routing scope produce zero deliveries. |
| AC-006 | US-002 | A harness withholds the LightRAG response until after the research result is observable. When the adapter receives the qualified acceptance response, the submission is terminal and there are zero indexing-status calls or further submissions for that delivery. |
| AC-007 | US-002 | With a transient failure and a restart before the next attempt, an admitted record resumes and submits the same document identity. A successful second destination remains terminal. The research executor runs once. Authentication failure is terminal, and transient retries stop at the configured attempt or age bound. |
| AC-008 | US-002 | A full, failing, or stalled queue leaves the primary result successful within the admission budget and emits a redacted failure or unknown-admission signal. A held queue write cannot block SSE completion or the next scheduled run. Removing a destination stops pending deliveries. Repurposing its name for another endpoint does not retarget pending delivery records. |
| AC-009 | US-003 | A test adapter registers by type and receives a normalized document through the same dispatcher. Adding it requires zero changes to producer call sites and dispatcher routing or retry logic. |
| AC-010 | US-001 | A caller cannot establish or modify destination URLs or credentials. Tests verify unauthorized destination selection is rejected, a permitted operator-configured private endpoint receives submissions, and an HTTP redirect receives no follow-up request. |

## Edge Cases

- Empty page bodies and incomplete or rejected syntheses are ineligible. An accepted report can have zero exportable source pages.
- Repeated delivery of one report uses the same identity. Two separately published daily reports have different identities, even when their text matches. Page identity uses source URL and body digest so a changed capture can be distinguished from a repeated capture.
- A known transient refusal follows the bounded retry policy. A timeout after dispatch or an unclassifiable response is ambiguous. Retry such a submission only when the pinned LightRAG contract and a lost-acknowledgement fixture establish safe duplicate handling for the identical submission. Otherwise, record terminal `unconfirmed` without retrying.
- A report or page admission can fail before a durable queue write. Only admitted records receive restart recovery. Expose omissions to the operator through export failure telemetry.
- A cancelled or failed synthesis exports no report. An already authorized, successfully extracted page is eligible independently of the synthesis result.

## Non-Functional Requirements

| ID | Requirement | Verification |
| --- | --- | --- |
| NFR-001 | Zero destination HTTP calls on the producer's request or publication path. | Hold the destination response open and observe primary completion. |
| NFR-002 | Enforce finite producer queue-admission time, per-destination queue bytes, attempt count, delivery age, and submission time. | Set small limits in service tests and exercise a held queue write, capacity, exhaustion, and expiry. |
| NFR-003 | Zero raw credentials and document bodies in delivery diagnostics. Zero forwarded redirects. | Inspect logs and status outputs during failure fixtures and count redirect requests. |
| NFR-004 | Expose admitted, accepted, retrying, failed, and unconfirmed delivery outcomes to operators. | Exercise each state against the dispatcher and inspect its documented status or telemetry surface. |

## Data Contracts & Interfaces

```yaml
default_destinations: [research-library]
destinations:
  - name: research-library
    type: lightrag
    url: http://lightrag:9621
    api_key_env: LIGHTRAG_API_KEY
    content:
      synthesis: true
      sources: true
```

Configuration is operator-owned. `destinations` and `default_destinations` default to empty lists. Each destination requires a unique nonempty name, a registered type, an HTTP(S) base URL and an API key environment-variable name for LightRAG. Content defaults to synthesis enabled and sources disabled. Validate that the named credential is present and nonempty when activating configuration. Resolve its value at dispatch and exclude it from queue records. A credential removed after validation causes a terminal configuration failure for affected deliveries. Pending records use the current credential after rotation for the same endpoint. Destination identity includes a configuration revision sufficient to detect endpoint replacement.

The document contract has a required ID, kind (`synthesis` or `source`), nonempty body, and timestamp. Source documents require source URL and body digest, with an optional title and originating workload/run reference. Syntheses require a publication or run reference and citations (a possibly empty ordered list); scheduled runs require a schedule name. Capture attaches trusted scope and routing context before producing the per-destination record. Per-destination admission deduplicates by destination identity and document ID within the delivery retention window. Queue policy owns retry classification and counters. Adapters report accepted, retryable, permanent, or unconfirmed outcomes.

The LightRAG transport authenticates with `X-API-Key` and submits `texts` and stable `file_sources` to `POST /documents/texts`. The pinned qualification target, v1.5.9rc1, requires a file source and returns a success receipt with a track ID before indexing. A 409 specifically confirming that the same filename exists also completes the handoff. Other conflicts fail, and submissions with ambiguous receipts remain unconfirmed without automatic replay. The filename includes the GroktoCrawl background job ID, durable artifact ID, or publication UUID for a synthesis. Source filenames identify the URL and content digest. Reports retain their run ID and source citations. [Pinned LightRAG document router](https://github.com/HKUDS/LightRAG/blob/v1.5.9rc1/lightrag/api/routers/document_routes.py)

## Assumptions & Open Questions

| ID | Question or provisional choice | Impact | Owner and latest safe decision point |
| --- | --- | --- | --- |
| A-001 | The existing scheduler calls `POST /v2/agent` with the documented request. An optional schedule label is trusted only with the separate output operator credential. | The dispatcher automatically applies instance defaults when a workload omits selection. | Maintainers, confirm the [operator walkthrough](../guides/output-destinations.md#schedule-a-daily-report). |
| A-002 | Operators own configuration. Defaults cover all authorized users of supported workload routes on that deployment. A separate operator key authorizes explicit selection or suppression. Jobs retain their admitted routing, and older jobs without export routing inherit no new destinations on recovery. | Shared deployments choose whether to enable instance-wide routing. | Maintainers and security review, before merge. |
| A-003 | Qualification covers v1.5.9rc1. Known pre-acceptance refusal is retryable. Ambiguous delivery is terminal and unconfirmed. | A generic successful HTTP status or generic conflict cannot establish acceptance. | Integration owner, see the [qualification record](../verification/output-destinations.md). |
| A-004 | Finite queue defaults are documented in the operator guide. The release producer matrix is recorded with its fixture boundaries. | The dispatcher can report omissions when admission fails. | Backend owner, see the [verification matrix](../verification/output-destinations.md). |

## Revision History

Draft 0.1.0 establishes scope and planned verification. See the [Gate 1 review](../verification/output-destinations-spec-review.md).

Candidate 0.2.0 records the implementation choices and links executed evidence.
