# Live durable research

`POST /experimental/research/v1/runs` uses the server-configured search, scraper and OpenAI-compatible model. Standard Compose provisions the durable stores and enables live execution by default. Use an authenticated client for direct API access. Standalone agents still need the four [workspace settings](research-workspace.md) and schema 16. The bundled stack rejects demo admission.

```bash
curl "$GROKTOCRAWL_URL/experimental/research/v1/runs" \
  -H "Authorization: Bearer $GROKTOCRAWL_API_KEY" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: research-example-001' \
  -d '{"objective":"What does the published heat-pump trial establish, and what are its limitations?","webhook":"https://receiver.example/research"}'
```

Persist the idempotency key before sending. Retrying the same scoped request returns the same admission; changed input with that key returns 409. Poll the returned `status_url`. A completed result points to the checked knowledge, exact retained sources and three report layers. Known capture failures can yield insufficient coverage. Invalid construction or failed verification is a failed run, not a successful research result.

New live admissions use policy `durable-live/5`, or `durable-live/6` when a source scope is supplied: at most three model-planned queries, eight total sources, 256,000 source bytes, 64 model calls and five minutes from admission. Selected retained evidence consumes the same source/byte budget and retains its original provenance. Planning, capture, drafting and review share that five-minute allowance. This is a finite execution limit, not a speed target or a guarantee of a complete answer. Earlier admissions retain their original overall and stage limits. There are no automatic model retries. See [ADR-0074](../adr/0074-use-a-five-minute-live-research-deadline.md) for the measured reason and rollback requirements.

## Source scope

Pass an optional `source_scope` to bound discovery and citation. Unknown request
fields are rejected rather than ignored.

```bash
curl "$GROKTOCRAWL_URL/experimental/research/v1/runs" \
  -H "Authorization: Bearer $GROKTOCRAWL_API_KEY" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: research-source-scope-001' \
  -d '{
    "objective":"Using only the official tutorial, verify what 2 ** 7 evaluates to.",
    "source_scope":{
      "mode":"seeds_only",
      "seed_urls":["https://docs.python.org/3/tutorial/introduction.html"]
    }
  }'
```

- `open` (default) leaves search and acquisition unchanged.
- `seeds_only` acquires exactly the supplied URLs (1–8) and performs no search
  or model planning call.
- `allowlist` searches only within 1–20 allowed DNS hosts (exact host and
  subdomains) and may add seed URLs that are themselves in scope.

Seeds count against the eight-source and 256,000-byte budgets. When no permitted
source can be acquired, the run ends as `failed` with
`code: "source_scope_unavailable"`, `coverage: "insufficient"`, and no
out-of-scope source is substituted. A permitted source that is captured but does
not answer the question can still produce the existing insufficient-coverage
report.

The scraper follows redirects and reports the requested URL. An allowed URL that
redirects to another host is captured under the requested identity; effective-URL
enforcement is not claimed in this version. See
[ADR-0077](../adr/0077-admit-source-scope-for-durable-research.md).

For direct HTTP run creation, an optional `as_of`, such as `"2026-09-01T00:00:00Z"`, evaluates evidence at that target time. It must include a timezone and cannot be in the future. It does not select a historical search index or recover archived pages. A newly captured page does not prove what was true before its capture; a run lacking eligible evidence fails with `historical_validity_unestablished`. Unknown retrieval dates remain unknown. Historical evidence must still pass support and other verification checks.

CLI `research create` accepts `--seed-url`, `--allowed-host`, and
`--source-mode`; MCP `research_create` accepts `seed_urls`, `allowed_hosts`, and
`source_mode`. When the mode is omitted, seeds imply `seeds_only` and allowed
hosts imply `allowlist`. Use HTTP to set `as_of` at creation.

External call intents and exact completed responses are retained before dependent work starts. Restart reuses completed responses. Except for the optional Ask captures described below, an interrupted dispatch with no saved response fails as `outcome_unknown`; automatic replay could spend again and is prohibited. Cancellation fences later operations and publication, while an already sent external request cannot be recalled. A PostgreSQL result committed before interruption is reconciled without another research call.

The optional webhook receives `research.completed`, `research.failed` or `research.cancelled` with `id` and `webhookId` equal to the run UUID, plus `data.run_id`, `data.research_id`, `data.state` and the result receipt or error. The outbox revalidates destination safety for every attempt, signs the exact body using the configured webhook secret, and never follows redirects. Deduplicate by `webhookId`: an acknowledgement lost after your receiver accepted a request can cause a repeat. Three bounded attempts lead to `delivered`, `rejected` or `unconfirmed`. The status response exposes only notification state and attempt count, not the destination or payload. Outbox recovery lasts within the execution ledger retention advertised by capabilities; it does not promise delivery after that retention expires.

The verification model evaluates support; passing checks are not proof of factual truth or a human review. Read the sources and coverage qualification before relying on a report. API and integration tests use controlled local HTTP twins with real isolated retained stores and do not contact public search or paid providers.


## When evidence cannot be verified

A model can find supporting text without establishing that it is current. A recent
capture alone does not establish when a page was published or took effect. The
publication checks keep that distinction.

