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

Install the additive offline extension explicitly. The command requires schema
16, can be repeated and does not advance the core version. Run it in an agent
container built from this revision with the database credentials configured.

```sh
docker compose exec -T agent-svc python -m agent.experimental.offline_storage
```

In .env set the following, or add the artifact_destination member to the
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
