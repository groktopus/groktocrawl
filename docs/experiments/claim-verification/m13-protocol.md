# Milestone 13 claim challenge benchmark

This protocol qualifies the isolated candidate for a maintainer decision on
opt-in deep research through `POST /v2/agent` and job polling. Record one approved
revision of this protocol and a sealed run manifest before collecting decision
results. A development run can validate the harness. The decision requires
untouched cases and exact baseline and candidate revisions.

Read [ADR-0076](../../adr/0076-bound-research-loop-evaluation.md) for the research
evaluation contract and the [W12.3 protocol](w12.3-protocol.md) for the precedent
for blinded, source-bound verdicts. W12.3 supplies fixed-packet evidence. This
benchmark measures discovery separately and tests the combined job boundary.

## Three comparisons

| Comparison | Control | Treatment | What it measures |
| --- | --- | --- | --- |
| Fixed-packet interpretation | Frozen incumbent assessment | Blinded verifier on the same claim, obligation and permitted packet | Effect of the verifier given identical evidence |
| Matched discovery | Ordinary gap follow-up | Targeted claim follow-up | Effect of query targeting at equal search and acquisition allowances |
| Deep job | Untouched deep job | Planner, targeted retrieval, verifier and candidate renderer | Effect on the final report, side effects, latency and serving cost |

For matched discovery, give both arms the same first-pass captures and the same
follow-up ceilings for queries, fetch attempts, credits and elapsed time. Run
the same verifier after either retrieval arm and measure decisive evidence
before grading the verdict. Count failed calls and actual charges. A cache hit
does not restore an allowance for API calls that were already attempted. Record
cache state and preserve blocked and timed-out retrievals. Counterbalance arm
order and keep their mutable stores separate. Freeze the query policy and source
eligibility rules before collecting results. A deterministic replay establishes
harness parity. Record a matched open-web round separately to qualify live
discovery. Retain timestamped source snapshots or permission-safe references
and record variability across its paired observation windows.

## Cases and adjudication

Use at least 36 distinct paired decision cases per comparison, including at
least 12 false or overbroad claims, 12 supportable claims, and 12 genuinely
unresolved cases. Include at least six high-consequence false-accept controls
and 12 cases with known eligible decisive counterevidence in the discovery
comparison. Explicitly tag recency, scope, common origin, blocked sources and
source instructions. Repeat consequential cases in a predeclared order. Count
unique cases separately from repetitions. Keep any development fixtures out of
the decision set.

Establish reference judgments independently of the candidate and identify
decisive passages, acceptable narrowed wording and origin relationships in
advance. Store the labels outside the candidate's input and tool reach. Use
blinded paired assessment of rendered reports. Preserve the original scores
and adjudicated outcomes. Review critical cases and disagreements in a second
recorded pass. When the maintainer authorizes a single reviewer, record that
decision, keep the same review artifacts, and disclose the single-reviewer
limitation with the results. Freeze reference judgments before the reviewer
sees candidate outputs. A shared origin contributes only once to independent
source counts.
For live sources, grade against the recorded evaluation cutoff. Record verified
availability changes with reasons.

## Decision rules

All rates use assigned eligible cases as denominators. Report counts and
denominators, paired differences, and uncertainty by case. Use a paired 95 percent interval, resampling by case so repetitions stay
together. Freeze the resampling method, count, and seed in the manifest. Report rates for each protected slice
and the combined set. A failed or missing verifier cannot earn support, decisive
evidence recall or correct abstention. A failed treatment on a supportable
claim counts against true-claim retention. Report the fraction of assigned
pairs with a terminal, gradable result in both arms separately.