Reports omit additional conclusions that do not pass verification and say how
many were omitted. If a conclusion needed to answer the question cannot pass,
the run ends as `failed` with code `evidence_not_verified`, a readable `message`,
and reason `source_freshness_unverified` or `answer_support_unverified`. It does
not publish an unverified answer. A request for a past date still uses
`historical_validity_unestablished` when the available evidence cannot establish
that historical answer.

These are final outcomes for that admission. Reading status or recovering the
run preserves its completed search and model responses; it does not repeat those
calls. A clearer error is not evidence that the original question was answered.


## What a new report establishes

New research describes what its captured sources say. Each report makes that
scope explicit. A page does not need a publication date for the system to report
what it said when captured. This does not certify that the page's assertions are
still true today. Questions that need stronger current evidence must keep that
limitation visible rather than claiming a complete answer.

The source text, capture dates, citations, and verification results are retained.
Missing capture dates, unsupported statements, and captures made after a requested
past date still cannot pass the existing checks. Earlier admissions keep their
original rules and saved results. See [ADR-0073](../adr/0073-publish-source-bounded-research.md).

## When a model reaches its output limit

A received `length` finish reason stops the run with `model_output_limit` and
`retryable: false`. No partial report is published. Status includes only safe
HTTP status, finish reason, and valid token counts. The service retains a failure
receipt so a restart does not make the same model call again. You can submit a
separate, narrower question if useful.

A timeout or disconnected call remains `outcome_unknown`; it is not automatically
repeated. An exact token count at the ceiling alone does not prove that an older
failed call reached its output limit. See [ADR-0075](../adr/0075-retain-known-model-output-limit-receipts.md).



## Private portal research profiles

New portal admissions require a trusted owner grant and an explicit `ask`
or `deep` profile. Both profiles are available by default on verified bundled stores.
Discover availability and source restrictions through the authenticated
capability response. Ask accepts open discovery only. Deep uses its existing
reviewed execution and source-scope controls.

From 1.2.3, an unconfirmed Ask capture is excluded without another request.
The saved presentation reports `evidence_coverage.acquisition` counts for
candidates, captured pages, unconfirmed requests and skipped fallbacks.
Untouched candidates and known failures need not appear in the latter three
counts. A ZIP can contain every saved source even when acquisition was partial.
Search and model dispatches with unknown outcomes still fail closed.

Each mode persists the admitted profile, pinned execution policy, model and
endpoint identities. A portal retry with the original Idempotency-Key
selects its original run. A deliberate Run again creates another admission.
The portal ledger namespace is separate so older workers cannot claim new
profiled work. Closing either admission flag allows compatible workers to
settle already admitted work while scoped results remain readable. Before
rolling back the worker, verify the portal ledger is drained and retain
compatible readers for published results.

Use the scoped workspace to reopen the frozen presentation, including exact
answer Markdown, canonical Copy bytes and citation-to-snapshot identities
through the effective expiry. Reads and event replay can reconcile committed
store state without starting execution. A replay ending leaves the current
run state unchanged; refresh status before deciding it is complete.

The Ask artifact manifest addresses the accepted answer and original
retained material directly. Deep supplies audited report layers and a
versioned portal summary derived from the same reviewed claims. Readiness
and download availability remain separate. The [portal release checks](../experiments/portal-retained-research.md)
cover these paths with isolated providers.


### Direct delivery for portal Ask

Standard Compose delivers Ask results directly by default. The owner-only capabilities response advertises
`operations.runs.profiles.ask.direct_stream`. After the normal idempotent
admission, the browser opens `GET /research/api/runs/{run_id}/ask-stream`.
The portal forwards this through the existing owner credential boundary.

The server sends SSE progress and acquired source titles and URLs while
the local worker runs. The `answer` event carries the committed canonical
presentation, including citations and Copy Markdown, and reports
`state: saved`. A failed or cancelled worker sends a `terminal` event.
Events include the run ID. The stream uses private, no-store responses and
periodic keepalives. Readers share the worker, and disconnecting only
closes that reader.

If the stream closes without a result, the browser can recover through
the owner-scoped workspace and event replay using the same run ID. This
also covers dispatch on a different agent instance and interruption
before the terminal projection. The direct stream never starts work.
Disable the flag to return connected Ask clients to workspace and replay.

### Background retention for direct portal Ask

Bundled Ask saves in the background by default. A direct stream can show the accepted answer and Copy Markdown in
the Saving state once the owner-fenced Valkey handoff commits. The handoff is
limited to 128,000 UTF-8 bytes. It contains the immutable presentation and
evidence references. Acquisition bytes stay in their original operation
receipts until the worker verifies them against those references and publishes
the result. Ask history and ZIP eligibility begin after PostgreSQL commits.

Concurrent finalization is limited to two per agent process. The portal ledger
admits at most 32 pending saves across replicas. Cancellation and deletion
remove a pending save and fence publication. A recovering worker checks for a
committed PostgreSQL result before reading the handoff and finishing retention
from recorded material. Save attempts end at the run's existing retry deadline.
After disabling background saving, keep this version running with the
presentation store enabled until admitted saves finish before rolling back to
a version that predates the handoff.
