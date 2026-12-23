# API guide

The API is served by `agent-svc` on port 8080. FastAPI publishes the authoritative schema at `/openapi.json`; use `/docs` for an interactive reference. The validated [public surface inventory](../reference/public-surface.md) lists every current route.

## Authentication and errors

Authentication is optional for local development and required for production. Set `API_KEY`, then send either `Authorization: Bearer <key>` or `X-API-Key: <key>`. Infrastructure probes can read aggregate status from `/health` without credentials. Use a valid key for dependency and runtime diagnostics. When `API_KEY` is configured, send the same credential to `/metrics`.

If both key headers are sent, a valid Bearer key takes precedence; otherwise a valid `X-API-Key` is used. Sessions and per-user research memory use that same key for their scope. `RESEARCH_MEMORY_SCOPE=global` still shares cached research. Without authentication, supplied key headers are cache-partition hints and do not establish caller identity.

Errors use a common object with `error`, `error_code`, and optional `details`. Typical codes are `INVALID_REQUEST`, `AUTH_ERROR`, `NOT_FOUND`, `RATE_LIMITED`, `UPSTREAM_ERROR`, and `INTERNAL_ERROR`.
For scrape failures caused by a non-success source navigation, `details.http_status` reports the source's HTTP status when the browser observed one; the API request itself remains an upstream failure.

```bash
curl -X POST http://localhost:8080/v2/scrape \
  -H 'Authorization: Bearer YOUR_KEY' -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com"}'
```

`POST /v2/scrape` defaults to main-content extraction. Set `only_main_content: false` to request full-page text when the scraper has the source HTML available.

### Rate limits and retries

Per-client admission limiting is **opt-in** and disabled by default ([ADR-0077](../adr/0077-capacity-evidenced-resource-limits.md)). It protects a metered search-provider budget, not an internal capacity bound, so an unset `AGENT_SEARCH_RATE_LIMIT` (the default) admits every request. When it is configured, per-client rate limits reject `POST /v2/agent`, `POST /v2/answer`, and `POST /v2/crawl` before a job is created. A rejection is HTTP 429 with `error_code: RATE_LIMITED`, `retryable: true`, a positive `retry_after_seconds`, and `details` describing the non-secret bucket (`search` or `crawl`), limit, remaining, and reset time. The response also carries standard `Retry-After`, `RateLimit-Limit`, `RateLimit-Remaining`, and `RateLimit-Reset` headers. Because rejection happens before job creation, retrying a definitively rejected admission never creates duplicate jobs. The per-request search budget (`AGENT_MAX_SEARCHES_PER_REQUEST`) is likewise opt-in: `0`, the default, means unbounded. Neither knob is a substitute for the physical browser bounds inside `scraper-svc`.

A 429 admission is a temporary condition, not an operation failure: the CLI (`answer`, `agent`, `crawl`) retries automatically with a bounded policy (at most 3 total attempts, server-provided delays clamped to 60s, fallback backoff with jitter; see [ADR-0053](../adr/0053-retryable-rate-limit-contract.md)). Retry progress goes to stderr; `--json` stdout stays valid JSON. Other clients can apply the same policy from the response metadata.

Accepted asynchronous jobs that hit a downstream rate-limit condition (for example SlopSearX answering 429) transition to the non-terminal `retry_scheduled` status, exposed via `retry_at`, `retry_attempt`, `retry_limit`, `retryable: true`, and `retry_reason: RATE_LIMITED` on the status response, with a `retry_scheduled` webhook event. The worker resumes the same job after the bounded delay; exhaustion fails the job with rate-limit details. If the process exits while waiting, recovery does not replay the operation and marks the job `OUTCOME_UNKNOWN` after the lease expires.

## Jobs, streaming, and webhooks

Scrape, map, search, answer, browser, and similar lightweight operations return directly. Crawl, extraction, batch scrape, and llms.txt generation create persistent job records: create the job, poll its status route, and cancel where a DELETE route is available. Job responses include IDs suitable for polling.

