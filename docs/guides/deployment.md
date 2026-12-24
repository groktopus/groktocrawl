# Deployment and configuration

## Services and profiles

`docker compose up -d` starts the production service graph. `docker compose --profile fixture up --build -d` additionally starts `llm-svc`, `test-site`, `tier3-fixture`, `slopsearx-fixture`, and `agent-svc-fixture` for local evaluation. Semantic indexing is optional and best-effort on constrained hosts; before first enabling it, create the external model-cache volume with `docker volume create hf-cache`, then start `semantic-svc` and Qdrant with `docker compose --profile indexing up -d`. Without that profile, ordinary scrape and keyword/deep search continue, while vector and hybrid-vector retrieval, semantic/hybrid reranking, `/v2/find-similar`, and semantic-backed research-memory indexing are unavailable. The main public ports are agent API `8080`, fixture agent API `8084` when the fixture profile is enabled, portal `8082`, SlopSearX `8081`, GroktoCrawl MCP `8002`, and direct SlopSearX MCP `8007` when the `mcp` profile is enabled.

`agent-svc` coordinates requests; `scraper-svc` fetches content; optional `semantic-svc` uses Qdrant by default; Valkey stores operational state; SlopSearX discovers web results; `browser-svc`, `parse-svc`, `portal-svc`, `mcp-svc`, `slopsearx-mcp`, and Ofelia provide specialized capabilities. `mcp-svc` exposes GroktoCrawl API tools; the opt-in `slopsearx-mcp` companion exposes direct SlopSearX search-engine tools when the `mcp` profile is enabled. The [architecture guide](../architecture.md) describes ownership and data flow.

Research memory stores full artifacts in Valkey and defaults to Qdrant vectors.
After starting the `durable-research` profile and following the
[research-memory pgvector runbook](../runbooks/research-memory-pgvector.md),
operators may select PostgreSQL shadow or PostgreSQL-only vector mode. This is
separate from semantic page-index `VECTOR_STORE_MODE`; `pgvector_only` removes
Qdrant from that service's readiness and request path, while the existing
`pgvector` mode retains Qdrant writes for immediate rollback. For a
PostgreSQL-only semantic service, set `VECTOR_STORE_MODE=pgvector_only` and use
the dedicated `pgvector-only` Compose profile without `indexing` or
`durable-research`; Qdrant is not started by that profile. Existing Qdrant
containers and data remain available for rollback.

The published GroktoCrawl service images support both `linux/amd64` and
`linux/arm64`, so arm64 hosts such as Apple Silicon Macs do not need to run
these images under emulation. The optional Qdrant service remains explicitly
configured for `linux/amd64` in Compose.

## Configuration

For deterministic Compose integration runs, enable the fixture profile and send
critical-journey requests to `http://localhost:8084` from the host or
`http://agent-svc-fixture:8080` from another Compose service. Do not override
the ordinary `agent-svc` search URL. The source-owned `slopsearx-fixture` is a
versioned contract emulator with deterministic scenarios and process-local
diagnostic state; it is not a ranking or index replica and is not a production
default. CI runs a separate `agent-svc-fixture` instance against that boundary,
leaving the ordinary integration service on the configured production-compatible
search path.

The LLM fixture selects a scenario through
`http://llm-svc:8011/v1/scenarios/<scenario>`; `LLMClient` appends
`/chat/completions` without rewriting the base URL. The legacy
`/v1/chat/completions` route remains the default behavior. Scenario semantics
use `SCHEMA_VERSION` for the HTTP contract and `FIXTURE_VERSION` for scenario
behavior. Tests should provide a path-safe `run_id` and filter
`/diagnostics?run_id=...`; diagnostics are bounded and contain no prompts,
context, authorization headers, or secrets. This is a contract emulator, not a
provider-quality model; its validity ceiling is the documented contract.

