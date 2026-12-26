# Crawl jobs and audits

Active contributors: Magnus Hedemark

## Crawl lifecycle

`POST /v2/crawl` is implemented in `agent-svc/agent/routes/crawl.py`. It normalizes user-supplied and optionally model-derived crawl parameters, persists a crawl job in Valkey, and either runs the stream inline or submits work through the job execution path. `agent-svc/agent/crawler.py` performs breadth-first traversal with URL normalization, seen tracking, per-page scraping, depth/page bounds, path filtering, robots policy, cache checks and optional sitemap discovery. Concurrency and pacing are configurable; a delay forces sequential behavior. Cancellation and maximum-duration guards are part of execution rather than external queue guarantees.

Results and crawl job state are surfaced through status, active-job, errors, cancellation and stream routes in `agent-svc/agent/routes/crawl.py`. Crawl execution uses the `agent-svc/agent/store.py` job state machinery; execution leases/fencing prevent stale workers from publishing terminal state. See [agent-svc](../services/agent-svc.md) and [Scraping pipeline](scraping-pipeline.md).

## Audit evidence and reports

When audit collection is requested, crawl observations are staged during execution and published with completed job state. `agent-svc/agent/crawl_audit.py` projects committed observations into findings; `agent-svc/agent/routes/crawl_audit.py` exposes bounded markdown or JSON report streaming. Audits inspect retained crawl evidence (including links, canonical metadata and image-alt status); they are not a second crawl and do not sample pages by fetching them later. Legacy results can have reduced observation coverage, which is represented explicitly.

| Source | Role |
|---|---|
| `agent-svc/agent/routes/crawl.py` | Crawl create/status/cancel/errors/active/stream/audit routes |
| `agent-svc/agent/crawler.py` | BFS engine, filtering, discovery, coordination and per-page work |
| `agent-svc/agent/crawl_cache.py` | Crawl-specific `maxAge`/`minAge` behavior |
| `agent-svc/agent/dedup.py` | Canonical and content-hash deduplication |
| `agent-svc/agent/link_extractor.py` | Child link extraction and classification |
| `agent-svc/agent/sitemap_parser.py` | Robots/common-path sitemap discovery and nested index parsing |
| `agent-svc/agent/crawl_observations.py` | Retained crawl observations |
| `agent-svc/agent/crawl_audit.py`, `agent-svc/agent/routes/crawl_audit.py` | Pure audit projection and response streaming |
| `agent-svc/agent/store.py` | Fenced job completion and evidence publication |

The report includes coverage and omissions; it should not be described as proof of every site defect. Cross-service scrape artifacts are not transactionally rolled back. For webhook outcomes, see [Monitors and webhooks](monitors-webhooks.md).
