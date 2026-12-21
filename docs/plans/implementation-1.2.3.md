# 1.2.3 implementation plan — keep Ask usable after a missing capture

Proposed patch for [#887](https://github.com/groktopus/groktocrawl/issues/887) against
[v1.2.2](https://github.com/groktopus/groktocrawl/releases/tag/v1.2.2).
Scope is the standard portal Ask path. Keep Deep Research, direct v2 clients,
provider settings, authentication and existing saved results compatible.
Ship the fix by default under [ADR-0092](../adr/0092-retain-portal-research.md).
No rollout switch, background retry, longer deadline or live benchmark.

## Failure and intended result

The redacted trace shows a successful search, four successful lightweight
captures, one upstream error and a browser dispatch without a receipt. The
run failed after about 55 seconds before any model call. The missing receipt
does not establish why the browser stopped responding. Reproduce the failure
with synthetic pages and a controllable clock. Keep production prompts, IDs,
URLs, tokens and page contents out of fixtures and logs.

With four usable pages and one unconfirmed capture, answer from the four
verified pages, save the result and show “One source could not be confirmed.
The answer uses the remaining sources.” Never cite the omitted page. If no
usable context survives, return the existing insufficient-evidence outcome
with an explanation and zero model calls. Keep normal abstention and citation
validation when context exists. Five is a target, never a minimum or a
guarantee of adequate evidence.

## Execution order

Estimates are engineering hours, excluding CI queues. Start and finish are
relative to kickoff with separate backend, portal and QA owners.

| ID | Owner and deliverable | Needs | Hours | Start–finish | Slack |
|---|---|---|---:|---:|---:|
| A | QA reproduces the trace and freezes event, coverage and dispatch assertions | — | 2 | 0–2 | 0 |
| B | Backend implements fenced capture exclusion and recovery | A | 4 | 2–6 | 0 |
| C | Backend integrates ordered acquisition and bounded fallback | B | 4 | 6–10 | 0 |
| D | Portal and API owners implement saved coverage and safe errors against A fixtures | A | 4 | 2–6 | 4 |
| E | QA proves recovery, browser behavior, export parity and timing | C, D | 4 | 10–14 | 0 |
| F | Release owner reviews evidence and rehearses rollback before patch release | E | 2 | 14–16 | 0 |

Critical path A → B → C → E → F takes 16 hours. Reserve four more hours
for recovery races or browser timing regressions. Total effort is 20 hours
before contingency. Integrate B–D together so a writer cannot emit a format
that a running reader mishandles.

### A. Freeze the regression first

Extend `tests/service/test_quick_ask_policy.py` and the provider twin in
`tests/integration/test_live_research_http_adapters.py`. Run the production
Ask admission and stream path with isolated Valkey and PostgreSQL. Hold the
fifth browser response behind a barrier. Test timeout and transport failure
separately. Record operation identities, ordered receipt states, model input
source IDs, terminal state, first usable answer time and committed reads.
Prove the old failure before applying the fix. Agree on the coverage fields
with D before parallel work begins.

### B. Preserve uncertainty without replay

Follow [ADR-0070](../adr/0070-execute-live-durable-research.md). In
`agent-svc/agent/experimental/quick_ask.py`, `QuickAskRecorder.perform`
currently sets a shared failure flag on every exception. Catch only a typed
missing capture acknowledgement at the adapter boundary in
`portal_ask_runner.py`. Distinguish adapter timeouts and transport loss from
ledger failures, malformed receipts, budget exhaustion and task cancellation.
Never catch all exceptions as missing evidence.

In `durable_research.py`, retain the original dispatch intent and record a
separate durable exclusion keyed by operation identity and input digest.
Atomically require the live run, current lease and generation, admitted Ask
policy and matching unresolved scrape intent. Keep existing byte, operation
and retention limits. A confirmed receipt that wins the race stays usable.
An exclusion that wins prevents late completion from changing the evidence.
Never fabricate a provider receipt. If the decision cannot be committed,
stop before synthesis. Preserve prior policy behavior for in-flight runs.
Review the persisted format under [ADR-0087](../adr/0087-automatic-additive-migrations.md)
before changing it. No new PostgreSQL schema is anticipated.

On recovery, consult the exclusion before attempting dispatch. An unresolved
capture from a lost worker may be excluded only after the new owner fences
the old one. Never repeat that URL or switch tiers after an ambiguous attempt.
Keep raw pending intents visible for audit. In `routes/experimental_research.py`
distinguish excluded captures from unresolved blocking operations when
classifying failures. Unknown search or model dispatch still terminates as
`outcome_unknown` with retry disabled, even alongside an excluded capture.
Preserve cancellation, deletion, publication fencing and committed-result
lookup before adapter calls.

### C. Stop waiting when the remaining fallback is unnecessary

Replace the unconditional exception propagation in `_acquire_ordered` with
explicit usable, unavailable and fatal outcomes. Preserve original search
rank across completion order, deduplication, barrier rules, ten candidates,
five target sources and the existing video limits. A confirmed lightweight
error may still use the normal browser fallback. Exclude only the affected
candidate when acknowledgement is lost. Build context, titles, timestamps,
source IDs and citations from confirmed survivors. Audit the original search
rows passed into the evidence builder for leakage of excluded candidates.

Proposed latency rule for the reported case: once four usable captures have
settled and the only outstanding work is an optional browser fallback, skip
an undispatched fallback or durably exclude the outstanding attempt and
settle its local task. Proceed without waiting for the 45-second browser
deadline or starting another batch. Distinguish work never started from an
unknown dispatch. Freeze the selected set before model dispatch so recovery
cannot change its input. For fewer survivors retain bounded acquisition and
existing timeouts. Test this rule against an all-success control where the
fifth page contains unique evidence. If evidence quality regresses, revise
the early cutoff before shipping. Never treat four pages as proof of support.

### D. Make the outcome understandable

Carry confirmed, unconfirmed and intentionally skipped counts through
`evidence_coverage.acquisition`, Ask handoff, saved presentation and workspace
reads. Count distinct candidates once. Keep coverage separate from archive
completeness. A complete ZIP can contain a result with limited source coverage.
Read older presentations without assuming missing fields mean failure.

In `portal-svc/portal/templates/retained_home.js` and `retained_stream.js`,
show the same accessible warning during streaming and after reload. For
code-only errors map known codes to safe explanations. For unknown model
outcomes explain that the request may have reached the provider and was
not retried. Keep save failures distinct and Copy usable. Give unrecognized
errors a safe fallback and run reference. Do not expose upstream text,
private URLs or credentials. Test the original code-only failure separately
from the new successful partial result.

## E. Acceptance and release evidence

| Scenario | Required observation |
|---|---|
| Four good captures plus one lost browser acknowledgement | One search, five lightweight calls, one browser dispatch, one ordinary valid synthesis, one saved answer. Four usable sources in rank order. No fifth source in model context, citations, Copy or ZIP. |
| Slow optional browser | With the response held, model dispatch begins before the barrier is released or the browser deadline expires. A late success changes nothing. No orphan local task. |
| No usable pages or only blocked pages | Clear insufficient-evidence result, zero synthesis, no fabricated sources and no bypass of capture restrictions. |
| Mixed failures | Missing lightweight receipt causes no browser retry for that URL. Known errors retain existing handling. Unknown model or search outcome, invalid receipt, lost lease and ledger write failure each fail closed. |
| Crash and reconnect | Interrupt before and after exclusion, model dispatch, handoff and commit. Reconnect SSE, restart workers and race two generations. No duplicate external call, chargeable replay, stale publication or resurrected deletion. |
| Normal and older runs | Compare all-success source order, citation support, abstention, provider counts and fixture latency with 1.2.2. Old policy records remain readable. Deep and v2 controls unchanged. |
| User-visible result | In both Chromium and Firefox use the default portal, disconnect, reopen, copy and download. Verify saved Markdown bytes and cited snapshots, warning persistence and owner isolation. Reads make zero provider calls. |

Run from the checkout with the locked test environment. Use disposable
services for the integration lane and the repository browser workflow for
native journeys. Add the new cases to the required journey inventory so a
skip cannot pass as evidence.

```sh
QA_OUTCOME_PATH=/tmp/gtc-887-unit.json uv run --no-sync pytest -n 0 --no-cov tests/service/test_quick_ask_policy.py
QA_OUTCOME_PATH=/tmp/gtc-887-browser.json uv run --no-sync pytest -n 0 --no-cov tests/browser/test_portal_retained.py
```

Attach the failing baseline, passing paired fixtures, sanitized operation
counts, browser results and timed recovery evidence to the PR. Follow
[ADR-0076](../adr/0076-bound-research-loop-evaluation.md) for comparison.
These tests establish behavior on fixed evidence only. No production replay
or large evaluation pool.

## F. Risk, release and rollback

| Risk | Likelihood / impact | Mitigation and stop condition |
|---|---|---|
| Duplicate dispatch after crash | Medium / critical | Fence every transition. Any replay blocks release. |
| Incorrect citation or missing decisive evidence | Medium / high | Compare held-out fifth-source and contradictory-page cases. Block unsupported answers. |
| Storage failure mistaken for partial success | Medium / critical | Inject failed intent, exclusion and receipt writes. Require zero subsequent model calls. |
| Incompatible recovery after downgrade | Low / critical | Rehearse populated 1.2.2 upgrade, restart and rollback with unresolved captures. Keep compatible readers until work drains. |

Revert A independently if the fixtures are wrong. Before deployment revert
B–D together on a failed gate. Require both CI gates, substantive review,
stock and populated rehearsals and [qualified release images](../runbooks/release-images.md).
Publish the corrective behavior in the 1.2.3 notes. Verify the distributed
image digests and repeat the synthetic portal case against those images.

After an authorized rollout, stop new Ask admissions with
`GROKTOCRAWL_STOP_RESEARCH_ASK=true` on any duplicate dispatch, foreign
read, citation mismatch or loss of saved results. Preserve ledger, database,
archives and credentials. Drain or fence in-flight work. Restore the prior
verified images only after proving reader compatibility, otherwise repair
forward. Verify retained reads, ZIP and unaffected Deep access before
reopening Ask. Never replay an ambiguous operation during rollback.
