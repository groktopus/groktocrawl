# Portal research qualification and incumbent baseline

Tracking [#854](https://github.com/groktopus/groktocrawl/issues/854) and rollout
[#863](https://github.com/groktopus/groktocrawl/issues/863). The coordinating
maintainer owns the criteria and promotion decision. The criteria below were
frozen before changes to research execution. Follow
[ADR-0076](../adr/0076-bound-research-loop-evaluation.md) and retain the existing
[answer evaluation suite](../../evals/README.md) and canonically pinned verdicts.

## Comparison contract

**Hypothesis.** Both modes can save and reopen the exact answer and
permitted evidence with zero provider work during reads. Retained Ask can
complete without a material latency or quality regression or extra model work
for durability. Deep can meet the durable time budget and preserve grounded
coverage. A violation of any hard invariant disproves the applicable
promotion claim.

**Fixture requirement.** Match the broad pinned grader verdicts exactly,
including the intentional miscitation failure, and pass both portal fixture
cases per mode in the ASGI measurement profile. Runtime candidates must also
pass API, owned-store, two-browser and interruption cases. The fixture
evaluation confirms transport, task mechanics and deterministic grading. Live
provider behavior needs a separate comparison.

**Live comparison unit.** For each mode use 420 held-out question/site clusters
with three baseline/candidate pairs each in cold and warm strata. Test at
concurrency one, counterbalance baseline/candidate order, and resample clusters
with their repeated pairs together. Use separate held-out questions and sites,
unavailable to candidate authors, with the panel assigned before testing.
Cover grounded single-source and multi-source cases, conflicting/insufficient
evidence, and source restrictions where both arms support them. Measure new
acquisition in both strata. Cold starts with fresh worker/client connections
and empty acquisition caches. Warm repeats a preregistered seeded service and
cache condition without answer replay. Record started attempts, any leakage,
timeouts and exclusions. If a mode adds a control unavailable on the incumbent,
prove its semantics as a categorical capability case rather than treating it
as paired performance data.

**Comparison environment.** Match query, allowed corpus/receipts, model and
sampling configuration, deployment resources, limits on equivalent operations
and concurrency. Freeze the fixture and evaluator digests, exact revisions,
environment and budgets before measurement. Pin model/provider and evidence
settings to separately authorized infrastructure. Retain sanitized usage and
aggregate timings only. Stratum, planned sample size and denominators form
part of the evidence. Unknown provider outcomes remain in the attempted count.
If source drift or mismatched prerequisites undermine pairing, mark the
comparison inconclusive. Budget 1,260 attempts per arm per stratum,
2,520 per arm in each mode. Resource and payment authorization are separate
operator decisions. There were no paid probes in PR 1.

**Timing.** Measure from portal submission to first meaningful content-bearing
progress and to a complete usable answer with correct citations and the
candidate's saved-result acknowledgment. Include portal and required store
overhead and report p50/p95 by mode and stratum. A placeholder or HTTP status
does not count as progress. Report terminal failures by class and elapsed
time. Use observation deadlines of 180 seconds for Ask and 300 seconds for Deep
from submission in both arms. Treat a run with no usable answer by the frozen lane deadline as
deadline-censored for availability and rank it after every usable latency;
a censored p95 cannot support promotion. Preserve completion counts. Benchmark
Ask against the current fresh portal `/v2/answer` stream, Deep against the
current fresh `/v2/agent` stream. Deep also reports time from durable admission
to terminal state against policy's five-minute execution deadline.

**Decision rule.** For each mode, report paired effect sizes with simultaneous
one-sided 95% bounds across its primary comparisons and predeclared slices.
Partition the panel into three disjoint groups of 140 clusters each
(single-source, multi-source and conflicting or insufficient evidence).
Use a Bonferroni tail probability of 0.05/36 for each bound, covering four
quality measures across both strata for the full panel and three groups,
plus four Ask latency comparisons. Use the same conservative cutoff for Deep.
Count a cluster as adverse if any repeat worsens the relevant discrete outcome.
With zero adverse clusters the exact upper bounds are
`1 - (0.05/36)^(1/n)`, or 1.55% overall and 4.59% per group. The initial
100-cluster proposal could not clear 2% even with zero adverse cases.
This correction precedes any live measurements and grants no spending authority.
Use cluster bootstrap with order blocks retained and a fixed seed recorded
before execution. For discrete rare events, also check conservative exact
one-sided bounds for adverse cluster discordance. An all-ties bootstrap does
not establish arbitrarily small regression. Missing labels, disputed support
or wide intervals mean hold. Report absolute seconds against Ask's 1–3 second
design goal. Deep has its own deadline and quality gate.

| Measure | Required result |
|---|---|
| Ask usable completion latency | Simultaneous upper bound of candidate/incumbent p50 and p95 ratios at or below 1.10, cold and warm separately. |
| Deep execution deadline | All admitted runs respect the five-minute execution deadline to the terminal decision. Report complete usable answer latency against the incumbent separately. |
| Both modes' completion, required-fact coverage, citation support and source fidelity | Upper bound on paired decline at most 2 percentage points overall and 5 points in each preregistered slice. Calibrated blind reviewers use frozen evidence, citations and required facts. Count justified abstention separately from execution failure. |
| Severe errors | Any materially false high-impact claim, materially misleading source omission or wrong-source citation for a material claim blocks. |
| Ask work | No planning/review for retention and no additional model calls for retention. Report all search, scrape, browser, readiness and model operations, retries, tokens, and normalized serving cost. |
| Both modes' hard invariants | No foreign data or mutations, no unsafe source scope substitution, no ambiguous provider replay, no repeated dispatch on lost admission responses, zero provider calls on reads/downloads, exact durable publication, and Copy/ZIP byte equality. |

Include pending, running, complete, abstained, failed, expired, deleted and
unknown states. Inject disconnect, restart, interrupted commit, cancellation,
download/delete races and two owners sharing one service key. A successful
Run again spends work exactly on that explicit admission, including
transport retry with the same key, and preserves the previous answer and ZIP.
Run candidate and combined composition against the same untouched incumbent.
A quality or ownership failure cannot be averaged away by latency. Approval
of candidate implementation leaves per-mode staging and activation decisions
with the maintainer.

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
identity. It cannot establish the production latency gate.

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
model latency, token economics and the independent cold/warm held-out
panel.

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
answer to the client. The held-out promotion criteria remain in effect.

### Activation decision

| Capability | Decision and evidence |
|---|---|
| Retained Ask admission | **Hold.** The paired fixture exercised successful publication and abstention with the same provider calls as the incumbent. Promotion requires the frozen held-out Ask latency bounds and quality evidence. |
| Retained Deep admission | **Hold.** The paired fixture exercised audited publication and a source-backed abstention. Promotion requires the held-out Deep quality and five-minute terminal-window evidence. |
| Retained history and whole-run ZIP | Follow the independent owner, storage, expiry and archive checks in the [capability map](../plans/portal-retained-research-contracts.md). Use the [rollback runbook](../runbooks/portal-retained-research-rollback.md) to close admissions while preserving authorized reads and draining compatible workers. |

The maintainer owns each activation decision. No paid calls or live
promotion measurements were performed.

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

Use the existing held-out panel, strata, censoring, provider accounting
and quality requirements for promotion. The independent Ask proposals
require the upper bounds on both p50 and p95 ratios against fresh v2 to be
at most 1.10 for first content and for usable answer, in both cold and warm
strata. Use simultaneous one-sided 95% bounds with Bonferroni correction
across these eight latency comparisons, four existing usable-latency
comparisons shared with that contract, and the existing 32 quality
comparisons (40 distinct comparisons). The separate proposed save criterion
is p95 lag at most five seconds under normal load, with any missing save an
unsuccessful observation. Include no-evidence and background-saturation
results, report Deep independently, and preserve the original combined
qualification. Failed and deadline-censored attempts remain in denominators.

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
transport, archive and save-queue assertions gate the fixture run. Live
qualification still uses the held-out contract above.
