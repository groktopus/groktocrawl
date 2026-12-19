# Architecture Decision Records

This directory contains Architecture Decision Records (ADRs) for GroktoCrawl.

## Scope and provenance

This index records decisions for the mainline GroktoCrawl codebase. ADR-0069 records the initial 1.0.0 adoption; [ADR-0070](0070-execute-live-durable-research.md) describes the live execution correction, with final acceptance tracked in the [1.0.1 cleanup plan](../plans/release-1.0.1-cleanup.md). [ADR-0069](0069-adopt-bounded-research-substrate.md) adopts the bounded research substrate in the standard deployment, with feature flags used during verified migration rather than as a permanent opt-in boundary. It supersedes ADR-0026's Qdrant serving choice only for deployments that complete the pgvector backfill and cutover; Qdrant remains available for rollback. ADR-0047 records the original best-effort inline-job boundary; [ADR-0072](0072-valkey-leased-legacy-job-recovery.md) governs the current queued-job recovery, active-job failure, and webhook-outbox contract. The original GroktoCrawl X records are preserved in the [provenance archive](experimental/groktocrawl-x/README.md); their historical status does not automatically change other mainline decisions.

## What is an ADR?

An Architecture Decision Record captures an important architectural decision made along with its context and consequences. ADRs are immutable — existing records are never edited. If a decision changes, a new ADR is created and the old one is marked as superseded.

## Convention

