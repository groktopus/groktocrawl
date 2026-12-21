# Portal release checks and historical measurements

Revised 2026-12-21 for [ADR-0092](../adr/0092-retain-portal-research.md).
The large live comparison proposed in [#854](https://github.com/groktopus/groktocrawl/issues/854)
and [#863](https://github.com/groktopus/groktocrawl/issues/863) is retired.
This replaces the earlier activation criteria prospectively. All recorded
fixture results and failures below retain their original meaning.

## Release checks

Routine releases require **zero live-provider benchmark attempts**. Use
existing CI with isolated search, acquisition and model services. Exercise
the real application path, browsers and stores. Select cases by affected
behavior. For 1.2.2 run the [full default and upgrade matrix](../plans/release-1.2.2.md#release-evidence)
because the default execution and ownership paths both change.

| Change | Required proof |
|---|---|
| Portal or execution | Run the existing grounded and no-evidence Ask cases and grounded and conflicting Deep cases for affected modes. Verify the expected answer or justified abstention, required facts, citation targets and source fidelity. Preserve the [pinned grader verdicts](../../evals/README.md), including detection of the intentional miscitation. |
| Delivery or persistence | Check both browsers, pending and failed saves, interruption, restart, cancellation, expiry, deletion races and exact saved answer, Copy and ZIP bytes. Never report saved before commit. |
| Identity, defaults or routing | Test two owners sharing a service key, denial of foreign access and mutations, restricted sources, fresh installs and populated upgrades. Reject silent scope changes. |
| Dispatch or recovery | Assert zero provider work on reads and downloads, no extra model work for retention, no replay of ambiguous operations and one fresh run per explicit Run Again, including a lost response and retry. Preserve the original. |

Record the candidate digest, selected cases, failures, timeouts and provider
counts. A missing required case, wrong answer against the fixture, material
citation error, lost result, unexpected dispatch, isolation failure or broken
execution deadline blocks release. Fix and retest. Exercise the five-minute
Deep execution limit with controlled time. Keep existing browser timing and
save-lag reports as diagnostics. Investigate slow cases with traces and add a
focused regression test for a confirmed fault. A noisy fixture percentile
alone cannot establish a production regression or a speedup.

## Focused investigations

For research-loop changes follow [ADR-0076](../adr/0076-bound-research-loop-evaluation.md)
with cases chosen for the changed behavior. Start with a reproducible failure,
a negative control and the smallest relevant replay set. Preserve the baseline,
expected outcome, workload limits and failed attempts. Use existing sanitized
evidence first. Do not make a broad quality, cost or latency claim from a small
sample.

Only investigate live behavior when a specific unresolved question needs it
and the provider use is authorized. Start with one case. Set a stop condition,
time, token and cost limits before dispatch. Cap the entire investigation at
20 live research attempts across modes, versions, retries, failures and
unknown outcomes combined. Stop as soon as the question is answered or any
limit is reached. Never split work into batches to evade the cap. This ceiling
is neither a quota nor a release prerequisite. If evidence remains inconclusive,
report the uncertainty, narrow the claim or improve the offline reproduction.
A known product defect stays open until fixed. Do not expand the pool.

## Isolated incumbent measurement

Runtime parent `5ef7b28f3b263d2173c473756af04a8af61571ab`. Local macOS ARM64,
Python 3.12.11, locked fast-test dependencies, one request at a time, 10
repetitions per case, fresh fixture state for each request. The probe calls
actual portal and v2 route handlers using in-process ASGI. It reuses the
corpus in the existing eval manifest, search twin, LLM twin and pinned scrape
stub, with in-memory evidence retention and no research-memory cache. It
counts HTTP calls to each twin, including the existing Deep LLM readiness
probe. The compatible scenario names add support for structured gap analysis
and provider SSE, leaving the old fixture behaviors and broad verdicts
intact.

```sh
export PYTHONPATH=agent-svc:scraper-svc:llm-svc:slopsearx-fixture:parse-svc:portal-svc:browser-svc:semantic-svc:.
uv run --no-sync python scripts/run_answer_evals.py --selection broad --output-dir eval-out
uv run --no-sync python -m evals.answer_evals.portal_baseline --output eval-out/portal-baseline.json
uv run --no-sync python -m evals.answer_evals.portal_baseline --original-twins --output eval-out/portal-original-twins.json
```

ASGI buffers the upstream response, so the progress column times the agent
emitting the first content-bearing event, including portal request dispatch
before that point. The terminal column times the portal emitting the complete
response containing `done`. Timings are diagnostic milliseconds. The probe
does not load a browser or a proxy over a real network, measure separate
deployment cache strata, or exercise Valkey/PostgreSQL, ZIP or private
identity. It cannot establish production latency.

| Pinned case | First agent progress p50 / p95 (ms) | Portal terminal p50 / p95 (ms) | Search / scrape / model HTTP calls | Completion |
|---|---:|---:|---:|---:|
| Grounded Ask | 2.968 / 10.583 | 6.576 / 15.194 | 1 / 9 / 1 | 10/10 |
| Ask with no evidence | 2.923 / 3.112 | 3.224 / 3.453 | 1 / 0 / 0 | 10/10 |
| Grounded Deep | 4.912 / 7.298 | 7.493 / 10.130 | 1 / 1 / 4 | 10/10 |
| Deep with contradictory evidence | 5.056 / 6.510 | 7.622 / 9.838 | 1 / 2 / 4 | 10/10 |

All 40 compatible runs matched the expected scenarios and applicable graders.
The broad eval matched its pinned baseline across all 12 cases, including the
deliberate miscitation failure. HTTP call counts include unsuccessful scrape
attempts against the bounded fixture source set. The no-evidence and
contradictory outcomes are expected abstentions.

The original twins trial is deliberately retained: only the empty-evidence
Ask passed (10/10). The grounded Ask case failed 10/10 because the original
scenario returned JSON when the route required a provider stream ending in
`[DONE]`. Both original Deep cases failed 10/10 when the stream's gap
analysis received unstructured output. These observations identify fixture
incompatibilities. The original-twins command writes its report and exits
nonzero. The broad pinned eval remains the incumbent quality control.

## Paired retained portal fixture before bounded replay

Revision `6f32019b2590eca7292204315972297e8f2caa8e`. The host was macOS
ARM64 with Python 3.12.11 and disposable loopback Valkey 9.1.2. The portal,
agent and provider twins communicated over loopback HTTP. The native retained
worker used its real Valkey ledger and the storage service test's in-memory
PostgreSQL authority. Native PostgreSQL startup on this host was blocked by
exhausted system shared-memory identifiers. The timed CI job uses disposable
native PostgreSQL and Valkey alongside the Firefox and Chromium journeys.

There were five sequential pairs per frozen case. Order alternated between
incumbent first and retained first. The incumbent used the portal's
`/ask` and `/ask/deep` SSE routes. The retained arm used owner-scoped
admission and the portal UI's workspace, event replay and status polling
schedule. The timer starts before HTTP submission and ends when the complete
usable answer reaches the client, including the saved answer read for the
retained arm. Fixture grading and exact retained-evidence reads run outside
the usable answer time. Each retained trial confirms those evidence reads
dispatch zero provider calls.

| Frozen case | Incumbent first content, p50 / p95 (ms) | Retained first content, p50 / p95 (ms) | Incumbent usable answer, p50 / p95 (ms) | Retained usable answer, p50 / p95 (ms) |
|---|---:|---:|---:|---:|
| Grounded Ask | 43.8 / 59.9 | 239.1 / 240.1 | 71.6 / 111.9 | 239.1 / 240.1 |
| Ask with no evidence | 40.4 / 43.6 | 56.4 / 79.1 | 40.4 / 43.6 | 56.4 / 79.1 |
| Grounded Deep | 66.0 / 95.6 | 464.4 / 476.8 | 87.7 / 115.4 | 464.4 / 476.8 |
| Deep with contradictory evidence | 67.9 / 68.9 | 463.3 / 465.2 | 89.3 / 92.0 | 463.3 / 465.2 |

All 40 attempts passed the applicable frozen graders. Each arm had ten
grounded answers and ten justified abstentions. Earlier retained events
carried workflow stages. The first event or response with source or answer
content in those trials was the completed answer. The fixed UI polling
schedule adds visible latency when a worker finishes between polls. Ask's
fixture latency exceeded the incumbent in both cases. Deep's native
admission-to-publication interval before the retained HTTP read was
97.5 / 110.3 ms for the grounded case and 136.6 / 207.1 ms for the
contradictory case.

| Frozen case | Incumbent calls per attempt, search / scrape / browser / generation / readiness | Retained calls per attempt, search / scrape / browser / generation / readiness |
|---|---:|---:|
| Grounded Ask | 1 / 5 / 4 / 1 / 0 | 1 / 5 / 4 / 1 / 0 |
| Ask with no evidence | 1 / 0 / 0 / 0 / 0 | 1 / 0 / 0 / 0 / 0 |
| Grounded Deep | 1 / 1 / 0 / 3 / 1 | 3 / 1 / 0 / 3 / 0 |
| Deep with contradictory evidence | 1 / 2 / 0 / 3 / 1 | 3 / 2 / 0 / 3 / 0 |

Call counts include unsuccessful acquisition requests. The Ask fixture
exercised retention with no additional model dispatch. The Deep fixture
used the native recorded planner, construction and review calls. An
earlier contradictory fixture wrongly marked the publishable description
of the disagreement as itself contested. The publication gate declined
that draft on all five attempts. The corrected fixture records the
disagreement as a source-supported observation and preserves the contested
price alternatives in the reviewed result.

The [Portal Browser Tests workflow](../../.github/workflows/portal-browser-tests.yml)
runs `tests/browser/portal_profile_qualification.py` against the disposable
native stores and uploads the aggregate `portal-profile-timing-evidence`.
It includes the tested revision, case digests, usable counts and timings,
terminal failure classes, and provider call counts. Unusable observations
rank after usable ones. Fixture measurements exclude browser paint, live
model latency and token economics.

## Bounded replay follow-up

Revision `8723d023fea7a241836ad6ba5b73112273fab555` used the same cases,
pair counts, loopback HTTP, real Valkey and simulated PostgreSQL authority.
Both profiles requested up to 800 ms of event replay wait, using the
portal UI's schedule. The client opens one immediate cursor-based follow-up
if the first replay quickly advances. It applies time spent replaying to
the existing status polling schedule and requests the saved workspace
immediately after a terminal event. The agent waits only for an active
local worker when there are no unread events.

| Frozen case | Incumbent usable answer, p50 / p95 (ms) | Retained before bounded replay, p50 / p95 (ms) | Retained with bounded replay, p50 / p95 (ms) |
|---|---:|---:|---:|
| Grounded Ask | 71.4 / 99.3 | 239.1 / 240.1 | 203.9 / 205.3 |
| Ask with no evidence | 42.0 / 44.5 | 56.4 / 79.1 | 57.6 / 85.7 |
| Grounded Deep | 86.6 / 93.9 | 464.4 / 476.8 | 142.0 / 147.8 |
| Deep with contradictory evidence | 83.8 / 126.7 | 463.3 / 465.2 | 173.3 / 177.2 |

All 40 attempts passed the same graders with unchanged provider call counts.
No Deep result required a status read in the updated trials. Deep's
admission-to-publication times were 113.8 / 116.0 ms for grounded answers
and 146.1 / 147.6 ms for the contradictory cases. Grounded Ask received
two quick progress replays in each trial and then checked status on its
paced schedule before reading the saved answer. Four empty-evidence Ask
trials completed on the initial workspace read. First retained content
was the completed answer in all updated trials.

The before and after columns are diagnostics from separate fixture runs.
They show the reduction in time spent waiting for the next status poll on
these fixtures. Timeout, cursor handling, cross-owner denial and reader
cancellation were checked separately. None of the timing observations
qualify as held-out promotion evidence.

## Ask cursor follow-up

Revision `8ee1466edbf5afb9c2240739cceeeeae3e1788cf` reran the same paired
fixture. An owned, locally executing Ask can now use the same bounded wait
after a valid replay cursor even when more progress has arrived. This lets
the second replay return progress and completion together. The initial
replay still returns available progress immediately, and the wait leaves
the worker running if the reader disconnects or the wait expires.

| Frozen case | Incumbent usable answer, p50 / p95 (ms) | Retained usable answer, p50 / p95 (ms) |
|---|---:|---:|
| Grounded Ask | 70.0 / 84.2 | 108.9 / 118.4 |
| Ask with no evidence | 40.5 / 45.8 | 54.2 / 111.1 |
| Grounded Deep | 86.1 / 115.9 | 133.6 / 159.9 |
| Deep with contradictory evidence | 87.1 / 90.3 | 175.5 / 222.4 |

All 40 attempts passed the frozen graders with unchanged provider call
counts. All five grounded retained Ask attempts delivered after two
replays and two workspace reads, with zero status polling requests.
Grounded Ask's time from admission to publication was 83.7 / 90.1 ms.
The preceding fixture run observed 203.9 / 205.3 ms to deliver that
answer to the client.

### Historical decision

Both modes were held under the earlier criteria. Ask exercised successful
publication and abstention with unchanged provider counts. Deep exercised
audited publication and source-backed abstention. No paid calls or live
promotion measurements were performed. Apply the release checks above to
new candidates. See the [capability map](../plans/portal-retained-research-contracts.md)
and [rollback runbook](../runbooks/portal-retained-research-rollback.md).

## Fast Ask timing contract

Retain the combined submit-to-saved-and-usable endpoint as
`max(usable_answer, saved_ack)`. Collect independent milestones from the
same submit. First content is the first painted content-bearing source or
answer, including a justified abstention. Usable answer requires the
validated complete answer, rendered citations where applicable and usable
Copy. The browser timestamps are rendering-opportunity estimates from a
second animation frame on a visible document. Verify the cited answer
against the frozen graders and exercise Copy outside the measured milestone.
Saved acknowledgement is the point at which the portal can acknowledge a
committed saved result. Save lag is `max(0, saved_ack - usable_answer)`.
Report ZIP action eligibility separately from the first observed available
archive after explicit export request. Record export request time so the
download generation interval can be analyzed independently of delivery.

The browser clock is monotonic. The server records its own durations for
admission, bounded Ask execution including provider operations, publication
and the durable write. On the incumbent the durable write is the committed
publication, so these nested intervals must not be added together. Browser
Resource Timing measures same-origin replay, status, and workspace requests.
These durations include transport and processing and may overlap. Correlate
inside the fixture by run ID and drop IDs from the report. Server observations
require `GROKTOCRAWL_PORTAL_TIMING_FIXTURE=1` for the isolated fixture.
Keep queries, source text, tokens, URLs and owner identifiers out of timing
records.

Report first content, usable answer and save lag independently. Include
no-evidence cases, saturation, failures and timeouts in the report.

The browser A/A diagnostic uses the frozen grounded Ask and no-evidence
Ask cases. It runs five order-balanced pairs per case per browser with fresh
owner contexts and identical server paths. The browser, fixture providers,
Valkey, PostgreSQL and private ZIP destination are real components in the
loopback CI test. The application processes remain warm. These runs estimate
sequential fixture noise and do not constitute the held-out cold/warm,
saturated or live-provider panel. Use the separate portal profile timing
artifact for the unchanged HTTP incumbent comparison.

Run in the environment used by the **Portal Browser Tests** workflow after
initializing its disposable `portal_fixture` database.

```sh
uv run --no-sync pytest tests/browser/portal_browser_timing.py --no-cov -n 0
```

The workflow uploads `portal-browser-aa-evidence` with per-attempt
durations, p50/p95, paired differences, fixture digests, completion failures,
provider call counts and tested revision for Chromium and Firefox.

## Fast Ask browser comparison

The Fast Ask comparison uses the same two frozen Ask cases and browser engines
as the A/A measurement. Five pairs alternate between the real fresh v2
fallback and enabled direct Ask with background save. Each attempt starts with
a fresh owner context and the same loopback twin configuration. The candidate
must use the owner-scoped direct response, preserve the fixture citation
mapping and provider call counts, and deliver a saved archive with the exact
Copy bytes. A separate candidate attempt per case occupies both actual save
worker permits and releases them after Copy. A watchdog releases the permits
after ten seconds so a slow-path regression can still produce diagnostics.

The fixture uses an 18-second observation deadline per attempt. The workflow
uploads `portal-fast-ask-comparison-evidence` with first content,
first source rows, usable answer, save acknowledgement and export measurements.
The report includes censored attempts, paired raw observations, p50/p95 ratios,
absolute save lag and a fixture-target verdict. The browser's one-frame timing
resolution and loopback latency can dominate relative percentages. Latency
thresholds in this fixture report are diagnostic. Citation, provider,
transport, archive and save-queue assertions gate the fixture run.
