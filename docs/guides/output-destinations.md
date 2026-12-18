# Send GroktoCrawl output to LightRAG

Output export is optional. Set the following variables for `agent-svc` and
restart it. Use the address that GroktoCrawl can reach from its own network.

```dotenv
LIGHTRAG_API_KEY=<your LightRAG key>
GROKTOCRAWL_OUTPUTS_JSON='{"default_destinations":["research-library"],"destinations":[{"name":"research-library","type":"lightrag","url":"http://lightrag:9621","api_key_env":"LIGHTRAG_API_KEY","content":{"synthesis":true,"sources":true}}]}'
```

With this configuration, eligible runs use `research-library` automatically.
Set `sources` to false to send syntheses with their citations. Set
`synthesis` to false to send source documents only. Each named destination
has its own URL, key reference, content switches, and delivery queue. An empty
destination list disables export. Omitting defaults means destinations are
selected explicitly.

When you set instance-wide defaults on a shared deployment, the configured
receiver can get eligible content from every authorized workload using those
defaults. Use separate deployments or omit defaults when the receiver should
only receive operator-selected workloads. Keep the output operator credential
separate from the normal GroktoCrawl API key.

## Schedule a daily report

Run the following from the scheduler you already operate, once each day. Set
`GROKTOCRAWL_URL` and `GROKTOCRAWL_API_KEY` in the scheduler's environment.
To label the report, also set the same `GROKTOCRAWL_OUTPUT_OPERATOR_KEY` on the
scheduler and `agent-svc`.

```sh
curl --fail-with-body --silent --show-error \
  -X POST "$GROKTOCRAWL_URL/v2/agent" \
  -H "Authorization: Bearer $GROKTOCRAWL_API_KEY" \
  -H "X-GroktoCrawl-Output-Key: $GROKTOCRAWL_OUTPUT_OPERATOR_KEY" \
  -H "X-GroktoCrawl-Output-Schedule: daily-technology" \
  -H 'Content-Type: application/json' \
  --data '{"prompt":"Write a cited briefing on major technology news from the last 24 hours.","force_fresh":true}'
```

The request uses the normal agent job path and inherits the deployment's
default destinations. To override defaults for a workload, supply the separate
operator key and the `X-GroktoCrawl-Output-Destinations` header with comma-separated
configured names. An empty but present header disables export for that
workload. Ordinary workloads require no output headers. The existing search
monitor reports newly seen search results. This example invokes the research
endpoint for a synthesis.

## Identify reports and sources

For background research, LightRAG's filename contains the GroktoCrawl job ID.
For durable reports, it contains the artifact ID, with the parent run ID and
cited snapshots in the document. Synchronous and streamed reports without job
IDs receive a full publication UUID. Source filenames are derived from the
source URL and the extracted content hash. The source document carries both,
plus its capture time. Different reports can cite the same page without
creating a separate source identity for every run.

## Operate delivery

GroktoCrawl queues submissions in Valkey. A handoff finishes after LightRAG
accepts it or confirms that the same stable filename is already present.
The dispatcher retries a rejected rate-limit response or a failure
before connection, and records an uncertain result after a timeout that could
have followed acceptance. A restart resumes queued submissions. An interrupted
in-flight submission becomes unconfirmed after its lease expires.

The JSON configuration supports `admission_timeout_seconds` (default 0.1),
`max_queue_bytes` (16 MiB per destination), `max_attempts` (3),
`max_age_seconds` (86,400), and `submission_timeout_seconds` (10). The
`output_delivery_total` metric is labeled by destination and handoff state.
Admission errors and queue saturation can omit exports while the primary
operation completes successfully. The architecture records that tradeoff.
[Output destination ADR](../adr/0085-add-opt-in-output-destination-adapters.md)

## Add another adapter

Register a class satisfying the `Adapter` protocol in
[`outputs/adapters.py`](../../agent-svc/agent/outputs/adapters.py).
Its `submit` method receives a normalized document and HTTP client, and
returns an acceptance, retryable refusal, failure, or unconfirmed outcome.
Use the [test adapter](../../tests/service/test_output_destinations.py) as a
minimal example.

For private ZIP files, see [Offline evidence](offline-evidence.md). The artifact destination is independent of these text destinations.
