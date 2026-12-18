# Crawl audit acceptance

The [plan](../plans/crawl-audit.md) defines gates A1 through A8. The independent
[fixture](../../tests/service/test_crawl_audit_baseline.py) uses the real BFS
engine and controlled scraper and discovery transports. Run with pytest
on that file. No credentials or live site are required.

| Ledger | Original | Repaired |
|---|---:|---:|
| Scrape calls including two child retries on the original 404 | 8 | 6 |
| HTML discovery requests including redirect follow | 5 | 6 |
| Retained pages | 3 | 4 |
| Robots exclusions | 1 | 1 |
| Path exclusions | 1 | 1 |
| Distinct broken targets expected | 1 | 0 |
| Broken canonical targets expected | 1 | 0 |
| Duplicate title groups expected | 1 | 0 |
| Missing and empty alt counts expected | 1 each | 1 each |

The alias /old redirects to /a and has identical content. At the depth
boundary the child-only policy excludes /later from /a. A second link
to /a/later is eligible but unvisited. Neither target may be probed.
/private is denied and /skip is filtered. The external lookalike host is outside scope. /b canonicalizes
to /gone. The repair restores /gone and changes /b's title.

The two baseline cases passed on a4709fe3 before modifying runtime code.

## Verification record

The full-coverage decision supersedes the initial sampling proposal. The
[guide](../guides/crawl-audit.md), [specification and examples](../specs/crawl-audit.spec.md),
[observation ADR](../adr/0088-retain-crawl-observations.md) and
[report ADR](../adr/0089-render-versioned-crawl-audits.md) describe the contract.
The ADRs remain proposed pending formal maintainer disposition.

| Change | Reviewed head | Runtime gate |
|---|---|---|
| [Fixture and architecture](https://github.com/groktopus/groktocrawl/pull/842) | 713a908f | [Passed](https://github.com/groktopus/groktocrawl/actions/runs/50169440984) |
| [Whole-crawl analysis](https://github.com/groktopus/groktocrawl/pull/845) | 5f72c9ac | [Passed](https://github.com/groktopus/groktocrawl/actions/runs/50181703631) |
| [Capture](https://github.com/groktopus/groktocrawl/pull/846) | 03280827 | [Passed](https://github.com/groktopus/groktocrawl/actions/runs/50196062748) |
| [HTTP, CLI and MCP](https://github.com/groktopus/groktocrawl/pull/847) | 46e0c5c0 | [Passed](https://github.com/groktopus/groktocrawl/actions/runs/50206352363) |

Each merged tree matched the reviewed head. The following local results use
runtime 25f97cdc with the acceptance tests at f949eb04. The resource and
cross-environment probes run explicitly. A green CI gate alone does not
establish either probe result.

| Gate | Observed outcome | Verdict |
|---|---|---|
| A1 · Capture | Both ledger columns matched with capture on and off. The redirect resolved to /a, and heading levels 1 and 3 and the description survived. | Pass |
| A2 · Uncertainty | Excluded, unvisited, denied, timeout, 403, transport failure and historical unknowns produced no false broken target. Empty and missing alt remained separate. | Pass |
| A3 · Formats | JSON Schema validation and independently parsed YAML agreed on scope, coverage and counts. Markdown IDs, severities and affected URL sets matched the JSON. Reordering, hostile markup, private query values and Unicode were exercised. | Pass |
| A4 · Effects | Omitted, false and true flags each produced six scraper calls cold and one warm on the repaired fixture, with six discovery requests each time. Two reads per format produced zero outbound HTTP transport calls and no Valkey mutations. | Pass |
| A5 · Lifecycle | Queued work ran once. Interrupted claimed work failed without replay. A cancelled or stale owner could not publish. Expired and wrong-kind reads returned 404, unfinished work 409 and missing credentials 403. The original metadata and data keys remained byte-identical across reads and the observation TTL never increased. | Pass |
| A6 · Clients | Real CLI and authenticated Streamable HTTP MCP reassembled both formats byte-for-byte against the same local API. A 136-URL case identified link 65 on page 135. CLI overwrite failed safely. A separate status pagination case returned all 1,025 URLs. | Pass |
| A7 · Migration | JSON assertions and inspection of the Markdown findings confirmed the three repaired findings disappeared and the missing-alt warning remained. The original JSON stayed byte-identical. | Pass |
| A8 · Resources | Four concurrent readers met all targets. A saturated reader returned 503 and recovered. A disconnect released its slot. Disabled jobs created no audit key. Both formats preserved all 6,345 headings in a 141-page Unicode fixture over 4 MiB. | Pass |

### Local resource probe

On a 16 GiB Mac with Python 3.12 and isolated loopback storage, the reference
fixture used 256 KiB of padded job metadata, 8 MiB of historical data or
1 MiB of observations (669,573 bytes before padding, 128 URLs with 32 links
and 32 headings each). These are measurement inputs. No audit sampling
limit applies. The probe ran in a fresh process.

| Case | Concurrent reads | Slowest read | Maximum event-loop delay |
|---|---:|---:|---:|
| Empty historical job | 1 | 6 ms | 1.1 ms |
| Historical pages | 4 | 56 ms | 8.5 ms |
| Observed graph | 4 | 163 ms | 47.1 ms |

Process peak RSS increased by 92.5 MiB over the full probe. Reference targets
were under 5 s per read, 250 ms delay and 256 MiB additional peak RSS.
Historical reads decode the retained data value. Analysis memory grows with
the graph. Allow disk for concurrently spooled documents. Each MCP continuation
reads the job again. Use HTTP or CLI for efficient bulk transfer. These results
do not qualify a production deployment or predict memory for an unlimited crawl.

### Reproduction

Use a disposable checkout with the locked fast-test dependencies, a local
valkey-server or redis-server executable and free loopback ports. Run from the
repository root with agent-svc, scraper-svc and the root on PYTHONPATH.

```sh
python -m pytest -o addopts= -q tests/unit/test_crawl_audit.py \
  tests/service/test_crawl_audit*.py tests/service/test_crawl_observations.py
python -m pytest -o addopts= -qs tests/contracts/crawl_audit_limits.py
```

These returned 36 passes and one pass respectively. For the combined acceptance
probe also expose mcp-svc and its installed dependencies, keeping agent
dependencies first. Run the MCP suite in its own service environment.

```sh
python -m pytest -o addopts= -qs tests/contracts/crawl_audit_transport.py
cd mcp-svc
python -m pytest -o addopts= -q tests/test_mcp_server.py \
  tests/test_export_transport.py tests/test_client.py
```

The transport rehearsal passed and the MCP suite returned 229 passes.
All acquisition used controlled fixtures. No public site, model provider,
production datastore, deployment or release was required.
