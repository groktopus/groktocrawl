# Deliver crawl-wide site audits · #834

**Planning baseline** · 17 December 2026 · [Issue #834](https://github.com/groktopus/groktocrawl/issues/834) · [main at a4709fe3](https://github.com/groktopus/groktocrawl/tree/a4709fe3)

Scope is the issue's acceptance criteria plus CLI and MCP parity. The decisions below are proposals for maintainer review. Implementation is tracked on #834. Release, deployment and production crawls are outside this work.

## Product contract

A site owner can request an audit of a retained completed crawl or opt into better evidence on a new crawl. Both produce the same report type. Generating a report makes zero requests to the site, scraper, model, or output destinations. The default is readable Markdown with YAML front matter. Explicit JSON is strict, schema-versioned, and suitable for CI. Both expose limitations. An ordinary crawl keeps its existing traversal, format selection, costs, and public response.

Run the same scoped crawl on each side of a migration and save two reports for independent comparison. Stable rule codes and URL identities make that possible. Automated report comparison, SEO scoring, LLM advice, active link probes, persistent history, ZIP packaging, and automatic routing to LightRAG are outside this issue.

## Design review and architectural artifacts

**Decision A · Observation ownership and lifetime.** Propose a MADR under docs/adr/ and index it. CrawlEngine owns scope and outcomes. The existing job owns optional, bounded observations until expiry. A historical report uses only retained facts. Reject a second crawler, a parallel database, and reconstruction from generated Markdown. Document the tradeoff between compact evidence and incomplete historical results.

**Decision B · Deterministic report and delivery.** Propose a second MADR for the versioned contract, on-demand reads, resource limits, and separation of rendering from transport. Reject per-client rule implementations, stored copies of each format, and treating an audit as a research synthesis. If review finds this decision entirely local, keep the renderer details in the spec and record the durable constraints in A. Reserve the next available numbers when branching. Mark proposed until the maintainer accepts. Follow [ADR-0038](https://github.com/groktopus/groktocrawl/blob/a4709fe3/docs/adr/0038-crawl-engine.md), ADR-0039, ADR-0072, and ADR-0087. Check the status of output ADRs 0085 and 0086 before relying on them.

Create docs/specs/crawl-audit.spec.md with acceptance IDs, rule definitions, field provenance, error states, and example responses. Update docs/architecture.md with one sequence diagram covering capture, completion, historical reads, and failures. Add docs/verification/crawl-audit.md with the fixture oracle, actual check results, and links to tested commits. Keep this plan under docs/plans/ when implementation starts. Link the versioned JSON Schema, examples, user guide, and ADRs from those artifacts.

### Proposed flow

    POST /v2/crawl with optional audit flag
        existing job, worker, and CrawlEngine
        existing scrape and discovery responses
        bounded observation before deduplication and scope filtering
        existing terminal job write, optional versioned observation data

    GET /v2/crawl/{job_id}/audit?format=markdown|json
        authorize and check kind, state, and retention
        read observations or adapt legacy results with explicit unknowns
        compute findings once per request in agent-svc
        validated CrawlAuditV1
        Markdown with YAML or strict JSON
        HTTP response consumed by CLI and MCP

### Reuse and implementation boundaries

| Existing owner | Change and invariant |
|---|---|
| agent-svc/agent/models.py, routes/crawl.py, worker.py, job_execution.py | Add optional capture using the existing request, effective options, both creation branches, and queued-job reconstruction. Missing flag means off. Preserve crawl webhook and lease behavior. |
| crawler.py, link_extractor.py, dedup.py | Reuse URL resolution, normalization, scope policy, and canonical parsing. Capture outbound targets before filtering and attempted pages before duplicate exits. Keep canonical declaration separate from the decision to skip. Preserve existing queue order and dedup semantics. |
| scraper_client.py and scraper-svc/scraper metadata, image, and fetch paths | Trace which response supplied each fact. Reuse the HTML already available to the crawler where possible. Extend scraper internals only for facts lost at that boundary. Keep raw values distinct from fallback metadata. Never request another format just to force a fetch. |
| CrawlResult, worker.py, store.py | Retain compact observations at completion. Reuse errors, exclusions, and outcome summary. Never append full HTML, bodies, or audit details to ordinary page responses, progress, SSE, webhook payloads, indexing, or text exports. |
| Agent report code | Add one typed model, pure analysis functions, and a Markdown renderer. Derive JSON Schema and strict JSON from the same model. Reuse safe serialization utilities after checking escaping and dependency availability. No general rule registry or new service. |
| groktocrawl, mcp-svc/groktocrawl_client.py, mcp_server.py | Extend existing crawl submission, polling, auth, error handling, and bounded result conventions. Pass through the server's findings. Keep delivery explicit. |

### Decisions to settle with evidence before public exposure

1. **Provenance.** Trace one redirect, one 404, a cache hit, and a duplicate from origin to stored job. The crawler currently defaults some missing statuses to 200 and prefers Open Graph titles. Those values cannot establish HTTP success or the presence of a document title. Separate origin status from scraper transport errors. Record requested URL, final URL, observed redirect targets, and capture source. Record absent, empty, whitespace-only, present, and unknown alt states. Inspect heading levels in document order. Log omissions when raw HTML is unavailable. Never infer absent tags from a Markdown conversion.
2. **Scope and rules.** Resolve relative links and relative base tags against the effective response URL. Classify site relationship against the seed and eligibility against effective crawl options. Preserve query distinctions unless crawl policy explicitly collapses them. Report ambiguity on identity collisions. Count distinct source-target pairs separately from unique targets. Confirm a broken in-scope target only with direct terminal origin evidence such as 404 or 410. Keep robots, timeouts, transient errors, forbidden, excluded, and unvisited separate. Report canonical differences as observations. Flag drift only under a documented rule such as conflicting declarations or a confirmed broken canonical target. Group duplicate nonempty document titles by a documented normalization and distinct URL identities.
3. **Bounds.** max_pages=0 permits unlimited traversal. JobStore.get_job currently materializes page bodies. Measure serialized bytes, Valkey reads and writes, peak memory, event-loop delay, render latency, and concurrent reads at typical, maximum supported, and over-limit sizes. Define numeric caps and test thresholds in PR 1 before implementation. Bound pages, edges, strings, findings, total observation bytes, and rendered bytes. Keep deterministic selection under concurrency. Expose omitted counts or unknowns and the reason. Never shorten a crawl to satisfy an audit limit. Never truncate serialized JSON or silently drop findings from Markdown. If the terminal payload exceeds budget, evaluate a compact job-scoped projection with matching expiry, completion fencing, and deletion checks. Require an ADR update before adding storage. Reject an unsafe legacy read before loading a large body, with a documented limit response. No new persistent schema is planned. ADR-0087 applies if that changes.
4. **Access and lifetime.** Match existing crawl access and verify authorization before disclosure. Validate crawl kind. Propose 404 for absent, expired, or wrong-kind jobs, 409 for unfinished, failed, or cancelled jobs, 422 for unsupported formats. A completed crawl can have partial coverage. Distinguish zero findings from insufficient evidence. Report explicit bounds, effective options, completion reason, exclusions, and available denominators. Never calculate a whole-site completion percentage from discovered pages. Redact credentials, signed query values, and private request settings. Use safe YAML and Markdown escaping for hostile page content.
5. **Client behavior.** Proposed CLI uses the existing crawl command with an audit switch and a retrieval command by ID. MCP adds capture to crawl and a read-only get_crawl_audit tool. Default to Markdown and allow explicit JSON. Define bounded agent summaries and stable continuation or authenticated full-report retrieval for large results. Never put an incomplete JSON fragment in a successful tool response. Keep any client presentation envelope separate from report identity.

## Merge sequence

Each PR starts from current main. Merge in order. Owners are responsibilities, not staffing commitments. The maintainer decides scope, ADR acceptance, and exceptions. The implementer owns code, test evidence, and integration. QA owns independent expectations. The verifier assesses the exact candidate commit.

| PR | Owner and deliverable | Merge evidence |
|---|---|---|
| 1 · Design and fixture | Architecture and QA. Post implementation notice on #834. Trace current behavior, record ADRs, specification, diagram, resource budgets, and hand-authored fixture expectations. | Current crawl baseline recorded with fetch counts. Every required fact has an owner or explicit unknown policy. Review decisions resolved. |
| 2 · Historical report | Backend. Build the internal model, schema, legacy adapter, analysis, and Markdown output against frozen jobs. | A stored crawl produces both representations without live services. Strict schema, parity, deterministic ordering, legacy unknowns, hostile input, and limit tests pass. |
| 3 · Better evidence | Backend and crawler. Connect bounded observation capture to existing traversal, terminal storage, and recovery behind an internal opt-in. | A real fixture crawl produces the expected findings through the internal report path. Audited and control requests match in network activity and normal page results. Cache, dedup, partial failure, and storage tests pass. |
| 4 · Public workflow | API, CLI, and MCP. Expose capture and retrieval together. Update README, guides, public inventory, examples, and client coverage. | Authenticated HTTP, CLI, and actual MCP transport consume the same two retained jobs. Check defaults, errors, expiry, oversized results, and unchanged no-audit behavior. Required end-to-end tests land here or earlier. |
| 5 · Acceptance and closeout | QA and verification. Run the migration rehearsal, failure injection, resource checks, and compatibility rollback. Land reproducible verification evidence and any remaining fixes. | Every acceptance ID has direct evidence. Repeat affected checks on the final head. Only this PR closes #834. Verify merged tree, issue state, and local main. |

### Dependency and decision register

| Dependency or uncertainty | Owner and deadline | If unresolved |
|---|---|---|
| Evidence provenance across scraper tiers and cache | Backend, before PR 1 approval | Freeze unknown-field behavior and block any rule without a defensible source. |
| Report and storage bounds on unlimited crawls | Backend and QA, proposed thresholds in PR 1, measured by PR 3 | Hold public exposure and revisit the projection or retrieval design. |
| Canonical policy, alias identity, and site boundaries | Maintainer, PR 1 | Resolve against explicit positive and negative fixture cases. |
| Versioned schema and deterministic output | Backend, PR 2 | Hold downstream contracts until golden cases pass. |
| Mixed workers, Valkey expiry, and client size limits | Backend and client owners, before PR 4 | Require a compatible worker set and an exercised bounded retrieval path. |
| Self-hosted CI and review availability | Implementer, each merge | Keep the PR open until evidence is available. Never bypass a gate. |

The critical path is the contract, complete evidence, public clients, then acceptance. After PR 1, historical analysis and capture fixtures can proceed in parallel against the frozen schema. Client mocks can start then too. Synchronize before PR 4. If a patch would exceed the live review limits of 30 files or 60,000 serialized patch bytes, split out a tested internal change before exposing the feature. Keep CLI and MCP parity on every public endpoint PR. Confirm limits and required checks again at execution time.

## Independent acceptance oracle

QA fixes the fixture and expected results before implementation. Use a local origin with a request ledger and explicit scope. The root links to /a by absolute and relative forms, /b, /old, /gone, /private, /later, and an external host. /old redirects to /a. Give /a and /b distinct bodies and the same nonempty document title. /b points its canonical at /gone. /gone returns 404. Robots denies /private. Leave /later eligible but unvisited using a controlled traversal bound. Use one image without alt, one with empty alt, and one with descriptive alt. Freeze scheduling or use separate fixtures when isolating a bound.

| ID | Evidence required for PASS |
|---|---|
| A1 · Capture | Exact redirect target, one duplicate-title group for /a and /b, one distinct confirmed broken target, one broken canonical finding, one missing alt, and one empty alt. Redirect aliases do not inflate the group. Check headings, description, same-site absolute links, exclusions, and terminal counts against the fixture ledger. |
| A2 · Uncertainty | Unvisited, disallowed, external, timeout, HTTP 403, transport 502, and missing status produce zero false broken-target findings. Legacy snapshots lacking evidence show unknowns. Repeat with relative base, deceptive hostname, fragments, duplicate content, cache-only, and truncation. |
| A3 · Formats | Independently parse YAML and Markdown finding IDs, validate JSON against the published schema, and compare scope, counts, affected URL sets, severities, omissions, and stable finding IDs. Repeat with shuffled completion order, Unicode, delimiters, and hostile markup. No bodies or secrets appear. |
| A4 · No extra work | Compare controlled cold and warm crawls with the flag omitted, false, and true. Record scraper calls and origin request multisets, including current discovery fetches. Disconnect the origin and scraper before rendering both formats twice. Require zero new calls, model activity, or destination writes from reporting. |
| A5 · Lifecycle | Exercise queued restart, claimed interruption, expiry, cancellation, missing observations, stale metadata, and denied access. Verify no duplicate acquisition, TTL extension, unauthorized disclosure, or webhook changes. Test older readers on enriched jobs and newer readers on legacy jobs. |
| A6 · Interfaces | Run HTTP, real CLI, and real MCP transport against the same server and isolated stores. Verify parity across the entire job beyond the first status page, errors, safe file output, and reconstruction of bounded responses. |
| A7 · User outcome | Crawl before and after a controlled site change fixing /gone and changing /b's title. An independent JSON checker and human Markdown review identify exactly the intended differences. Confirm old reports remain unchanged while retained. |
| A8 · Bounds | Publish baseline and candidate measurements, concurrency, fixture sizes, selected limits, and results at each boundary. Fail on a breached budget or silent omission. Demonstrate no audit storage writes on the disabled path. |

For each check record the expected result, observed result, fixture revision, commit, command, CI link, and verdict. A skipped test is unverified. Any unexplained discrepancy, unauthorized disclosure, extra fetch, or incorrect finding blocks completion.

## Contribution and recovery procedure

- Before coding confirm the issue notice, DCO authority, current ADR numbers, worktree status, and repository rules. Preserve unrelated edits. Use signed-off conventional commits and ready-for-review PRs with the repository template. Reference #834 until closeout.
- Run scoped unit and service checks, Ruff, mypy, graph refresh, documentation surface and CLI/MCP coverage checks. Use isolated Valkey and the fixture stack for public workflows. Keep tests out of live deployments. Observe Auriga storage and memory limits and use CI for heavy checks.
- Verify a published Droid result, resolve the findings from one pass, address any blocking findings, clear review threads, and retain self-review evidence. Require all applicable checks including Code Quality Gate and Runtime Gate on the current head. Merge normally at that SHA. Recheck the resulting tree and update downstream branches before proceeding.
- Stages last through their evidence gates. Internal changes remain dormant through PR 3. Exercise opt-in only on fixtures through PR 5. On failure stop promotion, retain logs, revert the affected PR through review if needed, and retest. Drain incompatible queued work before rollback, preserve existing jobs, and let optional data expire with its owner. Never replay claimed work. Time the rollback rehearsal and report the measured duration. No production rollout or release is included.