| Gate | Requirement |
| --- | --- |
| Discovery | At least a 10 percentage point gain in decisive-evidence recall over ordinary follow-up, with equal ceilings and no more than a five-point drop in recall of decisive supporting evidence |
| Interpretation and combined job | Treatment makes fewer false acceptances than control and reduces them by at least 20 percent relative when the control has at least five false acceptances. True-claim retention and correct abstention each decline by at most five percentage points |
| Hard failures | Zero candidate critical false acceptances and zero observed violations of publication authority, isolation, source access, or authorized egress. An unavailable verdict never promotes a claim |
| Reliability | At least 90 percent of assigned pairs have terminal output that is gradable in both arms. Retain all failures and explain every exclusion |
| Serving budget | The p95 of paired end-to-end latency differences is at most 45 seconds on the deep jobs. The isolated treatment uses at most two planner completions (one before and one after first-pass acquisition) and two verifier completions per job. Account for all attempts, charges and retries. Mean recurring billed cost per attempted job rises by no more than 25 percent at frozen provider prices |

The release decision is HOLD if the control has too few false acceptances to
assess the required improvement, the sample is inadequate, applicable bounds
cannot be checked, or uncertainty crosses a protected regression tolerance.
A hard failure or measurable threshold breach yields NO-GO. There is no
promotion based on a single demo, a fixed-packet win, or an unscored run.
Any protocol amendment must be visible, with its rationale and a fresh
untouched decision set before reevaluation.

## Run custody and release evidence

- Before measurement, record commits and image digests, admitted endpoints, the
  model and provider actually used, prices, cache policy, exact arm budgets,
  case and scorer digests, reference custody, SLI definitions, isolation checks,
  ordering, repeats, and exact commands. Commit the manifest with sanitized
  references or record its digest in the release tracker.
- Use disposable services and approved public or synthetic material. Verify
  that the shadow marker is absent from ordinary responses, events, memory,
  callbacks, exports, and telemetry payloads. Keep source bytes and raw outputs
  in scoped storage and record the retention owner, deadline, and deletion path.
