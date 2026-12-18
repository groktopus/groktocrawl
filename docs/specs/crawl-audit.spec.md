# Crawl audit v1

[Delivery plan](../plans/crawl-audit.md) · [Acceptance oracle](../verification/crawl-audit.md)

A site owner opts in with `audit: true` on a crawl. Request a report from any
retained completed crawl using GET /v2/crawl/{job_id}/audit. Default format
is markdown. Accept explicit json. Unsupported formats return 422, missing or
wrong-kind jobs 404, unfinished or unsuccessful jobs 409, busy readers 503.
Use the existing API credential and never send reports to a default destination.

## Evidence contract

Use the seed and effective traversal policy, completion reason, job identity,
timestamps, per-outcome counts and explicit omissions. Coverage refers to the
observed graph only. For each URL report known response status, redirect targets,
canonical declaration, document title and description, heading hierarchy,
distinct resolved links with relationship and outcome, and alt state counts.
Unknown means no reliable evidence. Absent requires observed markup. A cache
hit or synthetic status cannot prove success. DOM observations come from
the existing HTML discovery response, which may differ from the scraped page.
Only explicit origin evidence counts as an HTTP failure. Keep excluded,
unvisited, blocked and timed-out targets distinct. Omit credentials and raw
request settings. Never include page bodies.

## Deterministic rules

Count a confirmed in-scope 404 or 410 once per distinct target. Flag declared
canonicals pointing at a confirmed broken target. Group equal nonempty document
titles after whitespace normalization and case folding across distinct final
URLs. Report missing alt attributes by page. Empty and whitespace-only values
are independent observations. Order by stable URL and rule identity. Use the
same findings and counts for the strict JSON and Markdown representations.
The YAML header carries identity, scope, coverage and counts. Version changes
require updated schema, both examples and client parity tests.

## Complete coverage and operational safeguards

The crawl policy sets the sample. Analyze every retained observation before
rendering. Never sample by URL count, outgoing links, headings, HTML bytes,
metadata length, projection size or serialized report size. Report missing
facts and partial coverage explicitly. The empty coverage.limits object
means there is no secondary audit sampling policy. Return the entire document
as a stream. Chunk boundaries carry no analytical meaning. MCP clients
reassemble the same document. Reject a busy reader before starting a response.
If storage or processing fails, expose the failure. Never substitute a
successful prefix. For the reference fixture test four concurrent reads,
under five seconds per read, 250 ms event-loop delay and 256 MiB incremental
peak memory. Record larger workload measurements separately. No incremental
network requests to the origin are permitted.

## Versioned artifacts

- [JSON Schema](crawl-audit/v1.schema.json)
- Historical job examples in [Markdown](crawl-audit/legacy.md) and
  [JSON](crawl-audit/legacy.json). A zero count over zero measured pages
  means there is no supporting evidence. Consult coverage and per-page nulls.

Query variants have report-local ordinal labels such as `?redacted=1`.
Compare such labels only within one report. Their ordering can change as
variants enter or leave the sample. Neither query digests nor private path
filter digests are public identifiers. The filter_digest field is reserved
and null.