`POST /v2/batch/scrape` accepts a positive integer `max_concurrency` or `maxConcurrency`, with a default of 3. Invalid values return HTTP 422 with `error_code: INVALID_REQUEST` before the job is created. A batch allocates at most 50 workers, consistent with crawl concurrency. Available URLs and the shared fetch budget can reduce the active worker count. Batches still process all supplied URLs when the requested concurrency exceeds the worker ceiling.

Crawl cache entries match the page URL, scrape options, and robots policy. For example, a cached Markdown capture cannot satisfy an HTML capture request. `scrapeOptions.maxAge` controls freshness in milliseconds and sets the Valkey retention of new entries. A positive `minAge` returns a cache miss for an uncached variant. When both are positive and the matching entry exists but exceeds `maxAge`, the crawl refreshes it. Entries from before this option-aware cache expire under their original TTL. Cache-only requests can miss until the matching variants are captured again. Long `maxAge` values retain responses longer and distinct option sets can occupy separate entries, so choose a retention period suited to the available Valkey memory.

Crawl sitemap discovery reads robots.txt and XML sitemap bodies incrementally. It supports HTTP gzip and gzip sitemap files, including files sent with an additional HTTP gzip layer. Each sitemap may contain up to 50,000 entries and 50 MiB of XML. The wire body has the same 50 MiB limit, and robots.txt is limited to 512 KiB. External entities and document type declarations are prohibited. XML nesting is limited to 256 levels to bound parser state. The existing three-level sitemap index traversal limit and 15-second per-document timeout apply. A configured crawl duration includes sitemap discovery. An unlimited crawl can collect more than 50,000 URLs across valid documents.

