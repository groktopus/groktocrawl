# Retained Ask and Deep Research for the portal

Historical implementation plan for [#783](https://github.com/groktopus/groktocrawl/issues/783). This covers research home, source controls, results, history and downloads. Keep #783 open for watches, schedules, tools and administration. #782 does not block this work. No framework replacement is required.

The [1.2.2 release plan](release-1.2.2.md) governs activation and rollback. The original work breakdown below records the staged implementation.

## What people can do

- Ask a question with one click. Keep Ask fast. Choose Deep Research for planned searches and review. Put supported source filters and seeds behind Advanced, show active choices before submission and reject unsupported combinations explicitly.
- Return to a running deep investigation after leaving the page. Show progress, supported cancellation, terminal errors and available evidence. Read status on reconnect and use event replay for progress. A replay ending does not establish completion.
- Open Recent research by run ID. Display the original question, mode, timestamp, exact accepted Markdown, citation mapping, source titles and available evidence. Repeated prompts remain distinct. A read cannot invoke search, acquisition or a model. Migrate browser-only query strings to prefill-only suggestions. Never imply old answers can be recovered from query strings.
- Place three equally sized outline icons below a completed answer in this order.

| Accessible name and tooltip | Icon | Contract |
|---|---|---|
| Copy Markdown with sources | Offset squares | Preserve the approved reference format, including `[1]: <https://example.org/>`, titles, code and manual fallback. |
| Download research archive (.zip) | Down arrow into an open tray | Start or reuse the export for this run, show preparation, download once ready and explain unavailable, incomplete or expired evidence. |
| Run again | Circular arrow | Start fresh acquisition with the original mode, question and restrictions. Preserve the old run. One new idempotency key per deliberate action, reused across transport retries. Bypass answer replay. |

Use keyboard focus, touch targets, accessible status messages and mobile layouts. Suppress incomplete actions. Never replace the selected answer with a late response from another run. Offer delete and clear history with confirmation and explicit scope. Opening history, browser reload and Run again must be distinguishable in tests.

## Architecture and decisions

New portal work uses native durable research with versioned Ask and Deep
policies. Public v2 clients stay compatible. The [implementation
contract](portal-retained-research-contracts.md) covers admission, signed-in
ownership, immutable presentation, result expiry and whole-run ZIPs.
[ADR-0092](../adr/0092-retain-portal-research.md) records the decision.

## Pull requests and delegation

The coordinator owns design, acceptance, review resolution and merge authority.
The API and execution, storage and export, and portal and browser workstreams
may proceed in parallel where dependencies allow. An uninvolved reviewer
checks the integrated result. Each row has a child issue and a separate
ready-for-review PR. Estimates are engineering days before CI waits.

| PR | Workstream | Requires | Days | Deliverable and acceptance evidence |
|---|---|---|---:|---|
| 0 ([#853](https://github.com/groktopus/groktocrawl/issues/853)) | Portal | — | 0.5 | Reconcile the Copy preview against current main. Merge any missing preview changes with eight browser cases in both engines. Preserve clean rollback image. |
| 1 ([#854](https://github.com/groktopus/groktocrawl/issues/854)) | API | — | 1 | Capability map, quick/deep/reopen/watch flow sketches, admission and owner contract, baseline measurements and decision record. Freeze tests before changing execution. |
| 2 ([#855](https://github.com/groktopus/groktocrawl/issues/855)) | Storage | 1 | 2 | Trusted identity and owner enforcement. Two users sharing a portal service key cannot see, download or delete each other's runs, even with known IDs. |
| 3 ([#856](https://github.com/groktopus/groktocrawl/issues/856)) | Storage | 2 | 2 | Versioned result publication, history projection, expiry and deletion. Prove restart, ledger expiry, repeated prompts and deletion races. Apply [ADR-0087](../adr/0087-automatic-additive-migrations.md) for any schema change with registered upgrades and read-only verification, populated volumes, concurrency, failure, disabled mode and rollback. |
| 4 ([#857](https://github.com/groktopus/groktocrawl/issues/857)) | API | 1 | 2 | Isolated fast Ask execution policy and v2 parity tests against fixtures. No new public traffic. |
| 5 ([#858](https://github.com/groktopus/groktocrawl/issues/858)) | API | 3, 4 | 2 | Integrate both profiles through public HTTP, receipts, ownership and publication. Prove disconnect, restart, fencing, no ambiguous replay and no duplicate calls. |
| 6 ([#859](https://github.com/groktopus/groktocrawl/issues/859)) | Storage | 3 | 2 | Extend archive writer and export jobs. Extract both profiles' fixtures, verify hashes, source identities and byte equality with Copy. Test missing content, size caps and deletion during export. |
| 7 ([#860](https://github.com/groktopus/groktocrawl/issues/860)) | Portal | 0, 2 | 2 | Portal handlers and accessible research home behind disabled controls. Use contract fixtures for progress, history, advanced controls and the three widgets. |
| 8 ([#861](https://github.com/groktopus/groktocrawl/issues/861)) | Portal | 5, 6, 7 | 2 | Wire real backend and run end-to-end tests with isolated stores, private archive volume and two users. Refresh creates exactly one fresh run and leaves the previous ZIP intact. |
| 9 ([#863](https://github.com/groktopus/groktocrawl/issues/863)) | API | 8 | 1 | Publish qualification results, operator runbook, rollback rehearsal and capability matrix. Coordinator decides promotion separately for each mode. |

Critical path 1 → 2 → 3 → 5 or 6 → 8 → 9 is 10 working days with parallel workers. Total effort 16.5 days. Allow 3 extra elapsed days for identity, latency and storage surprises, plus external review or infrastructure delays. PRs 5 and 6 can proceed together against the frozen PR 3 contract. Serialize shared file changes. Use isolated worktrees and CI for integration that exceeds local capacity.

## Release decisions and rollback

- Qualify each mode using the [targeted release checks](../experiments/portal-retained-research.md).
  Match the pinned answer evals and test save, disconnect, restart, reopen,
  copy, unzip, repeat and delete. Include stale IDs, expired sessions, lost
  responses, disabled capabilities and old deployments.
- Target updated main and reference each child and #783. Verify a published
  Droid review with findings disposition, resolved threads and green required
  checks at the final head. Run both browsers for portal changes. After a
  normal merge, verify the merged SHA, synchronize local main by fast-forward,
  refresh dependent branches and check issue closure.
- Verify the standard configuration before release. Rehearse rollback on a populated clone and document the
  operator, configuration, immutable image digests, backup locations, commands
  and recovery time in PR 9. Pause affected admissions and drain with
  compatible workers. Preserve existing authorized reads unless isolation is
  compromised. Disable ZIP independently on storage failure. The private
  destination must be quota-limited and pass schema, cleanup and authenticated
  download checks. Canary each mode separately after authorization and verify
  live capabilities, owner isolation, archive integrity and latency.

## Implementation references

- [Capability map, flow sketches, and implementation contracts](portal-retained-research-contracts.md)
- [ADR-0092: Deliver retained research through one portal](../adr/0092-retain-portal-research.md)
- [Release checks and incumbent measurements](../experiments/portal-retained-research.md)