- **Location:** `docs/adr/`
- **Naming:** `NNNN-title-with-dashes.md` (sequential numbers, imperative verb phrase)
- **Template:** [MADR](https://github.com/architecture-decision-record/architecture-decision-record/tree/main/locales/en/templates/decision-record-template-of-the-madr-project) — structured with Status, Deciders, Date, Context, Decision Drivers, Considered Options, Outcome, and Links
- **Immutability:** ADRs are immutable. To change a decision, write a new ADR and update the old one's status to `superseded by ADR-NNNN`.
- **Linking:** ADRs reference each other via relative links (`[ADR-0001](0001-adapter-registry-pre-pipeline-hook.md)`)
- **Statuses:** `proposed`, `accepted`, `rejected`, `deprecated`, `superseded by ADR-NNNN`

## Index

**Status legend:** accepted ADRs describe decisions used by the current implementation. Proposed ADRs are design work, not promises of current behavior. Superseded ADRs are historical context only; use their successor when documenting current behavior.

**Current accepted decisions:** ADR-0001–0007, 0009–0012, 0014–0022, 0026 (as superseded for migrated deployments), 0029–0035, 0038, 0039, 0043–0046, 0048–0057, 0059–0067, 0069–0073, 0080–0082.

**Proposed work:** ADR-0023–0025, 0027, 0028, 0036, 0037, and 0040–0042.

| ADR | Title | Status |
|-----|-------|--------|
| 0001 | [Adapter Registry Pre-Pipeline Hook](0001-adapter-registry-pre-pipeline-hook.md) | accepted |
| 0002 | [Regex Dispatch with Priority](0002-regex-dispatch-with-priority.md) | accepted |
| 0003 | [Per-Adapter Fallback Chain](0003-per-adapter-fallback-chain.md) | accepted |
| 0004 | [Two-Phase Result (Markdown + Metadata)](0004-two-phase-result-markdown-and-metadata.md) | accepted |
| 0005 | [In-Repo Adapters with Entry-Point Path Reserved](0005-in-repo-adapters-with-entry-point-path-reserved.md) | accepted |
| 0006 | [Auto-Registration via @adapter Decorator](0006-auto-registration-via-adapter-decorator.md) | accepted |
| 0007 | [Adapter Timeout and Circuit Breaker](0007-adapter-timeout-and-circuit-breaker.md) | accepted |
| 0008 | [Three-Layer Testing Strategy](0008-three-layer-testing-strategy.md) | superseded |
| 0009 | [Zero CLI Surface Changes](0009-zero-cli-surface-changes.md) | accepted |
| 0010 | [Five-Tier Scraper Pipeline with LLM Recovery](0010-five-tier-scraper-with-llm-recovery.md) | accepted |
| 0011 | [Stealth Playwright Configuration](0011-stealth-playwright-configuration.md) | accepted |
| 0012 | [Webhook Delivery for Async Endpoints](0012-webhook-delivery-for-async-endpoints.md) | accepted |
| 0013 | [Search Architecture with Vertical Categories](0013-search-architecture-with-vertical-categories.md) | superseded by ADR-0043 |
| 0014 | [Binary Content Detection and Download](0014-binary-content-detection-and-download.md) | accepted |
| 0015 | [Barrier Classification Phase 1](0015-barrier-classification.md) | accepted |
| 0016 | [Extraction Quality Gates](0016-extraction-quality-gates.md) | accepted |
| 0017 | [Grounded Q&A Endpoint](0017-grounded-qa-endpoint.md) | accepted |
| 0018 | [Observability Infrastructure](0018-observability-infrastructure.md) | accepted |
| 0019 | [Intelligent Scrape Cache](0019-intelligent-scrape-cache.md) | accepted |
| 0020 | [Proxy Support with Guardrails](0020-proxy-support-with-guardrails.md) | accepted |
| 0021 | [Web Portal](0021-web-portal.md) | accepted |
| 0022 | [Agent SSE Streaming](0022-agent-sse-streaming.md) | accepted |
| 0023 | [Search Type Spectrum — Fast and Rich](0023-search-type-spectrum-fast-and-rich.md) | proposed |
| 0024 | [Artifact Pyramid CLI Output](0024-artifact-pyramid-cli-output.md) | proposed |
| 0025 | [Semantic Search Pipeline — Embedding-Based Retrieval](0025-semantic-search-pipeline.md) | proposed |
| 0026 | [Phase 2 Semantic Search — Persistent Vector Index](0026-phase2-vector-index.md) | accepted; superseded by ADR-0069 for migrated deployments |
| 0027 | [Smarter Index Retention — Domain TTLs, Frequency Weighting, Access Boosting](0027-smarter-index-retention.md) | proposed |
| 0028 | [Embedding Model Migration Path for Index Rebuilds](0028-embedding-model-migration-path.md) | proposed |
| 0029 | [Service-Level Metrics for semantic-svc](0029-service-level-metrics-for-semantic-svc.md) | accepted |
| 0030 | [Batch Vector Ingestion via Qdrant gRPC](0030-batch-vector-ingestion.md) | accepted |
| 0031 | [Centralized Settings Object](0031-settings-object.md) | accepted |
| 0032 | [Standardized Error Response Model](0032-standardized-error-response-model.md) | accepted |
| 0033 | [Search Volume Controls](0033-search-volume-controls.md) | accepted |
| 0034 | [Lifespan-Based Model Loading and Startup Readiness](0034-lifespan-model-loading.md) | accepted |
| 0035 | [Graceful Shutdown for Fire-and-Forget Tasks](0035-graceful-shutdown.md) | accepted |
| 0036 | [Split Scraper fetch.py into Focused Modules](0036-split-scraper-fetch-modules.md) | proposed |
| 0037 | [Split Semantic Service app.py into Focused Modules](0037-split-semantic-svc-app-modules.md) | proposed |
| 0038 | [Crawl Engine — BFS Orchestrator with Shared Link Extraction](0038-crawl-engine.md) | accepted |
| 0039 | [API-CLI Surface Must Ship Together](0039-api-cli-surface-ship-together.md) | accepted |
| 0040 | [Session Protocol — Agent-Native Research Sessions](0040-session-protocol.md) | proposed |
| 0041 | [Research Memory — Cross-Session Semantic Cache](0041-research-memory.md) | proposed |
| 0042 | [MCP Server Architecture](0042-mcp-server-architecture.md) | proposed |
| 0043 | [Migration from SearXNG to SlopSearX](0043-migration-to-slopsearx.md) | accepted |
| 0044 | [Autonomous CAPTCHA Recovery](0044-autonomous-captcha-recovery.md) | accepted |
| 0045 | [Outbound Webhook Destination Validation](0045-outbound-webhook-destination-validation.md) | accepted |
| 0046 | [Enforce QA Checks and Review Policy on main](0046-enforce-qa-checks-and-review-policy-on-main.md) | accepted |
| 0047 | [Defer Restart-Safe Execution with an Explicit Job-Durability Contract](0047-defer-restart-safe-execution.md) | superseded by ADR-0072 |
| 0048 | [Stage-Level Latency and Capacity Telemetry](0048-stage-level-telemetry.md) | accepted |
| 0049 | [Research Memory Compatibility Fingerprint, Freshness, and Stale-While-Revalidate](0049-research-memory-compatibility-freshness-swr.md) | accepted |
| 0050 | [Request-Scoped Source Artifact and Lightweight-Only Scrape Contract](0050-source-artifact-and-lightweight-only-scrape.md) | accepted |
| 0051 | [Global Admission Control and End-to-End Cancellation](0051-global-admission-control-and-cancellation.md) | accepted |
| 0052 | [Concurrent Cache-Assisted Hybrid Retrieval Planner](0052-hybrid-retrieval-planner.md) | accepted |
| 0053 | [Retryable Rate-Limit Contract](0053-retryable-rate-limit-contract.md) | accepted |
| 0054 | [Deterministic SlopSearX Contract Fixture](0054-deterministic-slopsearx-contract-fixture.md) | accepted |
| 0055 | [Deterministic LLM Contract Fixture](0055-deterministic-llm-contract-fixture.md) | accepted |
| 0056 | [Twin CI Evidence and Trusted Calibration](0056-twin-ci-evidence-and-calibration.md) | accepted |
| 0057 | [Defer Recurring Mutation-Testing CI (Pilot Outcome)](0057-defer-recurring-mutation-testing-ci.md) | accepted |
| 0059 | [Extend Source Artifact Reuse Across Research Passes](0059-extend-source-artifact-reuse-across-research-passes.md) | accepted |
| 0060 | [Bounded Semantic Inference Execution](0060-bounded-semantic-inference-execution.md) | accepted |
| 0061 | [Scraper Scale-Out with Bounded Capacity and Atomic Origin Pacing](0061-scraper-scaleout-capacity.md) | accepted |
| 0062 | [Opt-In Browser Process Pool with Isolated Contexts](0062-opt-in-browser-process-pool.md) | accepted |
| 0063 | [Offload and Batch Session Persistence](0063-offload-and-batch-session-persistence.md) | accepted |
| 0064 | [One Final Research Synthesis](0064-one-final-research-synthesis.md) | accepted |
| 0065 | [Stream Discovery Acquisitions as Queries Complete](0065-stream-discovery-acquisitions.md) | accepted |
| 0066 | [Opt In to Independent Session Steps](0066-opt-in-to-independent-session-steps.md) | accepted |
| 0067 | [Select the LLM Token Budget Parameter Explicitly](0067-explicit-llm-token-budget-parameter.md) | accepted |
| 0068 | [Select bounded evidence from complete sources](0068-bounded-full-source-evidence.md) | superseded by ADR-0081 |
| 0069 | [Adopt a Bounded Research Substrate](0069-adopt-bounded-research-substrate.md) | accepted; rollout-gated adoption in standard deployment |
| 0070 | [Execute live durable research with persisted external-call receipts](0070-execute-live-durable-research.md) | accepted |
| 0071 | [Use pgvector for Research Memory with Reversible Rollback](0071-use-pgvector-for-research-memory-with-reversible-rollback.md) | accepted |
| 0072 | [Recover Legacy Async Jobs with Valkey Leases](0072-valkey-leased-legacy-job-recovery.md) | accepted |
| 0073 | [Publish research about captured sources with an explicit scope](0073-publish-source-bounded-research.md) | accepted |
| 0074 | [Give new live research five minutes to finish](0074-use-a-five-minute-live-research-deadline.md) | accepted |

| 0075 | [Retain known model output-limit failures](0075-retain-known-model-output-limit-receipts.md) | accepted |

| 0076 | [Bound Research-Loop Evaluation Before Promotion](0076-bound-research-loop-evaluation.md) | proposed |
| 0077 | [Make Request-Rate Caps Opt-In and Keep Only Capacity-Evidenced Limits](0077-capacity-evidenced-resource-limits.md) | accepted |

| 0077 | [Admit and enforce a source scope for durable research](0077-admit-source-scope-for-durable-research.md) | accepted |

| 0078 | [Correct completed citation-invalid synthesis once](0078-correct-completed-citation-invalid-synthesis.md) | accepted |

| 0079 | [Extract PDF Evidence Page by Page](0079-extract-pdf-evidence-page-by-page.md) | accepted; implementation merged in [#719](https://github.com/groktopus/groktocrawl/pull/719); production verification unknown |

See [CONTRIBUTING.md](../../CONTRIBUTING.md) for the full ADR workflow: when to write an ADR, how to number it, and how to get it reviewed in a PR. Experimental records are linked from the provenance archive, not included in the mainline sequence.

| 0080 | [Recycle quarantined browser containers](0080-recycle-quarantined-browser-containers.md) | accepted |
| 0081 | [Preserve complete default research evidence and recoverable context](0081-preserve-complete-default-research-evidence.md) | accepted |
| 0082 | [Bound embedded browser lifecycles and quarantine uncertain cleanup](0082-bound-embedded-browser-lifecycle.md) | accepted |
| 0083 | [Classify and recover legacy provider output failures](0083-classify-and-recover-legacy-provider-output-failures.md) | proposed |
| 0083 | [Classify and recover legacy provider output failures](0083-classify-and-recover-legacy-provider-output-failures.md) | proposed; implementation merged in [#727](https://github.com/groktopus/groktocrawl/pull/727); acceptance/status reconciliation remains |
| 0084 | [Preserve provider-aware barrier diagnostics before extraction gates](0084-provider-aware-barrier-diagnostics.md) | accepted |
| 0085 | [Add opt-in output destination adapters](0085-add-opt-in-output-destination-adapters.md) | proposed |
| 0086 | [Package retained evidence for offline review](0086-package-retained-evidence-offline.md) | proposed |
| 0087 | [Automate reviewed additive database migrations](0087-automatic-additive-migrations.md) | accepted |
| 0088 | [Retain complete audit observations with the crawl](0088-retain-crawl-observations.md) | proposed |
| 0089 | [Render crawl audits from a single versioned model](0089-render-versioned-crawl-audits.md) | proposed |
| 0090 | [Resume source-grounded synthesis in bounded outline chunks](0090-resumable-chunked-session-synthesis.md) | proposed, source-count rule superseded by ADR-0091 |
| 0091 | [Require a reason for every workload limit](0091-require-justified-resource-limits.md) | accepted |
| 0092 | [Retain portal research with explicit execution profiles](0092-retain-portal-research.md) | proposed |

## Implementation observations (November 16, 2026)

At source main `91e7a0ce17d14d7d234337c1d3e50b6c9db80976`, #719 merged at `8442b79a4f06921881bc3cfbb953f717d89aecea` and #727 at `7f0b550ceef2440041085d5b090580e2f9646605`. These observations do not change ADR decisions or acceptance. For 0079, P01–P15 mapping, final-head CI/review disposition (the recorded Droid summary has one finding), exact merged image, authenticated long-report/raster/cache/child-cleanup receipts and rollback remain unverified here. Candidate timing is not production proof. For 0083, bounded Markdown retry and private checkpoints are distinct from durable receipts and #728 session synthesis. CTO/decider retain status reconciliation and any separately authorized instrumented acceptance. See the [roadmap](../roadmap.md).