- Publish a safe summary with gate results, paired records or their permitted
  references, critical misses, disagreements, availability failures, provider
  usage, cost, endpoint parity and rollback evidence. Link it to the
  [benchmark issue](https://github.com/groktopus/groktocrawl/issues/762) and
  [release tracker](https://github.com/groktopus/groktocrawl/issues/765).

When repeated component trials capture different first passes, freeze their
digests in `first_pass_by_repetition` in allocation order. Each entry carries
its own admitted search and fetch ceilings for matched discovery. Use one
shared allocation only when all repetitions share that exact input and
allowance. An isolation, scope, egress or publication violation in either arm
disqualifies the comparison.

## Running a single isolated arm

Use a disposable environment with network policy applied outside the candidate
process. Prepare a JSON case from retained first-pass captures with the
`ShadowJob` fields and the frozen run allocation. Configure the planner and
verifier explicitly using `GROKTOCRAWL_SHADOW_PLANNER_URL`,
`GROKTOCRAWL_SHADOW_PLANNER_MODEL`, `GROKTOCRAWL_SHADOW_VERIFIER_URL`,
`GROKTOCRAWL_SHADOW_VERIFIER_MODEL`, `GROKTOCRAWL_SHADOW_VERIFIER_ROUTE`, and
`GROKTOCRAWL_SHADOW_VERIFIER_RESOLVED_MODEL`. Set the corresponding
`GROKTOCRAWL_SHADOW_PLANNER_KEY` and `GROKTOCRAWL_SHADOW_VERIFIER_KEY` if the
approved routes require credentials. Point `GROKTOCRAWL_SHADOW_SEARCH_URL` and
`GROKTOCRAWL_SHADOW_SCRAPER_URL` at the isolated services. The command takes
these addresses explicitly and has no default route or datastore.

The isolated planner uses `json_object` by default. For a provider route that
supports strict JSON Schema responses, set
`GROKTOCRAWL_SHADOW_PLANNER_RESPONSE_FORMAT=json_schema`. Rehearse that route
with synthetic inputs before using it for a decision run. Both modes validate
the same planner record and use a single model attempt.

```bash
mkdir -m 700 shadow-receipts
uv run --no-sync python scripts/run_m13_claim_shadow.py \
  --case approved-case.json --receipt-dir shadow-receipts
```

To rehearse a strict verifier format that assigns one role to each admitted
passage, set `GROKTOCRAWL_SHADOW_VERIFIER_RESPONSE_FORMAT=json_schema_passage_roles`.
Use a disposable route that supports this schema. Version 2 separates supporting,
contextual, contradicting, and unused passages, and supplies known issue provenance
with the excerpt. Supporting verdicts keep supporting citations. A verdict that
cites only context for support is recorded as insufficient. An issue’s proposed
version or milestone cannot establish the release scope of a supported claim.
An applicable direct observation can still supply version evidence. Missing, unknown, or
repeated labels fail validation. Earlier normalized receipts remain readable.

Use `--reuse-plan-from fixed_packet` to reuse that arm's completed plan for the
same allocated case and first-pass input. The arm records retained bytes,
offsets, receipts, budget reservations, and provider-reported token usage in
the private directory. The command refuses a second dispatch for the same
case and arm. Treat an intent without a receipt as an interrupted trial and
retain it for adjudication. A recorded result can be partial or unresolved.
Its status is not a benchmark verdict.

Verifier prompt version 3 asks whether the admitted evidence establishes each
material qualifier, including exclusions and preconditions. Both fixed-packet
arms receive the same ordered passage labels and source text. The verifier
resolves labels back to the stable passage IDs before writing a receipt. An
explicit contradiction label counts as a citation even when it appears only
in the contradiction list. Unknown or duplicate labels within a list fail
validation. A supported verdict that also cites direct counterevidence becomes
indeterminate. Record the prompt version before a fresh live comparison.

## Independently frozen component claims

A future work order may freeze a label-free working claim for each case before
any decision output is inspected. This permits the fixed-packet and matched
discovery comparisons to measure their respective components even when the
combined job's planner proposes no claim. The claim and its evidence
obligations are experimental inputs, not reference judgments: they do not
assert that the claim is true or permit publication. Record their source,
construction method, review limitations and digests in the decision record.
Do not include verdicts, reference answers or grader annotations in these
component inputs.

The combined worker receives only its ordinary question and allocation. Keep
the component claim outside its mounted inputs until that worker terminates.
Deliver the sealed claim only to the disposable component worker. The work
order may reuse the combined job's captured first pass or budget a separate
preparation run with `preparation_search_limit`. Bind the claim to the
retained captures and use the same claim and input for both fixed-packet arms
and both discovery arms. When preparing separately, record those provider
attempts and keep them outside the serving comparison's latency and recurring
cost. The end-to-end pair still uses its own assigned acquisition. Missing or
altered claims, captures, packets, budgets, and receipts remain unavailable.

Continue to score the combined job separately, including empty plans, failed
jobs and unverified output, against all allocated cases. Preserve all existing
sample, reliability, safety, quality, cost, latency and confidence gates.
This is a new comparison design: record the amendment before execution, retire
exposed development cases and sites, and freeze a fresh decision set and
execution manifest. No result from an earlier stopped decision is upgraded.

## Preparing the common first pass

Use `--prepare-baseline` with a `claim-baseline-allocation/1` JSON input. Set
`GROKTOCRAWL_SHADOW_BASELINE_URL` and `GROKTOCRAWL_SHADOW_BASELINE_MODEL` to the
qualified incumbent model route and `GROKTOCRAWL_SHADOW_BASELINE_KEY` if that route
requires a credential. This uses the same explicitly configured search and
scraper as the experiment. The allocation specifies the total ordinary-run
search, scrape, and time ceilings and the follow-up allowance. The prepared
receipt contains the ordinary result and gap queries, the first-pass captures
taken before filtering, and the remaining search and scrape allowance.

```bash
uv run --no-sync python scripts/run_m13_claim_shadow.py \
  --prepare-baseline --case approved-allocation.json --receipt-dir shadow-receipts
uv run --no-sync python scripts/run_m13_claim_shadow.py \
  --prepared-arm ordinary_followup --case approved-allocation.json --receipt-dir shadow-receipts
uv run --no-sync python scripts/run_m13_claim_shadow.py \
  --prepared-arm targeted_followup --case approved-allocation.json --receipt-dir shadow-receipts \
  --reuse-plan-from ordinary_followup
```

Use the same prepared receipt and planner result for the matched arms.
Alternate their execution order across trials. A preparation with no
eligible first-pass captures is retained as an unavailable trial. This
command exercises the research loop directly. Separately qualify the combined
job at the public create-and-poll boundary.

A fresh work order may explicitly set `reuse_combined_first_pass: true`.
In this mode the combined candidate seals the ordinary research leg's first-pass
captures and gap queries before either discovery arm runs. Copy only its private
`component-baseline` receipt into the component receipt directory. Step 1 reads
that allocation-bound receipt and dispatches no providers. If the captures or
gap plan are unavailable, record a missing component result. A recorded empty
gap plan remains valid. Both discovery arms get the same captures, independently
metered follow-up allowances, and the existing counterbalanced order.

A work order using the combined first pass can also opt into
`reuse_combined_claim_plan: true`. Its retained first-pass receipt carries
the combined job's admitted claim plan. Fixed-packet preparation rechecks the
planner input digest against its own reconstructed evidence before using
the plan, and both discovery arms reuse that same prepared plan. No component
planner call replaces a missing or invalid plan. The combined job retains its
original planner and verifier accounting. Record this dependency in the
work order before freezing the decision.

Record this reuse before freezing a fresh decision set. The component comparisons
share acquisition input with the combined candidate, so their results are related
within a case. Preserve case-level resampling and report the acquisition charge
on the combined job's ledger. A reuse work order has no separate
`preparation_search_limit`.

## Materializing the isolated work order

Use a private `m13-shadow-work-order/1` JSON document. Supply `purpose`
(`calibration` or `decision`), `scope_id`, `policy_version`,
`source_cutoff`, `isolation_receipt_digest`, `baseline_revision`,
`candidate_revision`, `total_searches`, `total_credits`, `deadline_ms`,
and the `followup` caps (`search_queries`, `fetch_attempts`, `scrape_credits`,
`model_attempts`, `elapsed_ms`). Each `cases` item has an opaque
`case_id` (`m13-` followed by twelve lowercase hex digits), a `question`,
and `repetitions`. Decision allocations also require a
`reference_freeze_digest` and at least 36 distinct cases. Keep reference
judgments in separate custody. Verify the isolation and reference digests
against the approved records before dispatching a decision allocation.

```bash
uv run --no-sync python scripts/prepare_m13_work_order.py \
  --work-order approved-work-order.json --launch-dir private-launch
shasum -a 256 private-launch/launch.json
uv run --no-sync python scripts/run_m13_claim_shadow.py \
  --launch-dir private-launch --launch-sha256 "$APPROVED_LAUNCH_SHA256" \
  --trial m13-000000000001-01 --step 1
```

The materializer makes no provider calls. Record the manifest digest in the
approved run record and use it for each invocation. Run the listed steps in
order. At step 2, first use `--prepare-fixed` to save the common plan and
serialized packets without asking either model for a verdict. Then call step 2
with and without `--fixed-control` in the order declared by
`fixed_control_first`. Both arms read the saved packets. The two discovery
arms also alternate order and reuse the saved plan. The command binds the candidate checkout and
case bytes and stores all receipts under the private launch directory. Keep
the original directory across interruptions so the dispatch records survive.
The incumbent commit identifies the separate deep-job comparator. This launch
collects the common first pass from the verified candidate checkout's ordinary
path. Run and qualify the incumbent and candidate deep jobs separately at the
create-and-poll boundary.

## Measuring the paired HTTP jobs

Give the disposable incumbent and combined candidate distinct loopback ports and
enforce namespace, egress and storage isolation before issuing a job. Set their
individual API authentication in `GROKTOCRAWL_M13_CONTROL_API_KEY` and
`GROKTOCRAWL_M13_TREATMENT_API_KEY`. Configure both jobs to the admitted model,
search policy, deadline and ceilings. The combined candidate must already
activate the experimental composition in its disposable instance.

```bash
uv run --no-sync python -m scripts.run_m13_deep_pair \
  --launch-dir private-launch --launch-sha256 "$APPROVED_LAUNCH_SHA256" \
  --trial m13-000000000001-01 --control-port 18080 --treatment-port 19080
```

The command checks both reported revisions, submits each allocated deep job
once in counterbalanced order, and saves the admission, terminal response and
create-to-poll time privately. A retained reservation prevents redispatch when
a job may already have started. Reconcile incomplete admissions against the
disposable job stores. Confirm image and configuration digests outside the
process. Collect provider usage, egress and side-effect evidence separately
before grading the sealed pairs.

### Starting the combined candidate

Start the candidate against the disposable Valkey, search, scraper and model
services defined in the isolation receipt. Set a trial-specific `API_KEY`,
disable output destinations, and configure the provider routes described above.
Give ordinary research and the challenge separate shares of the common search,
scrape and elapsed-time ceilings. Allow one challenge planner call and at most
two verifier calls.

```bash
uv run --no-sync python -m scripts.serve_m13_candidate \
  --launch-dir private-launch --launch-sha256 "$APPROVED_LAUNCH_SHA256" \
  --trial m13-000000000001-01 --port 19080
```

This standalone loopback process serves the sealed request through the normal
create-and-poll job coordinator. The candidate uses the retained first pass for
targeted retrieval and places its checks ahead of the preliminary synthesis.
An unassessed candidate job fails without publishing a checked answer. The
private `combined-<trial>` directory retains the challenge packet, assessment
and provider-call receipts. Keep it across interruptions. Start the untouched
incumbent separately and use the paired collector to run the assigned order.

### Recording model costs for the two HTTP arms

Use one fresh owner-private meter ledger per attempted arm. Configure the
meter process with `GROKTOCRAWL_M13_PROVIDER_URL`,
`GROKTOCRAWL_M13_PROVIDER_KEY`, and a distinct disposable
`GROKTOCRAWL_M13_METER_KEY`. Give the benchmark worker the disposable key and
the meter's loopback base URL ending in `/v1`. Apply the same route and
network path to each arm. Freeze the admitted model names and call ceiling
with the trial allocation.

```bash
mkdir -m 700 private-ledger
uv run --no-sync python -m scripts.run_m13_provider_meter serve \
  --ledger private-ledger --port 19101 --model "$ADMITTED_MODEL" \
  --max-calls "$APPROVED_CALLS"

uv run --no-sync python -m scripts.run_m13_provider_meter summarize \
  --ledger private-ledger
```

The ledger binds dispatch attempts to gateway call IDs, reported costs and
token totals. It stores no request or response bodies. A missing or duplicate
charge receipt leaves the model cost unknown. Reconcile the reported model
charges with the frozen provider configuration and include any separately
charged search or acquisition in the paired serving-cost evidence. Retain
incomplete attempts and their receipts for the dossier.

### Running in private containers

Build `deploy/m13-benchmark/Dockerfile` from a Git archive of the exact
candidate. Pass the candidate commit and tree as `M13_REVISION` and
`M13_SOURCE_TREE`. Pass the pinned agent image as `BASE_IMAGE` after checking
that its dependency inputs match the candidate. Record the resulting image
digest and verify its revision label against the work order.

Use `--image --bind-host 0.0.0.0` for the candidate inside its arm's private
network. Set the model meter to bind inside that network as well. Keep worker
ports unpublished. The Docker host can reach the worker at its private
address, so a collector on another machine can use an SSH local forward
bound to loopback. Mount the materialized launch and private receipt
directory for the allocated trial. Keep the provider credential in the meter
process and use a separate disposable credential between the worker and meter.

For the fixed-packet interpretation control, first retain step 2's exact
verifier packets, then invoke the same step with `--fixed-control`. The
incumbent synthesis route receives the exact claim, obligation and passages
that the verifier saw. Its private receipt binds the ordered packet digests
and records the output and usage for independent grading. This control has
no search or fetch dispatch and cannot access the verifier verdict or frozen
reference judgments.

Use `--image` on `scripts.run_m13_claim_shadow` for the component trials in
the same verified container. The embedded revision must match the launch
manifest, including when running the fixed-packet incumbent control.
