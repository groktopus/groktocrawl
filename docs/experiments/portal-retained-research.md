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
