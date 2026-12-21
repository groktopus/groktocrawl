# Export retained research for offline review

A private ZIP contains a local index, one page per selected snapshot, metadata,
a versioned manifest and SHA-256 checksums. Open the extracted `index.html`.
Only unambiguous links to other selected sources are active. HTML is reconstructed
from safe elements. Embedded resources, scripts, forms and styling are excluded.
Markdown is saved as `content.md.txt` for plain-text viewing. Checksums verify
bytes against the manifest and do not authenticate the publisher.

## Operator setup

Use an isolated deployment with [durable live research](durable-research.md)
and a working schema 16 PostgreSQL authority. Back up the database and artifact
volume together. Configure a strong API_KEY for agent-svc and use the same key
as GROKTOCRAWL_API_KEY for clients over a private, encrypted connection. Every
holder of that key represents the same principal. Anonymous exports are disabled.

## Upgrading an existing installation

With the updated Compose file and agent image, enabling private downloads on
the bundled database installs offline v1 at agent startup. Existing manual
installations are verified in place. Core schema 16 stays unchanged. A fresh
bundled database first runs the normal initialization scripts. Keep your
existing credentials through upgrades. Standard Compose starts the database automatically.

| GROKTOCRAWL_MIGRATIONS | Behavior |
|---|---|
| unset | Automatic for the bundled Compose default. Verification for an explicit DURABLE_RESEARCH_POSTGRES_DSN or standalone agent. |
| auto | Allow the agent to install the reviewed offline v1 addition. Requires DDL privileges for initial setup. |
| verify | Read-only schema checks. Use this before upgrading if a DBA manages changes. |

An explicit DSN in .env selects verification even if it matches the bundled
default. Use an explicit mode in custom Compose overrides. A deployment
without an artifact destination skips this check. Migration never enables a
destination, acquisition, or MCP access.

For a DBA-managed installation, run the first command with authorized
credentials once. The second command checks the schema without writes.
These explicit commands are independent of startup mode.

```sh
docker compose exec -T agent-svc python -m agent.experimental.offline_storage
docker compose exec -T agent-svc python -m agent.experimental.offline_storage --verify
docker compose restart agent-svc
```

After startup check `checks.offline_schema` on `/health` and run
`groktocrawl research capabilities` with authentication. A degraded component
pauses cleanup, preservation and queued exports. Authorized offline requests
return HTTP 503 with `OFFLINE_SCHEMA_UNAVAILABLE`. Text delivery and unrelated
work continue. Job expiry and research deadlines still apply while waiting.

Each preflight has a 30-second budget. Transient failures retry with backoff
up to five minutes. For permanent errors inspect the runtime grants and
verify core 16 and the v1 tables before restarting. Never repair partial
schemas by changing the version row. Recover a consistent backup or have
the DBA reconcile the schema. During a mixed rollout route export work only
to compatible agents, and drain older workers before sharing the job queue.
For application rollback set verify, drain work and retain the additive
tables. See [ADR-0087](../adr/0087-automatic-additive-migrations.md).

## Configure a private destination

Standard Compose supplies a private 512 MiB destination for portal archives. Explicitly setting `artifact_destination` to null disables it. For a custom destination, set the following in .env, or add the artifact_destination member to the
existing GROKTOCRAWL_OUTPUTS_JSON object to keep text delivery intact.

```dotenv
GROKTOCRAWL_OUTPUTS_JSON='{"artifact_destination":{"type":"private_download","name":"review","directory":"/var/lib/groktocrawl/archives","quota_bytes":536870912}}'
```

Use the dedicated Compose volume. Never share this directory between separate
databases. The service creates the directory privately and requires ownership,
mode 0700, atomic hard links and file locking. All workers for this deployment
need the same storage. An artifact destination cannot be a default text target.
LightRAG accepts only source and synthesis text. An explicit archive request
is required, regardless of text routing or schedules.

MCP access is disabled by default. On a dedicated authenticated server for one
principal set `MCP_PRIVATE_EXPORTS=single-principal` and GROKTOCRAWL_API_KEY.
Leave this unset on shared servers. Apply the configuration with
`docker compose up -d --force-recreate agent-svc mcp-svc`.

## Select evidence

```sh
groktocrawl research capabilities
groktocrawl research create "What changed?" --preserve-html --idempotency-key capture-1
groktocrawl research watch "$RUN_ID"
groktocrawl research export "$RUN_ID" --idempotency-key review-1
groktocrawl research export-status "$EXPORT_ID" --wait
groktocrawl research export-download "$EXPORT_ID" --output evidence.zip
```