Copy `.env.sample` to `.env` and configure an OpenAI-compatible LLM for non-fixture use. `BRAVE_API_KEY` is required for useful open-web search results. The [configuration inventory](../reference/public-surface.md#configuration-keys) is validated against `.env.sample`; it separates provider, service URLs, vector index, adapters, cache, politeness, search controls, crawl limits, and research-memory settings.

Optional `TYPESAFE_API_KEY` is an explicit operator opt-in to paid TypeSafe Jev
specialist routing in SlopSearX. The stack passes a nonempty key from `.env`
to both the HTTP/portal service and the direct `slopsearx-mcp` companion;
leaving it unset keeps both on deterministic routing. The unrelated
GroktoCrawl `mcp-svc` does not need this key.

Only expose or override internal service URLs when deliberately splitting the compose deployment. Persist Valkey and Qdrant volumes in production; the embedding model cache volume avoids repeated model downloads.

### Upgrading the portal from 1.2.1

Use the release's Compose file and matching images together. Preserve the
project name, existing overrides, provider settings and credentials. Back up
PostgreSQL, Valkey, archive data and secrets together. Standard Compose now
starts PostgreSQL without a profile. It generates a password only for a fresh
database. Keep `DURABLE_RESEARCH_POSTGRES_PASSWORD_FILE` if you provisioned
one previously. Restore missing credentials for an existing database before
restarting. Never delete the volume to fix an authentication error.

1. Keep your actual model URL, model name and credentials in place. The
   bundled model fixture belongs to the development profile. External
   PostgreSQL remains verify-only unless the operator selects automatic
   migrations. Follow [ADR-0087](../adr/0087-automatic-additive-migrations.md).
2. Review explicit stops and proxy overrides. Run `docker compose config --quiet`,
   then `docker compose pull` and `docker compose up -d --wait` in the same
   project. Keep a copy of the previous Compose file and image digests.
3. Open the portal, submit Ask, reopen the saved result after a refresh and
   compare Copy with the downloaded Markdown. Run Again incurs fresh provider
   work. Verify history is private in a separate browser. Browser-only prompts
   from older versions remain suggestions and cannot recover old answers.

Starting in 1.2.3, Ask can finish with limited coverage when a page fails
to respond. The portal reports omitted sources. The answer and ZIP use
only confirmed captures. An unknown model outcome still stops the run.
Check the provider before starting another paid request.

For a downgrade to 1.2.2, pause new Ask admissions with
`GROKTOCRAWL_STOP_RESEARCH_ASK=true`, drain running work and verify saved
reads on a private restored copy. Keep a 1.2.3 reader for new Ask records
if the older reader cannot open them. Preserve the databases and archive
volumes and repair forward without reissuing interrupted requests.

The default owner is a private browser session. Its HTTP-only cookie expires
after 90 days. Ending the session, losing the cookie or switching browsers
loses access to that history. Delete unwanted results before ending the
session. Retention defaults to 30 days per result. The portal stores hashed
session references in a private Valkey service with synchronous append-only
persistence. Protect `portal_sessions`, `portal_credentials`,
`research_credentials`, `research_postgres_data`, `valkey_data` and
`offline_evidence`. Restoring older session backups can restore revoked
access. Invalidate affected sessions before reopening ingress.

Anyone with network access to an unprotected portal can start research.
Restrict ingress to trusted users. Use TLS and set `PORTAL_PUBLIC_ORIGIN`
to the external origin behind a reverse proxy. Session isolation does not
authenticate people. Use the trusted proxy below for account-based history.

For explicit Deep Research seed URLs, the scraper validates each public
destination and redirect before connecting. It uses a vetted numeric tunnel
when an operator proxy is configured and delegates policy enforcement when
using the guarded capture gateway. Search-discovered sources use the same
destination policy.

### Portal with an authenticated agent API

If agent `API_KEY` is set, mount its credential read-only in the portal and
set `PORTAL_AGENT_API_KEY_FILE` to that path. Retain authenticated ingress
when granting this access. Keep credentials out of browser code. Direct
durable API clients require their own configured API key. Each holder of
a shared API key accesses the same caller scope.

### Retained portal research owner isolation

For account-based access the authenticating ingress must assign
each account a stable, opaque subject representing a unique issuer and subject
pair. The value must contain 1–200 ASCII letters, digits, or `._~:-`. Use an
immutable identity, such as an opaque account ID from the identity provider.
Access survives API-key and token rotation if the subject stays the same.

- Keep the portal behind the authenticating proxy. Strip incoming
  `X-GroktoCrawl-Portal-Subject`, `X-GroktoCrawl-Portal-Proxy-Token` and
  `X-GroktoCrawl-Portal-Token` at public ingress, including on the public agent
  API, and add the first two only on the authenticated path to the portal.
  Set the subject from the verified identity and the proxy token from a
  private proxy credential. Keep the portal-to-agent hop private and protect
  both internal hops from credential capture.
- Mount the same proxy credential into the portal as a read-only file and set
  `PORTAL_RESEARCH_PROXY_TOKEN_FILE`. Mount a separate shared owner credential
  into the portal and agent and set `PORTAL_RESEARCH_OWNER_TOKEN_FILE` in each
  container. Use distinct, independently generated tokens of at least 32
  printable ASCII characters without commas, separate from the agent API key.
  Keep all three credentials out of browser responses, logs and public routes.
- Configure the agent API key, `PORTAL_AGENT_API_KEY_FILE` in the portal and the
  exact browser-facing `PORTAL_PUBLIC_ORIGIN`. Preserve private secret mounts.
  Configuring proxy mode disables browser-session fallback. Mutations through the
  portal require a matching browser Origin header. Disable caching at ingress
  for the workspace and delegated retained API responses.
- Check workspace and known-ID access with two signed-in accounts using the
  same service key before admitting portal runs. Existing caller-key research
  remains in its original scope. The owner bridge supports retained research
  without granting access to caller-key session documents or attachments.

Before upgrading an installation that allowed anonymous native durable API
requests, drain outstanding work and take an isolated snapshot of the database,
Valkey, archives and original configuration. Use the matching 1.2.1 reader on
that private snapshot with provider access disabled to retrieve any needed
anonymous results. Verify the saved reports and archive bytes before cutover.
The bundled agent requires an identified owner for durable reads. A new API
key or browser session cannot claim old shared anonymous records. Keep the
snapshot private and never publish its anonymous reader.

Disable the bridge in both services to close delegated access. Keep this
version's legacy-job isolation while portal export jobs remain in Valkey. Before
restoring an older agent without that isolation, close its public job and
activity routes until the portal export jobs have expired. No stored owner
identities need to change during a bridge rollback.

#### Browser session capacity

The bundled `portal-sessions` Valkey uses `noeviction` and a 32 MiB
`PORTAL_RESEARCH_SESSION_MAXMEMORY` budget. When the store reaches its budget,
the portal returns HTTP 503 for new browser sessions. Existing sessions keep
their original 90-day expiry and can still be used or revoked. Legacy Ask and
Deep proxies and the main Valkey use their existing resource settings.

Size the budget for the number of browser sessions that will be active during
the 90-day lifetime, including browsers that do not return. In a local Valkey
9.1.2 sample of 512 inert expiring entries, each entry added about 306 bytes on
average and the empty instance used about 1.2 MB. Allowing 512 bytes per entry
leaves room in the default budget for around 50,000 active credentials plus
server overhead. This is a planning estimate. Check `used_memory` and
`maxmemory` on your installation because the Valkey build and allocator affect
memory use. Leave additional host memory and disk space for append-only
persistence and rewrites. Set `PORTAL_RESEARCH_SESSION_MAXMEMORY` to a Valkey
size such as `64mb` to increase the bundled store budget. For a separate session
store, configure its memory budget and `noeviction` directly.

### Direct SlopSearX MCP grants

`slopsearx-mcp` is an opt-in companion started with `docker compose --profile mcp up`. It requires a non-empty
`SLOPSEARX_MCP_AUTH_TOKEN`; the container refuses to start without it (a no-config `docker compose up` does not abort). Its host
port is `SLOPSEARX_MCP_PORT` (default `8007`). The companion shares the normal
Brave credential and Valkey service wiring, but no grant creates credentials or
bypasses HTTP MCP authentication.

All grants default to disabled (secure-by-default, inherited from the
SlopSearX image): `MCP_GRANT_JOBS` enables jobs tools,
`MCP_GRANT_SCIENCE` science tools, `MCP_GRANT_RESEARCH` research tools,
`MCP_GRANT_STAGED_SEARCH` staged dispatch,
`MCP_GRANT_RETRIEVAL_RECEIPTS` retrieval receipts and manifests,
`MCP_GRANT_SAVED_SEARCHES` saved searches and change reports,
`MCP_GRANT_SAVED_SEARCH_EVENTS` their event outbox,
`MCP_GRANT_DEPENDENCY_DOSSIER` dependency investigations,
`MCP_GRANT_SECURITY` security tools, and
`MCP_TARGETED_SENSITIVE_ALLOWED` targeted sensitive-engine selection
(`hibp`, `dehashed`). Opt in per capability group in `.env`, for example
`MCP_GRANT_STAGED_SEARCH=1`; leave every unused capability unset and leave
`MCP_TARGETED_SENSITIVE_ALLOWED` unset unless sensitive-engine queries are
explicitly wanted.

The service healthcheck sends a bounded, authenticated MCP `initialize`
request to its local Streamable HTTP endpoint. It verifies MCP protocol
readiness without invoking search, so it does not need a provider credential
beyond the service token. This repository tests the rendered configuration; a
live protocol probe requires a Docker-capable deployment environment.

## Browser compatibility

Cloudflare clearance cookies stay in the browser context that received them.
Navigations within a session retain normal browser cookie behavior. New sessions
and independent scrapes may encounter challenges more often.

Upgrade the scraper, browser controller and renderer together. Drain old
instances first so they stop using the shared cache. Existing entries expire
within 25 minutes of their last write. No Valkey flush is needed. Rolling
back to a version with the shared cache restores cross-session reuse, even
after old entries expire.

Standard browser rendering runs in an isolated renderer. The embedded scraper
CAPTCHA solver is unavailable on this path. Setting `CAPTCHA_VISION_*` does
not enable it. Pages that depend on this recovery step may return a challenge
instead of content.

The following cache and capacity settings apply to the legacy embedded
browser only. The scraper mounts a
runtime-only CloakBrowser cache at `/root/.cloakbrowser`, attempts its official
binary download at startup, and falls back to stock Playwright Chromium if that
download fails. CloakBrowser uses its own upstream browser context defaults;
the legacy Chromium fingerprint shim applies only to the stock fallback. The
wrapper is MIT, while the downloaded binary is not copied into image layers or
redistributed by GroktoCrawl.

`SCRAPER_MAX_BROWSER_CONCURRENCY` bounds complete Playwright browser lifecycles
inside `scraper-svc` (default: 4, allowed range: 1–32). This service-wide limit
applies across independent callers and jobs. The Compose service also runs with
an init process so orphaned browser descendants are reaped.

## Migrating direct scraper and semantic clients

The supplied Compose configurations keep the scraper and semantic ports on
internal networks. This includes the protected scraper ingress and scale-out
gateway. The former `SCRAPER_HOST_PORT` and `SEMANTIC_HOST_PORT` settings no
longer publish ports. Custom Compose overrides can still add host bindings.
Check the merged configuration for any mappings you maintain separately.

Move clients that previously used host port 8001 to the agent API on port
8080, for example `POST /v2/scrape`. Use the agent's configured API key.
For clients using port 8003, use the agent's supported search or similarity
operations where applicable. Low-level index administration has no general
public API equivalent. Keep it within the trusted service network.
Do not expose the internal services to restore a legacy client connection.

The internal scraper and semantic services use separate credentials from
the public agent API. Compose initializes a token for each service and mounts
it read-only for the clients that need it. This also applies when the public
agent has no `API_KEY`. Existing installations should use the updated Compose
definitions together with the matching service images.

For custom service layouts, `SCRAPER_SERVICE_TOKEN_FILE` and
`SEMANTIC_SERVICE_TOKEN_FILE` point to the respective credentials. The default
paths are `/run/service-auth/scraper/token` and
`/run/service-auth/semantic/token`. Send the appropriate token in
`X-GroktoCrawl-Service-Token` only to the corresponding trusted service.
Never copy it into public request headers, scrape options or logs.
Semantic migration clients must also use the semantic service token.
The agent API key and the former `api_key` query parameter no longer
authorize internal migration requests.

### Authorizing an embedding migration target

Set `SEMANTIC_MIGRATION_TARGETS` in the semantic service environment before
starting a model migration. Supply a JSON object keyed by the exact model
identifier or local checkpoint path trusted by the operator. Each value is
the model's output dimension as a positive integer. An empty configuration
allows ordinary semantic operations and disables new model migrations.

For example, set
`SEMANTIC_MIGRATION_TARGETS='{"approved-org/embedding-v2":768}'` for a reviewed
target with that identity and dimension. Provision the target named vector
with dimension 768 in the existing Qdrant collection. Named vectors derived
from different configured model IDs must have distinct names. Then send
`{"target_model":"approved-org/embedding-v2","target_dim":768}` to the
authenticated `POST /index/migrate/start` endpoint. Check progress through
`GET /index/migrate/status`. When it reaches `dual_write`, use the separate
`POST /index/migrate/cutover` call to switch the active vector.

The built-in model migration requires Qdrant and is unavailable in
PostgreSQL-only vector mode.

## Security

- Set a strong `API_KEY` and route public access through TLS/reverse-proxy controls.
- Keep internal service ports private where possible; the API emits a warning header if authentication is disabled.
- Use `WEBHOOK_SECRET` to authenticate outbound asynchronous notifications.
- The scraper validates every source HTTP hop and binds connections to vetted
  IP addresses. The legacy `SCRAPER_PROXY_URL` continues to route source
  HEAD and GET through a numeric tunnel, preserving the source Host and TLS
  identity. HTTP proxies must support CONNECT to the origin port and accept
  numeric destinations. Proxy failures stop acquisition. A
  `SCRAPER_CAPTURE_EGRESS_PROXY_URL` gateway takes precedence.
  The legacy tunnel defaults to an 8 MiB text buffer to bound memory per request.
  Set `SCRAPER_PROXY_MAX_TEXT_BYTES` to raise the buffer for larger pages.
  A text response exceeding that buffer returns HTTP 413 with the configured
  byte limit. Larger binary responses can still be counted within the request
  deadline.
  Compose supplies the existing guarded gateway to the YouTube
  transcript libraries through a separate internal network. Standalone scraper
  deployments can supply that capability with `SCRAPER_DOWNLOADER_EGRESS_PROXY_URL`.
  Browser acquisition uses the isolated renderer. The `flare-solverr`
  profile uses the guarded Flare renderer and its private control socket.
  Protected deployments can continue to select `protected-flare`.
- Keep `SCRAPER_PRIVATE_URL_ALLOWLIST` empty in public deployments. A configured
  hostname can reach an RFC 1918 or IPv6 unique-local fixture on the initial
  direct request. Redirects and requests through the guarded gateway must
  satisfy the public destination policy.
- Enable `SCRAPER_POLITENESS_ENABLED` for per-domain rate limiting and robots.txt enforcement when required by your deployment policy.

## Operations

Unauthenticated `/health` reports aggregate status for existing probes. Send `Authorization: Bearer <key>` or `X-API-Key: <key>` to include dependency and runtime diagnostics. When `API_KEY` is configured, the agent also requires it for `/metrics`. Configure the agent's Prometheus job to read its Bearer credential from a secret file. Prometheus alerts and response procedures live in [runbooks](../runbooks/README.md). Important capacity controls include `AGENT_MAX_SEARCHES_PER_REQUEST`, `AGENT_SEARCH_RATE_LIMIT`, crawl duration/idle limits, scrape-cache TTLs, and vector-index capacity.

### Semantic search readiness

The optional `semantic-svc` public `/health` reports liveness. Use `/ready`
for aggregate readiness. Authenticated `/health` reports model loading and
the configured vector store's readiness. It does **not** embed a query, search a
collection, validate indexed content, or measure vector-search latency. The
agent service's aggregate `/health` does not probe semantic retrieval either.
A green health response is therefore not evidence that a representative vector
query will succeed within your latency target.

Validate that separately against a populated index using `POST /v2/search` with
`{"query":"a representative query for your indexed content","retrieval_mode":"vector","limit":5}`.
Use your deployment's normal authentication, check the returned results, and
record latency across repeated requests under representative load. Non-streaming
vector requests return a sanitized HTTP 503 if the semantic service returns an
HTTP error or cannot be reached. Streaming requests have already sent their HTTP
headers, so they emit a sanitized `error` event and end the stream instead of
emitting a successful `done` event. Hybrid-vector retrieval retains its web-only
fallback when the vector service is unavailable.

### Job durability and recovery

Async jobs (crawl, agent, extract, batch-scrape, llmstxt, and plan execution) run in-process inside `agent-svc`, with Valkey-backed ownership and recovery (ADR-0072). On restart, records still queued and never claimed can be reconstructed from their persisted normalized request and dispatched. Work that had started is not replayed: after the 45-second lease expires it becomes `failed` with `OUTCOME_UNKNOWN`, because an external side effect may already have happened. Records created before the versioned execution marker are failed the same way. Completion/failure webhook intents are committed with the terminal transition and replayed at-least-once with the original `webhookId`; webhook receivers must deduplicate that ID. Existing partial artifacts are not rolled back, and this does not provide exactly-once execution or a completion SLO.

After an `agent-svc` restart, allow queued jobs to be redispatched and running leases to expire. Check for jobs still `processing` after the lease window and inspect `OUTCOME_UNKNOWN` failures before deciding whether to resubmit:

```bash
# List all processing jobs (API)
curl -s http://localhost:8080/v2/activity

# Flag processing jobs older than the lease window (dry-run, nothing changes)
docker compose exec agent-svc python3 /app/scripts/reconcile-jobs.py --stale-after 60

# Manual fallback only for records still stranded after startup recovery.
# Stop agent-svc first and inspect effects before resubmitting.
docker compose exec agent-svc python3 /app/scripts/reconcile-jobs.py --stale-after 60 --fail --assume-stopped
```

The reconcile tool reads `VALKEY_URL` inside the container; from a checkout, pass `--redis-url`. It refuses `--fail` without `--assume-stopped`. Use it only if startup recovery has not resolved a stale record; it is not a substitute for checking an `OUTCOME_UNKNOWN` job's external effects. Full symptoms, identification, and resolution steps: [Interrupted Jobs runbook](../runbooks/interrupted-jobs.md). The recovery boundary is recorded in [ADR-0072](../adr/0072-valkey-leased-legacy-job-recovery.md), which updates the prior deferred direction in [ADR-0047](../adr/0047-defer-restart-safe-execution.md).

In the legacy embedded path, CAPTCHA screenshots are challenge-widget crops held only in memory for the
configured vision request. They are never logged, cached, returned, or written
to disk. Exhausted recovery returns `CAPTCHA_UNRESOLVED`; it does not guarantee
access to protected pages.

The fixture-backed critical-journey release gate checks `/health`, the fast-search response contract, and `/v2/scrape` for `test-site`'s markdown-capable `/pricing` page; it deliberately does not promise live-search result cardinality, semantic retrieval, or research-agent results.

Before upgrading, run `docker compose config --quiet`, rebuild changed services, and review [CHANGELOG.md](../../CHANGELOG.md). Use the fixture profile and test suite before changing production configuration.

### DataDome and fallback diagnostics

DataDome challenge frames are recognized even when the page has no visible text.
The legacy embedded widget resolver supports reCAPTCHA, hCaptcha and Turnstile, not
DataDome. A DataDome refusal returns `BARRIER_DETECTED` with
`details.barrier.provider: "datadome"`, `supported: false`, and the observed
source `http_status` when available. The recovery receipt records
`unsupported_challenge` and skips unrelated fallback services; it does not
send a DataDome slider to the image-grid solver or pretend FlareSolverr can
solve it. Recognition is not an access guarantee.

Fallback receipts distinguish `no_content`, `source_http_error`,
`extraction_failed`, `invalid_response`, `service_error`, and `unavailable`.
A working service returning a block or thin document is not labelled unavailable.
Raw challenge HTML, cookie values and provider challenge URLs are not included.
See [ADR-0084](../adr/0084-provider-aware-barrier-diagnostics.md) and the
[feature specification](../specs/datadome-barrier-diagnostics.md).

### Portal retained-mode rollback

Set `GROKTOCRAWL_STOP_RESEARCH=true` to pause new durable research.
Append `_ASK` or `_DEEP` to that variable name for individual portal profiles.
Use `GROKTOCRAWL_STOP_RESEARCH_EXPORTS=true` to stop private exports and
downloads. Recreate the agent after changes. Keep the same portal and drain
admitted jobs. See the [rollback runbook](../runbooks/portal-retained-research-rollback.md).

Legacy explicit restrictions remain effective during the 1.2.x compatibility
window. Review their purpose before removing them. The four core
`FEATURE_EXPERIMENTAL_RESEARCH*` gates now pause admissions when disabled.
Selecting demo runs stops live admissions in the bundled stack. The old
`FEATURE_PORTAL_RETAINED_RESEARCH` disable pauses portal admissions. Its
`_OWNERS`, `_PRESENTATION`, `_ASK`, `_DEEP`, `_ASK_STREAM` and
`_WHOLE_RUN_EXPORTS` variants and `FEATURE_PORTAL_ASK_BACKGROUND_SAVE`
restrict the corresponding capabilities. The legacy fallback selector is
retired. No setting selects another home page.

### Portal presentation storage and history

The portal requests captured Markdown for whole-run ZIPs. The download includes
the saved answer, captured source text, and generated offline HTML pages for
navigation. The portal reports missing source bodies as incomplete evidence.
Direct offline-export API requests keep their existing format defaults.


The bundled agent verifies the PostgreSQL presentation v1 extension and
core schema 16 before serving portal history. A failure is visible as
`portal_presentation_schema` in agent health. Caller-key routes continue serving
their existing artifact views.

Back up the research database before upgrading. Use `GROKTOCRAWL_MIGRATIONS=auto`
for an authorized additive install, or leave startup in verify mode and run the
following module with the operator DSN inside the candidate agent environment.

```sh
python -m agent.experimental.portal_startup
python -m agent.experimental.portal_startup --verify
```

The extension preserves core schema 16. If migration and runtime roles differ,
grant the runtime role SELECT, INSERT and DELETE on
`research_staging.portal_presentations`. Keep those grants on every agent
revision that can delete a research root. A PostgreSQL trigger removes only that
root's presentation when either agent revision tombstones the root.

`PORTAL_RESEARCH_RETENTION_DAYS` controls new portal publications. Set it to an
integer from 1 to 90 days. The default is 30 days from commit. Restart the
agent after editing the setting. Existing results and caller-key retention keep
their original expiry. The retained answer, evidence and exports share the
same root expiry. The workspace reports the effective expiry and can reopen
accepted presentations after the Valkey execution ledger expires. A bounded sweep cleans
up expired portal publications while the extension is enabled. Existing
evidence and archive retention controls continue to apply. Close delegated
admissions before rolling back, keep the additive tables and retain a compatible
agent until admitted work has drained. Existing caller-key artifacts remain
available through the prior schema-16 reader. Re-enable a compatible agent to
resume portal history and its expired-result cleanup.

Use the [portal rollback runbook](../runbooks/portal-retained-research-rollback.md) to pause individual capabilities and qualify recovery on an isolated clone.
