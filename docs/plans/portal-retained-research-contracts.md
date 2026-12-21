# Retained portal research contracts

This contract supports [the delivery plan](portal-retained-research.md) and
[ADR-0092](../adr/0092-retain-portal-research.md). The capability column records
source at `5ef7b28f3b263d2173c473756af04a8af61571ab`. Deployment activation
depends on authenticated capability and store checks.

| Journey | Existing capability | Change and issue |
|---|---|---|
| Ask | Portal `POST /ask` proxies streaming `POST /v2/answer`; one-turn pipeline can retain recoverable bodies for one day. | Distinct durable Ask policy [#857](https://github.com/groktopus/groktocrawl/issues/857) and HTTP integration [#858](https://github.com/groktopus/groktocrawl/issues/858). |
| Deep | Portal `POST /ask/deep` streams `/v2/agent`, including possible research-memory replay. Native `POST /runs` already executes a separate bounded deep policy. | Opt-in portal admission to native Deep [#858](https://github.com/groktopus/groktocrawl/issues/858). |
| Source controls | Native Deep advertises `open`, `seeds_only` and `allowlist`. It enforces seeds and allowed hosts in acquisition selection. Capabilities explicitly report that redirect-effective URL enforcement is unavailable. | Show only controls supported end to end. Reject unimplemented profiles/options, preserving the entered question [#858](https://github.com/groktopus/groktocrawl/issues/858), [#860](https://github.com/groktopus/groktocrawl/issues/860). |
| Follow active work | Native `GET /runs/{id}`, `/events` and `POST /cancel`; event replay has a bounded effective window depending on configuration. | Watch by ID. Read status on reconnect and after replay ends [#861](https://github.com/groktopus/groktocrawl/issues/861). |
| Reopen | Recent portal queries live in browser storage. Native workspace lists scoped roots and opens artifact/source reads. | Stable server history by owner and run ID with a versioned presentation [#855](https://github.com/groktopus/groktocrawl/issues/855), [#856](https://github.com/groktopus/groktocrawl/issues/856). |
| Copy | The source revision includes the original stream-rendered portal. Copy preview is implemented at `ae287c0d` and tracked separately. | Persist the reconciled canonical formatter bytes at publication, including exact reference definitions and code [#853](https://github.com/groktopus/groktocrawl/issues/853), [#856](https://github.com/groktopus/groktocrawl/issues/856). |
| Download | Private `POST /exports`, status, retry and download implement snapshot-only/subset export using a configured artifact destination. | Whole-run archive with identical Copy Markdown, snapshot linkage and explicit omissions [#859](https://github.com/groktopus/groktocrawl/issues/859). |
| Run again | A repeat prompt can take the legacy research-memory replay path. | Explicit fresh admission from saved inputs, new idempotency key and previous record retained [#858](https://github.com/groktopus/groktocrawl/issues/858), [#861](https://github.com/groktopus/groktocrawl/issues/861). |

Primary sources include the [portal routes](../../portal-svc/portal/app.py),
[native routes](../../agent-svc/agent/routes/experimental_research.py),
[operator contract](../guides/durable-research.md),
[legacy evidence recovery](../../agent-svc/agent/research/evidence_recovery.py)
and [offline exports](../guides/offline-evidence.md). Scheduled watches,
tools, and administration remain in [#783](https://github.com/groktopus/groktocrawl/issues/783).
The watch flow below follows an already admitted run.

## Flow sketches

```text
Ask                             Deep Research
[Question                  ]    [Question                       ]
[Ask] [Deep Research]           [Ask] [Deep Research] [Advanced]
                                [Active restrictions, if any]
        ↓                                  ↓
Searching → Sources → Answer    Planning → Finding evidence → Reviewing
Copy    Download    Run again   [Open this run] [Cancel if available]
                                           ↓
                                Report + sources and available evidence
                                Copy    Download    Run again

Watch run / refresh             Reopen a completed run
/run/<id> → GET status          [Recent research]
  running → replay progress     [Question · mode · timestamp]
  terminal → read result                   ↓
  recoverable gap → GET status  /run/<id> → GET retained presentation
  cancel → submit, then poll    Exact saved answer + sources + expiry
                                Copy    Download    Run again
```

Use icon buttons of equal visual size and accessible names from the plan.
Use stable focus and live status for progress, failure and downloads.
On narrow screens stack the layout with the three actions in order. Bind
every request and response to the selected run ID and ignore late responses
from the former view. Legacy query strings may prefill a new submission only.
Confirm delete and clear history with their owner scope and affect only the
confirmed set. Empty, expired and disabled capabilities have distinct UI
states. Use text-safe rendering for user input, source metadata and URLs and
the existing Markdown sanitization boundary for stored prose.

## Admission and dispatch

- Public v2 routes, response shapes and caching remain compatible. Add an
  optional `profile` to the native run request only when the deployment can
  advertise and serve it. Omitted or explicit `deep` uses the existing policy.
  Both forms use the same legacy request fingerprint bytes by excluding the
  canonical default. Old persisted records without a profile remain bound
  to their admitted mode and policy. An explicit `ask` enters the distinct
  fingerprint domain and stores its versioned policy in admission, receipts
  and publication. Implicit defaults, the original objective, normalized
  source scope, and selected retained inputs follow the same canonicalization
  on retries. Reuse the existing fingerprint encoder for old inputs.
- Require `Idempotency-Key` for admission. Namespace by effective owner. Same
  key and fingerprint selects the original scoped run. Modified input under
  the same key conflicts, including a change across Ask and Deep. A deliberate
  Run again uses a new key, retains profile/question/source scope, and never
  replays a previous answer. Replay of a lost admit response must not start
  another run. After expiry delete the presentation on schedule and protect
  against late transport retries for the declared replay window.
- First admitted Ask supports open discovery with the incumbent default
  source bound. An unsupported restriction or control returns a stable
  validation error before dispatch. Deep can use native source scope when
  capability allows. Leave any UI control unavailable if it would overstate
  the effective redirect or acquisition boundary. Seed counts/host
  normalization reuse native validation. Do not add portal-only provider,
  endpoint, credential, webhook, or model selection.
- Advertise support per profile from authenticated capability discovery.
  An unadvertised option stays disabled. Keep compatible readers available
  on admission rollback. Older workers must leave a new profile unclaimed.
  If mixed workers cannot safely discriminate or legacy admission bytes
  cannot remain stable, use a separate admission endpoint under the same
  durable authority and fence worker compatibility before activation.
- Ask reuses bounded search and acquisition, ordering, citation acceptance,
  and existing provider-failure semantics. No planning or Deep review.
  Include every normal attempt, corrective retry and partial outcome in its
  pinned budget. Ledger intent precedes each externally dispatched search,
  scrape or model operation and the exact bounded receipt precedes dependent
  work. Treat an intent without a receipt as `outcome_unknown`. Store the
  complete accepted result before emitting saved success, under the existing
  scoped publication lock and cancellation fence. Incomplete work cannot
  appear as a completed answer.
- Reads, events and downloads may reconcile the retained transaction with
  terminal state. Their operation traces must contain zero search, acquisition
  or model calls. Replaying an event stream or ending a replay is independent
  of completion. Start new work only on explicit admission.

## Owner scope [#855](https://github.com/groktopus/groktocrawl/issues/855)

Bundled Compose establishes a private owner when the browser starts a session.
`POST /research/api/session` issues an opaque random credential in a host-only
cookie with HttpOnly and SameSite=Strict. HTTPS uses a Secure cookie with the
`__Host-` prefix. The session authority retains the credential digest with a
fixed 90-day expiry in dedicated persistent Valkey. The same credential retains
its owner across portal restarts and bridge credential rotation. Results keep
their own retention deadlines. The portal explains the effect of cookie loss,
expiry and sign-out before saving.

`GET /research/api/session` reports the current session and remaining lifetime.
`DELETE /research/api/session` revokes the browser credential. Sign-out does
not delete the retained research. Delete results from the workspace before
signing out if removal is desired. A new session selects a new owner. A stale
credential returns a session error and a request to create a session with a
stale credential clears it without establishing a new one. A session-store
failure closes owned reads and mutations. Backups of the session authority are
sensitive because restoring an older copy can restore previously revoked
sessions.

An opt-in trusted reverse proxy authenticates the user and inserts an opaque,
stable issuer-qualified subject using a dedicated trusted proxy credential.
It strips incoming owner and proxy-auth headers. With proxy configuration
present, failed authentication closes the request even when a browser session
exists. A signed-in subject retains its existing `portal-owner:v1:` mapping
independently of credential rotation. Proxy sessions sign out through the proxy.

Mutations require the matching Origin and reject conflicting fetch metadata.
Configure `PORTAL_PUBLIC_ORIGIN` for proxy mode and when TLS terminates before
the portal. Direct bundled requests use the request origin when the setting is
absent. For a network deployment, use HTTPS on a dedicated hostname.
The portal forwards a verified owner and a dedicated server credential only
to explicitly supported retained routes. The agent's existing general API
authentication remains applicable to legacy clients. Browser credentials and
the ingress proxy credential never reach the agent. The service credentials
never reach the browser. Legacy workspace operations outside the owner-aware
surface require their own existing caller-key route or stay unavailable.

Use this owner in index pagination, direct reads, artifact/evidence IDs, event
subscriptions, admission and idempotency, cancellation, deletion and export
create/status/retry/download. Apply owner checks to all related objects, not
only parent route parameters. Deny foreign/unknown IDs without revealing
whether they exist. Use private no-store responses. Owner and caller-key
namespaces must remain distinct, including strings with matching aliases or
the same shared key. No migration of old caller-key records into personal
history by default. Preserve public caller-key and existing anonymous API
behavior in its existing deployment context.

## Retained presentation [#856](https://github.com/groktopus/groktocrawl/issues/856)

The completed workspace record exposes an immutable `portal-research-result/1`
presentation with these fields.

| Field | Contract |
|---|---|
| `schema_version` | Literal `portal-research-result/1` |
| `run_id`, `research_id` | Native run and root IDs; run ID selects the view |
| `profile`, `objective`, `source_scope` | `ask\|deep`, exact original question and effective native scope object or null for the default |
| `admitted_at`, `completed_at`, `expires_at` | UTC RFC 3339 timestamps; actual effective result expiry |
| `verification` | `citation_validated` for accepted Ask synthesis, `insufficient_evidence` for Ask without enough evidence to synthesize, and `source_reviewed` for Deep after its required review |
| `answer_markdown`, `copy_markdown` | Exact accepted answer and versioned Copy representation stored as UTF-8 without later reformatting |
| `sources` | Ordered rows `{url, title, snapshot_id, availability}`; URL is the recorded source URL, URL, title and snapshot ID are nullable, availability is `retained\|unavailable` |
| `citations` | Ordered rows `{index, source_index, url, snapshot_id}`; index is the unique positive marker ID, source_index is a positive one-based ordinal into frozen sources, URL and snapshot ID agree with the source row |
| `evidence_coverage.acquisition` | Ask policy `durable-ask/2` includes `{candidates, captured, unconfirmed, skipped}`. The same counts appear while saving and when the result is reopened. Older Ask and Deep results omit this field. Archive completeness describes the contents of the ZIP independently. |

`retained` requires a verified scoped snapshot reference; a missing original URL has no hyperlink. `unavailable`
leaves `snapshot_id` null and makes the limitation visible. A citation marker
must map to one frozen row, independent of ZIP member order or repeat URL.
A supported abstention is an explicit evidence-limited outcome. The
verification label describes the executed policy and supplies no additional
coverage guarantee. Status and error responses remain outside the completed
presentation object.

Deep already retains reviewed reports and audited statement-to-evidence and
evidence-to-snapshot identities. PR 5 produces the portal Markdown with
numeric citation markers from those links before render audit, then hands the
exact accepted bytes and frozen rows to the shared publication transaction.
Ask binds its validated citation indices to its original ordered source rows
and retained snapshots in that same presentation shape. PR 5 passes a `PortalPresentationDraft` to
`ArtifactAuthority.commit(presentation=...)` under the existing execution
lock. Admission checks `FEATURE_PORTAL_RETAINED_RESEARCH_PRESENTATION` and
`app.state.portal_presentation_ready`. The authority supplies IDs and
completed/expiry timestamps and reads them by the scoped research ID.
A read of an older
native root may expose its historical audited artifacts with no portal
presentation. The historical artifacts keep their original bytes.

Today, v2 recovery defaults to 24 hours, the Valkey durable ledger defaults
to 24 hours, and the PostgreSQL artifact authority has a 30-day default.
Workspace can already fall back to the artifact authority for completed
roots. Verify the effective TTLs on the target deployment, including private
capture and export jobs. The PostgreSQL presentation and permitted evidence
must outlive the execution ledger through their advertised effective expiry.
The proposed configurable 30-day history target requires capacity and
privacy review before default activation. Export creation eligibility, job
window, and file lifetime stay bounded by the retained root. Use the
[existing deletion fence](../adr/0070-execute-live-durable-research.md) to
immediately prevent new publication and download authorization. An already
transferred file cannot be recalled. Clean up owned objects without
invalidating references held by other authorized runs. Register and verify
schema upgrades under [ADR-0087](../adr/0087-automatic-additive-migrations.md).

## Whole-run archive [#859](https://github.com/groktopus/groktocrawl/issues/859)

Add an explicit whole-run packaging option. Preserve existing subset and
evidence-only API semantics and retain prior ZIPs when another run is admitted.
Use owned POST create and GET status and download routes. Returning a ready
ZIP on repeated eligible clicks should not add work. Canonical export inputs,
run revision and owner determine deduplication. A retry after a transport
error reuses its idempotency key. Bound asynchronous creation, allow explicit
failed-attempt retry under the same ownership, and keep independent download
availability.

`research.md` is byte-identical with `copy_markdown`; the archive manifest
identifies the original objective, mode, time, cited snapshots, hashes,
evidence omissions and overall completeness. The index navigates within the
safe extracted file set. Use the existing offline writer limits and safe
paths, with no network retrieval. Test title/code/reference fidelity,
subsets, duplicate clicks, empty and expired evidence, size quotas and
deletion racing the export worker. Report incomplete or unavailable bundles
explicitly at status and download.

## HTTP integration [#858](https://github.com/groktopus/groktocrawl/issues/858)

Paths below are relative to `/experimental/research/v1`. Narrow same-origin portal handlers build upstream paths from
validated IDs and an operation allowlist.

| Method and path | Contract for the portal |
|---|---|
| GET `/capabilities` | Existing document plus `operations.runs.profiles`, with `profiles[profile].available` and `source_scope_modes`. Whole-run export requires `operations.offline_exports.available` and `whole_run` in its `scopes`. Missing information disables the feature. |
| POST `/runs` | `{objective, profile, source_scope?}` + Idempotency-Key. Existing 202 envelope `{protocol_version, run_id, research_id, state, status_url, events_url}`. |
| GET `/runs/{run_id}` | Existing projection with `state`, `execution_outcome`, `result` and `error`. In-progress states include `accepted`, `running` and `cancel_requested`; eventual states are `completed`, `cancelled` and `failed`. |
| GET `/runs/{run_id}/events` | SSE replay with `Last-Event-ID`. Optional `wait_ms` from 0 to 1,000 can wait for a locally executing owned run when the replay is empty. The first replay returns available progress immediately. A bounded Ask replay with a valid cursor can combine newly arrived progress with the terminal event. Fall back to status reconciliation for a stale cursor or a run executing elsewhere. |
| POST `/runs/{run_id}/cancel` | Existing 202 projection. Fetch final state, which may be completed if publication won the fence. |
| GET `/workspace` | Existing `items`, `next_offset`, `next_run_offset`; extend owner list rows with `profile`, `admitted_at`, and available `completed_at` and `expires_at`. |
| GET `/workspace/{run_id}` | Existing workspace projection with nullable `presentation` for the versioned completed portal result. History opens this route directly. |
| DELETE `/research/{research_id}` | Existing owned 202 deletion. Clear history applies this to the confirmed set of owned roots; handle per-root failures. |
| POST `/exports` | `{run_id, packaging:"zip", scope:"whole_run"}` + Idempotency-Key. Existing 202 `{export_id, job_id, status_url}`. |
| GET `/exports/{export_id}` | Existing `generation`, `delivery`, `expires_at`, `omissions`, `failure`, digest and file facts; extend with explicit whole-run completeness. Only available downloads have a `download_url`. |
| POST `/exports/{export_id}/retry` | Existing 202 contract with an empty body object and a fresh attempt key. |
| GET `/exports/{export_id}/download` | Authenticated attachment. Recheck root and export lifetime before serving bytes. |

The native `SourceScope` request holds `mode`, optional `seed_urls`, and
optional `allowed_hosts`. Use `open` without restrictions, `seeds_only`
with seed URLs, and `allowlist` with hosts and optional in-scope seeds.