Use the run and export IDs returned by the preceding commands. Repeat
`--snapshot source-1` and `--format markdown` or `--format html` to select a
subset. Omit both for the full retained run and both formats. The CLI verifies
the downloaded length and digest and never overwrites an existing file.

Preservation is opt-in at acquisition. Eligible HTML from lightweight content
negotiation can be saved up to 512 KiB per source. Markdown-only responses,
cache hits and older runs may lack HTML. No fallback browser or extra fetch
runs to fill omissions. An export with no usable selected content fails.
The writer accepts up to 64 snapshots, 8 MiB input and 32 MiB expanded output.
Live research limits still apply. The private directory defaults to 512 MiB.

## API and MCP

Use the same Bearer credential for capture and retrieval. Paths below are
relative to /experimental/research/v1. POST requests in this table require an
Idempotency-Key and accept an optional webhook URL.

| HTTP | MCP | Inputs |
|---|---|---|
| POST /runs | research_create | Existing inputs plus optional preserve_html |
| POST /exports | research_export_create | run_id, optional snapshots, formats and packaging (zip) |
| GET /exports/{export_id} | research_export_status | Inspect generation, delivery, omissions, expiry, digest and size |
| POST /exports/{export_id}/retry | research_export_retry | Empty JSON object or webhook |
| GET /exports/{export_id}/download | groktocrawl://exports/{export_id} | Authenticated ZIP |

Use research_capabilities for discovery. MCP resources support archives through
2 MiB. For larger files or clients without resource support use the authenticated
API path or CLI command in status. No credentials are embedded in links.

Repeat a lost request with the same key and inputs. Changed inputs conflict.
For a failed attempt use a fresh key with
`groktocrawl research export-retry "$EXPORT_ID" --idempotency-key review-2`.
A ready archive is verified and republished without regeneration. Available
means the server can serve the file. It does not imply a client has saved it.
Job completion and failure use the existing Valkey webhook outbox. A worker
interruption can leave a pending projection. Retry explicitly after checking
the job and storage. No export starts research.

## Retention and rollback

Deletion and expiry deny new reads. A running download or a saved copy cannot
be recalled. While configured, the cleanup worker checks every five minutes
and removes expired or deleted exports and unbound captures older than an hour.
Keep the volume and database paired when restoring. After a configuration
change the old destination revision cannot serve an archive.

To roll back, stop new submissions and drain active jobs. Remove only the
artifact_destination member and MCP_PRIVATE_EXPORTS from .env, then run
`docker compose up -d --force-recreate agent-svc mcp-svc`. Verify download
denial and the existing text routes. Keep the additive tables and volume.
While disabled the automatic sweep stops. Run the following from the compatible
image with the original archive directory for offline cleanup, including after
root expiry. Do not drop the shared research schema.

```sh
docker compose exec -T agent-svc python - <<'PY'
import asyncio, os
from pathlib import Path
from agent.experimental.export_jobs import Exports, collect_exports
from agent.outputs.artifacts import PrivateDownload
db = Exports(os.environ["DURABLE_RESEARCH_POSTGRES_DSN"])
asyncio.run(collect_exports(db, PrivateDownload("review", Path("/var/lib/groktocrawl/archives"), 536870912)))
PY
```

## Whole-run research archive

An authenticated retained run with a verified portal presentation can be exported
using `POST /experimental/research/v1/exports` with `run_id`, `packaging: "zip"`
and `scope: "whole_run"`. Leave `snapshots` out of this request. Reuse the
`Idempotency-Key` for transport retries. Requests for the same owner, run and
formats share the generated ZIP. Retry a failed attempt through the export's
retry route with a fresh idempotency key. Whole-run downloads are prepared for
the authenticated requester and have no webhook delivery.

Enable `FEATURE_PORTAL_RETAINED_RESEARCH_WHOLE_RUN_EXPORTS=true` in the agent
after verifying the portal presentation schema and [private export storage](#configure-a-private-destination).
Authenticated capabilities advertise `whole_run` under
`operations.offline_exports.scopes` when ready. Disable this switch to close
whole-run admission and download access while keeping ordinary evidence exports
available.

Open `index.html` offline. It shows the saved answer and links citations to
the local pages for their retained snapshot IDs. `research.md` matches Copy
Markdown byte for byte. The manifest records the original question, research
profile, timestamps, citation mapping, omissions and file digests. HTML source
pages are reconstructed with local links. The archive includes exact retained
Markdown source text where requested and available. Missing source bodies or
requested representations make the archive partial. A supported answer without
retained evidence can still be downloaded as a partial archive. Status and the
download's `X-GroktoCrawl-Archive-Completeness` header label that result.

The archive expires with its retained root. Deletion revokes fresh downloads
and blocks late publication. Already downloaded copies remain under the
recipient's control.
