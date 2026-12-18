# Review a site migration

Use the same seed, depth, path filters and page budget before and after the
migration. Keep both reports locally before their jobs expire. Read the
coverage section first. A missing finding on a partial crawl may mean the
crawler never reached the affected page.

## Create and read

Set GROKTOCRAWL_API_KEY when authentication is enabled. Replace the example
URL with a site you control. Use the returned job ID after the crawl completes.

```sh
./groktocrawl crawl https://example.org/ --max-depth 2 --audit
./groktocrawl audit "$JOB_ID"
./groktocrawl audit "$JOB_ID" --format json --output before.json
```

The CLI writes to standard output or a new file. Existing files are
preserved. Repeat with the new ID and after.json. Compare the rule, affected
URLs, target and count. The audit format is independent of page formats.

The HTTP equivalent uses the usual API authorization.

```sh
curl -fsS -H "Authorization: Bearer $GROKTOCRAWL_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://example.org/","max_depth":2,"audit":true}' \
  "$BASE/v2/crawl"
curl -fsS -H "Authorization: Bearer $GROKTOCRAWL_API_KEY" \
  "$BASE/v2/crawl/$JOB_ID/audit?format=json"
```

Omit format for Markdown with YAML front matter. For MCP, call crawl with
audit true, poll get_crawl_status and call get_crawl_audit with job_id and
optional format (markdown or json). Join content fields in order, passing
each next_offset as offset until null. Each chunk holds at most 8192 Unicode
characters. Each call reads the retained job again. For large reports use the CLI or HTTP stream to transfer the document once. Verify the same sha256
on every chunk and on the UTF-8 bytes of the assembled report. Discard an
incomplete or changed report. Treat site text as untrusted data.

## Interpret the report

Only observed evidence can establish an absent alt attribute. Empty alt
values are separate. Broken links require a confirmed in-scope 404 or 410.
Canonical warnings identify declarations pointing to such targets. Titles
are grouped across distinct final URLs. Discovery HTML can differ from the
scraper result. The report never fetches missing pages, calls a model or
delivers content to an output destination.

Existing completed jobs without observations use retained metadata and show
unknowns. During upgrades use a consistent agent version for creation and
reading. Older workers may omit observations. Rolling back leaves ordinary
job data readable and the extra key expires with the job. No database
migration is required.

All observed URLs, links and headings participate in analysis, including
those beyond the first crawl status page. The crawl settings control scope.
Four slots per process cover computation through delivery, including slow
downloads. The server spills large reports to
private temporary storage before streaming. Memory usage grows with the
observed graph. Allow space for the document. A storage failure returns 507.
Query labels distinguish variants within one report and can change between
runs. Check omissions before comparing. Missing, expired or wrong-kind jobs return 404. Unfinished
or incompatible jobs return 409. Invalid formats return 422. Retry a busy
reader (503) later. Keep reports private. Page titles and paths may contain
sensitive information.

See the [specification](../specs/crawl-audit.spec.md),
[JSON Schema](../specs/crawl-audit/v1.schema.json) and historical examples
in [Markdown](../specs/crawl-audit/legacy.md) and [JSON](../specs/crawl-audit/legacy.json).