Each document contributes URLs only after its complete stream and XML validate. Other validated documents can still contribute when a document is rejected. Crawl audit reports record sitemap discovery omissions, such as a document rejection, unavailable destination, or index depth limit. Review the affected sitemap and rerun once its response or sitemap structure has been corrected. The sitemap file limits follow the [Sitemaps protocol](https://www.sitemaps.org/protocol.html), and the robots.txt limit follows [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309.html#section-2.5).

Sites can advertise multiple independent sitemap indexes. GroktoCrawl also follows nested indexes for compatibility, though Google Search does not support them. Across one discovery run, GroktoCrawl attempts up to 50,000 distinct nested targets between discoveries of a new page URL. The safeguard uses the capacity of one index as its work unit. Targets from independently advertised indexes can still be fetched when that nested safeguard is reached. `CRAWL_MAX_NESTED_SITEMAP_TARGETS` optionally sets a cumulative limit on nested targets per crawl and defaults to `0` for no cumulative limit. [Sitemaps protocol](https://www.sitemaps.org/protocol.html), [Google Search Central](https://developers.google.com/search/docs/crawling-indexing/sitemaps/large-sitemaps).

`CRAWL_IDLE_TIMEOUT_SECONDS` also applies during sitemap discovery. It renews only when a fully validated document adds a unique page URL. A discovery that stops on idle time or nested work retains URLs from the completed documents. The crawl's `outcomeSummary.sitemap_omissions` and audit omissions identify the trigger as `sitemap_discovery_idle_timeout`, `sitemap_nested_no_progress_limit`, or `sitemap_nested_target_limit`. For a site you control, advertise each index directly in `robots.txt`. If a configured total triggered the omission, raise that total before retrying.

Legacy async jobs still run in-process, with a Valkey lease and startup recovery (ADR-0072). Newly accepted jobs that remain queued and unclaimed can be reconstructed after restart. A worker that had started is never blindly replayed; after its 45-second lease expires, its status becomes `failed` with `errorCode: OUTCOME_UNKNOWN`. Older jobs without the versioned marker follow the same fail-closed path. Completion/failure webhook intent is persisted with terminal status and retried at-least-once using the same UUIDv4 `webhookId`; webhook consumers should deduplicate by that ID. Partial writes to downstream stores are not rolled back, and this contract does not promise exactly-once execution or general resumability.

Operators: the [deployment guide](deployment.md#job-durability-and-recovery) documents the recovery contract, the [Interrupted Jobs runbook](../runbooks/interrupted-jobs.md) covers unknown outcomes and remaining stale records, and [ADR-0072](../adr/0072-valkey-leased-legacy-job-recovery.md) records the decision. Status endpoints include `errorCode` when a machine-readable job failure code is available. Legacy agent failures for provider refusal or output truncation also expose bounded `errorDetails` (finish reason, refusal-present boolean, and validated token counts); prompt, completion, provider identity, and credentials are not retained.

`POST /v2/agent` and `POST /v2/answer` support SSE when `stream: true`; agent events include planning, source discovery, scraping, tokens, and completion. Crawls stream through `GET /v2/crawl/{job_id}/stream`, including replay for completed jobs. Consume each SSE event as JSON and treat `done`/`error` as terminal. For legacy Markdown answers, source/progress events remain live, but answer text is buffered until the completed candidate passes citation validation. One citation-only corrective generation may use the same evidence; failed drafts are never streamed or cached. Provider output truncation may trigger one concise retry using the same complete evidence; refusals do not retry, and an incomplete response is never published. A second invalid completion produces `CITATION_INVALID`, with no successful `done`. Structured JSON and cache replay retain their existing behavior. See [ADR-0078](../adr/0078-correct-completed-citation-invalid-synthesis.md) and [ADR-0082](../adr/0082-classify-and-recover-legacy-provider-output-failures.md).

Every asynchronous creation request accepts webhook configuration. Async-job events are persisted in a per-job Valkey outbox before delivery; completion and failure intents are committed with the terminal job status and pending events are retried after process loss with the same `webhookId`. Delivery is at-least-once, so receivers should deduplicate by that ID. Other webhook callers may retain best-effort delivery. Verify the endpoint’s OpenAPI model for the exact field shape and sign requests with `WEBHOOK_SECRET` where configured.

For job requests that accept a webhook object, `webhook.events` filters delivery by exact event name. Set it to an array of strings such as `["crawl.completed"]` for a crawl or `["completed", "failed"]` for an agent job. An omitted filter, `null`, or an empty array subscribes to all of that job’s events.

Webhook destinations are validated before delivery: only `http`/`https` URLs resolving to public hosts are accepted, and private, loopback, link-local, multicast, metadata, and other restricted destinations are skipped with a warning in the service log. Redirects are not followed during delivery, so a validated destination cannot be redirected to a restricted host. Monitor webhooks follow the same policy.

## Common workflows

### Research or answer

Use `/v2/answer` for one grounded response with citations. Use `/v2/agent` for multi-query research, seed URLs, structured output, citation styling, image collection, plan events, and optional streaming. `search_type` selects the research depth where supported.

Agent `search_type=deep` runs the planned queries and a bounded gap-focused
follow-up when needed. It keeps a minimum evidence floor derived from the
planned query count (three to five successful sources), while preserving
`max_credits`, cancellation, concurrency, and the maximum query budget. The
completed response includes a `coverage` object with planned/executed queries,
candidate and attempted URLs, successful sources, refusals, failures, reused
sources, pass count, the evidence floor, and any uncovered query dimensions.
`coverage_complete=false` means synthesis completed with those limitations
reported; it does not claim that three sources are comprehensive coverage.

The `/v2/agent` acquisition policy no longer accepts `max_results_per_query`; the old
JSON field is rejected with HTTP 422 rather than ignored. The matching CLI
flag and MCP argument are also removed. Omit them and use `max_credits` only
when an explicit attempt budget is required. This does not change the
caller-provided `limit` on `POST /v2/search`.

### Search and retrieval

`/v2/search` supports source/category filters, content extraction, optional streaming, structured extraction, and keyword/semantic/hybrid retrieval modes. Semantic modes depend on `semantic-svc` and Qdrant; keyword search depends on SlopSearX and its configured search provider.

### Agent-native state

The plan endpoints create and retrieve a consentable research plan; execution starts an approved plan. Sessions preserve stepwise research context. Research-memory endpoints query, store, batch, delete, and sweep reusable artifacts. Citation resolution expands compact citations. These APIs are public but are intentionally not all exposed by the CLI yet.

#### Resume synthesis from a captured source snapshot

When a research response has already acquired source bodies but synthesis did
not complete, import those bodies into an owner-scoped session and synthesize
without search or scraping:

1. `POST /v2/session/create` and retain the returned `session_id`.
2. `POST /v2/session/{session_id}/evidence/import` with
   `{"sources":[{"url":"https://example.test/source","title":"Source title","markdown":"..."}]}`.
   The endpoint accepts up to 256 unique HTTP(S) sources and 20 MB of UTF-8
   Markdown. It stores the supplied snapshot; it does not fetch the URLs.
3. `POST /v2/session/{session_id}/step` with
   `{"action":"synthesize","params":{"question":"...","synthesis_id":"stable-client-id","ref_ids":["..."]}}`.
   This persists a digest-pinned manifest and outline before section work.
4. Continue with the same `synthesis_id`, `question`, and `"resume":true`.
   Each step processes one evidence chunk. Provider responses are checkpointed
   before parsing, so a local interruption can resume validation without
   resending that completed model request. The final response
   appears only after every chunk and section is assembled and citations
   validate. After an ambiguous provider call, retry only with the explicit
   `retry_pending:true` flag. This retry does not repeat discovery.

`input_budget_chars` (8,000–64,000; default 32,000) and
`output_budget_tokens` are separate. The latter is capped by the selected
configured `LLM_TOKEN_PARAMETER` budget; the default chunk allowance is 1,024
tokens. The input setting bounds serialized prompt size in characters; it is
not an exact tokenizer count. Each completed chunk must cite its assigned
source. Provider-truncated chunks are not marked complete, and a provider
context-limit rejection is terminal for that synthesis ID; create a new ID
over the same imported refs with a smaller input budget. Provider error details
are limited to allowlisted finish reason, refusal presence, and bounded token
counts when available. The session expires
according to its TTL, so retain the session ID and snapshot locally if work
needs to continue later. `scripts/resume_synthesis_snapshot.py` imports an
acquired-source JSONL and drives this workflow, saving a private atomic resume
file with the selected input and output budgets; use `--resume` after
interruption and `--retry-pending` only when you explicitly authorize retrying
an unknown model call. Refusal and filtered output are terminal and cannot be
retried. Pass `--output-budget-tokens` with `--retry-pending` to raise the saved
output limit after truncation. It accepts either `--sources-jsonl` or a
validated `--sources-index` from a source dossier export. Canonical captured
`source_scraped` JSONL events omit the research question, so pass `--question`
when replaying them; any query embedded in source rows must agree with it.
This workflow is scoped to a captured snapshot and does not claim exhaustive
discovery.

### Files and browser sessions

Use the two-step parse flow when an upload must be staged: `PUT /v2/parse/upload/{upload_id}`, then `POST /v2/parse` referencing that ID. Browser routes create, execute against, list, and destroy short-lived Playwright sessions.

`POST /v2/parse` keeps its `{success, data: {markdown, metadata}, error}` envelope. When local OCR runs, `metadata.ocr` reports `engine`, `pages_processed`, `words`, `mean_confidence` and `min_page_confidence` (0.0–1.0), `low_confidence_pages`, `threshold`, and `quality` (`ok`, `low`, `empty`, or `unavailable`); `pages_processed` reflects the existing first-10-pages OCR cap. Retained OCR text below `PARSE_OCR_MIN_CONFIDENCE` (default `0.60`) is still returned, but `metadata.degraded` is `true` and `metadata.warnings` contains `low_ocr_confidence`. A document that yields no text at all also sets `metadata.degraded` with `no_text_extracted`; an absent `metadata.degraded` means no degradation was detected. Confidence measures recognition, not semantic correctness, and a low local score never triggers the opt-in hosted OCR path. The CLI withholds this warning under `--json`, where the full metadata remains available.

## Compatibility

GroktoCrawl targets Firecrawl v2 request/response conventions for its compatible operations. GroktoCrawl-specific facilities—plans, sessions, research memory, citation resolution, enrichment, semantic similarity, portal support, and MCP—extend that surface. Do not infer unsupported Firecrawl options from compatibility language; consult `/openapi.json` for accepted fields.

### Experimental research protocol

The research protocol is separate from `/v2/agent` and `/v2/answer`.
`GET /experimental/research/v1/capabilities` reports enabled capabilities and the
active execution mode. With all four research feature flags enabled and
PostgreSQL migrated through application schema 16,
`POST /experimental/research/v1/runs` uses the configured search, scraper and
model services. Supply an `Idempotency-Key` when creating a run. Keep
`FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS=false`; setting it true deliberately
selects fictional demonstration sources for development.

Run status and events are available under `/runs/{run_id}` and
`/runs/{run_id}/events`; retained artifacts, exact evidence and explicit workspace
actions have routes under the same prefix. See the
[workspace guide](research-workspace.md) and [live execution decision](../adr/0070-execute-live-durable-research.md).
Completed external-call receipts can be reused after restart. A dispatch whose
outcome cannot be established fails as `outcome_unknown` rather than making an
unrecorded replacement call.

New live admissions plan at most three distinct queries and retain up to eight
sources within 256,000 source bytes and a 180-second admission deadline. Known
capture failures remain explicit as insufficient coverage. `as_of` must be a
timezone-aware, nonfuture evidence evaluation target: it does not retrieve an
archived page or establish past validity from a new capture. An optional webhook
uses a durable terminal outbox, three bounded attempts and one stable event ID.
Receivers must deduplicate `webhookId`; exhausted or uncertain delivery is
`unconfirmed`, not delivered. See the [live execution contract](durable-research.md).

The flags are `FEATURE_EXPERIMENTAL_RESEARCH`,
`FEATURE_EXPERIMENTAL_RESEARCH_RUNS`, `FEATURE_EXPERIMENTAL_RESEARCH_DURABLE`,
and `FEATURE_EXPERIMENTAL_RESEARCH_POSTGRES_ARTIFACTS`. Disabled capabilities
return 404; missing required storage or schema prevents admission. Enabling these
flags does not migrate existing jobs or session data into durable research.
The `experimental` route name is retained for API compatibility; no separate
repository or deployment is required. Release acceptance and deployment
verification are tracked in the [1.0.1 cleanup plan](../plans/release-1.0.1-cleanup.md).

## Evidence selection and search continuation

`POST /v2/answer` and `/v2/agent` accept optional `evidence_budget_chars` (minimum 256, no application-level maximum). Omission supplies all retained source text to synthesis; an explicit budget selects verbatim excerpts across the complete bodies. JSON and SSE completions expose `evidence_coverage`: method, budget_chars, selected_chars, complete, source digests, source/selected/omitted character counts and excerpt spans. `evidence_coverage.synthesis` reports direct or hierarchical model processing when the provider context window is exceeded. Offsets count Unicode characters into the full Markdown whose SHA-256 is reported. `complete` means all supplied text was selected, not that an answer or discovery is exhaustive.

Research-agent completion `coverage.evidence` exposes source selection; `coverage.discovery_target_met` replaces the misleading `coverage_complete` goal claim. Acquired full source bodies are retained behind credential-scoped session refs for 24 hours and completion returns `evidence_session_id` plus digest-pinned page recovery instructions. `include_source_content` remains an optional inline export. If retention fails, the response reports that and includes inline bodies. Research-memory caches do not archive source bodies; cached responses mark recovery `not_retained`. Session query accepts optional `ref_ids` (must belong to that session) and `evidence_budget_chars`; query/deepen return `evidence_coverage`. Resolve refs to read complete content. No shared document index is introduced.

Fast non-streaming keyword search accepts `limit` (1–1000), `page` (1–1000) and `offset` (0–100000, within that upstream page). `coverage` reports captured_results, returned_results, omitted_results, has_more_in_page and unknown upstream_has_more. If more captured results remain, submit the returned `continuation` object to `/v2/search`. After exhausting that page, callers may request coverage.next_upstream_page with offset=0; engine support and further availability are unknown. Each continuation repeats the upstream query, so ordering can change. No exhaustive or snapshot guarantee is made. Images, streaming and non-fast/non-keyword modes reject nondefault page/offset with 422.

For example: `{"query":"capacitor measurements","limit":20,"page":1,"offset":0}`. Narrow a session question with `{"question":"Amber voltage","ref_ids":["ref_1_2"],"evidence_budget_chars":64000}`. Lexical selection scans all retained content but may miss synonyms; use coverage and complete refs when auditing omissions.


### Source-reported media metadata

Search results may include optional `media` records with `media_type` (`image`
or `video`), original `url`, `thumbnail`, source-page `source`, pixel `width`/
`height`, and `duration` in seconds. Values are retained only when reported by
the upstream engine; missing values stay absent. Existing engine attribution
and scholarly fields remain intact. API sync/SSE, CLI JSON, MCP and session refs
retain the same bounded record. Image search retains its existing Firecrawl
fields and adds this metadata. News does not acquire a fabricated media kind.

This is discovery metadata: previews/originals are not downloaded or used as
crawl evidence. Unsafe/private/local URLs, signed or credential-bearing links,
malformed values, unknown fields and embed HTML are omitted. A public hostname
is not a guarantee about DNS or permission to fetch/render it. See
[X ADR-0095](../adr/experimental/groktocrawl-x/0095-retain-bounded-source-media-metadata.md) for bounds.

### Bounded scholarly search

`POST /v1/search` and `POST /v2/search` accept optional inclusive publication
`date_from` and `date_to` strings in canonical `YYYY-MM-DD` format. One-sided
ranges are supported. Explicit `engines: ["openalex"]` is required. Exact dates
cannot be combined with `time_range`; relative windows are not supported on this
API. This audited slice requires non-streaming `fast` search with `keyword`
retrieval, optional `web` source and `science`/`research` category, and no content
or structured-output enrichment. Other combinations fail validation before work.

Successful bounded responses include `date_filter` with requested and applied
bounds, enforcement status, engine identity and warnings. Results retain
`publishedDate`. An old or incompatible backend, missing enforcement proof,
failed acquisition, or out-of-range result fails closed rather than returning an
unbounded success. Deploy the compatible search backend before this client.
This contract does not establish publication-date coverage for general news.

## Responsive images

Use `{"formats":["markdown","images"],"contents":{"extras":{"imageLinks":3}}}`
alongside `url` on scrape, or `"scrapeOptions":{"formats":["images"]}` on crawl.
Polling, live page events and replay preserve image records. [Firecrawl](https://docs.firecrawl.dev/api-reference/endpoint/scrape)
uses URL strings and separate `imageDetails`. GroktoCrawl keeps structured
`images`. For unique primary URLs without data URIs, use the independently
limited `data.extras.imageLinks` when HTML is available.

A usable `src` stays primary. Missing sources, recognized transparent spacers
and filtered data URIs fall back to observed `currentSrc`, then the first usable
img candidate, then a picture source. Set `removeBase64Images` on scrape or
inside crawl's `scrapeOptions` to filter data URIs throughout.

Optional `variants` retain resolved URLs, width or density and media/type hints.
Discovery adds no downloads. Limits include 64 candidates per image, 65,536
characters per set and a shared 524,288-unit input and metadata budget.
Image crawl cache entries match scrape options excluding age controls.
