# CLI guide

Run the repository CLI as `./groktocrawl`. It requires `requests`; `uv run ./groktocrawl …` is a convenient isolated setup.

## Global behavior

`--server` selects the agent API base URL. `--json` emits machine-readable output, `--quiet` suppresses nonessential output, `--verbose` writes diagnostics to stderr, and `--dry-run` previews commands that support it. Global options can appear before or after the command.

```bash
./groktocrawl --server http://localhost:8080 --json search "web extraction" --limit 3
```

## Responsive images

```bash
./groktocrawl --json scrape https://example.org/article --format markdown images
./groktocrawl --json crawl https://example.org/article --format images --limit 1
```

JSON preserves [image variants and browser selection](api.md#responsive-images).
The text summary uses the primary image. For downloads, run without `--json`
and add `--download-images`. Only primary URLs are downloaded.
The MCP scrape tool accepts the same `formats` array.

## Authentication

Set `API_KEY` on the server to require API authentication. The CLI sends `Authorization: Bearer <key>` when `GROKTOCRAWL_API_KEY` is set; this preferred client setting falls back to `API_KEY` when it is not set.

When the server has no `API_KEY`, it intentionally accepts unauthenticated requests and returns an `X-Security-Warning` header. The CLI reports that warning once on stderr, so JSON output on stdout remains valid. This warning means server authentication is disabled, not that a supplied credential is missing or invalid; an enabled server rejects missing or invalid credentials.

`BRAVE_API_KEY` is independent of API authentication. It configures the search provider, and search failures identify it separately.

## Commands

| Command | Purpose |
|---|---|
| `scrape` | Scrape one URL; choose formats, contents options, output file, or image download. |
| `search` | Search with sources, categories, contents, rich/deep modes, schema, prompt, or SSE. |
| `map` | Discover URLs for a site. |
| `crawl` | Create and optionally poll a crawl; set depth, paths, format, and page limits. |
| `research` | Create bounded durable research, watch status, read retained evidence, attach completed runs to sessions and manage the workspace. |
| `agent`, `answer` | Run streaming research or grounded Q&A; `--sync` disables streaming. |
| `extract`, `batch-scrape`, `generate-llmstxt` | Start or inspect asynchronous extraction jobs. |
| `browser` | `create`, `exec`, `list`, and `destroy` browser sessions. |
| `monitor` | `create`, `list`, `get`, `run`, `update`, and `delete` monitors. |
| `parse`, `parse-upload` | Parse a local document or upload first for the two-step parse API. |
| `enrich`, `find-similar` | Enrich structured items or find pages similar to a URL. |
| `active` | List active crawl jobs. |
| `download` | Save binary content, optionally extracting text where supported. |

The checked [CLI inventory](../reference/public-surface.md#cli-commands) tracks top-level command additions. Use `./groktocrawl <command> --help` for authoritative flags and subcommand requirements.

Agent streams keep the connection timeout but do not impose a CLI read timeout. Use `agent --sync --no-poll` to submit a background job and get its ID without waiting.

## Examples

```bash
./groktocrawl scrape https://example.com --format markdown links
./groktocrawl search "LLM extraction" --sources news --search-type rich
./groktocrawl crawl https://example.com --max-depth 2 --include-paths /docs/*
./groktocrawl agent "Compare the latest releases" --search-type deep
./groktocrawl answer "What is this site about?" --num-sources 3
./groktocrawl monitor create https://example.com --schedule '0 */6 * * *'
```

Commands that start asynchronous work print a job identifier unless polling is enabled. The API guide explains the matching status, cancellation, webhook, and streaming behavior.

## Evidence budgets and search continuation

`groktocrawl answer "capacitor measurements" --evidence-budget-chars 64000 --sync` selects up to 64,000 source characters from complete bodies. By default, all retained source text is supplied; an explicit budget has a minimum of 256 and no application-level maximum. JSON and SSE done metadata expose evidence_coverage and direct/hierarchical synthesis mode. Agent and answer completions expose a credential-scoped evidence session and digest-pinned page recovery. Text coverage does not establish answer completeness.

`agent --pyramid` and `answer --pyramid` atomically preserve the completed
terminal response in `00-terminal-response.json` before writing the pyramid.
If a source body is absent from the terminal response, its dossier is explicitly
marked `content_status: missing`, any returned recovery metadata is included,
and the index reports partial source-body completeness. The synthesis is kept.
In streaming agent pyramid mode, acquired Markdown is also appended durably to
`00-acquired-sources.jsonl` as each page completes. If synthesis fails after
discovery, the CLI still writes a failure pyramid with acquired source dossiers
marked as not synthesized, includes safe failure diagnostics, and exits nonzero.
Treat the capture and dossiers as sensitive research artifacts.

`groktocrawl search "capacitor measurements" --limit 20 --page 1 --offset 20 --json` continues within the selected upstream page. JSON exposes coverage and a request-shaped continuation; text mode prints captured/returned counts and the next page/offset for captured results. Omit --stream for continuation. Upstream ordering may change between calls; pagination support and additional upstream results remain unknown. Page/offset currently require fast keyword search without images.

MCP search exposes page/offset and MCP answer exposes evidence_budget_chars with the same API contracts. Session query/deepen can set evidence_budget_chars; query can restrict ref_ids to refs in its own session. Full session evidence remains available through resolve until session TTL/deletion. Agent completion returns recovery handles; include_source_content exports full acquired Markdown inline.

## Private documents

Use `groktocrawl document create-session|attach|list|show|query|detach` for scoped
parsed-file evidence. See [Private Document Evidence](private-documents.md) for
byte/span bounds, selected document/web refs, ownership and session lifetimes.

## Durable research

Start with `./groktocrawl research capabilities` to inspect availability and the
server's execution mode. With live research enabled, create and watch a run:

```bash
./groktocrawl research create "Compare the documented approaches to research provenance" --idempotency-key provenance-example-001
./groktocrawl research watch RUN_ID
```

Bound sources with repeatable flags:

```bash
./groktocrawl research create "Verify what 2 ** 7 evaluates to" \
  --idempotency-key source-scope-001 \
  --seed-url https://docs.python.org/3/tutorial/introduction.html \
  --source-mode seeds_only
```

`--allowed-host example.org` matches that host and its subdomains. When
`--source-mode` is omitted, a seed implies `seeds_only` and an allowed host
implies `allowlist`. See the
[durable research contract](durable-research.md#source-scope).

Save the idempotency key before sending; reuse it only for the same request.
`research status` and `cancel` manage runs. `show`, `evidence`, `download`,
`delete` and `attach` work with retained outputs; their required
identifiers are shown by each subcommand's `--help`.

`research workspace [RUN_ID]` lists or selects retained roots;
`research resume RUN_ID OPERATION --expected-revision DIGEST` performs a named
revision-guarded operation. The protocol may be disabled by feature flags.
The development fixture flag selects fictional demonstration data; the client
command itself does not choose live or fixture execution. See the
[durable research contract](durable-research.md),
[API guide](api.md#experimental-research-protocol), and
[research workspace guide](research-workspace.md).

## Publication date filters

For audited scholarly publication windows, use
`groktocrawl search "retrieval evaluation" --engines openalex --date-from 2026-01-01 --date-to 2026-01-31 --json`.
Bounds are inclusive and may be one-sided. Only non-streaming fast keyword search
is supported; relative `--time-range`, mixed engines and enriched modes are
rejected. JSON output preserves the backend `date_filter` enforcement receipt.
The MCP `search` tool exposes the same `date_from`, `date_to`, `time_range` and
`engines` arguments and applies the same API validation.
