# Lore

GroktoCrawl's history runs from a small CLI and scraper into a multi-service web acquisition and research platform. This timeline follows release tags, merged changes, and current architecture records; it describes visible evolution rather than guessing at unstated motives.

## Eras

### First public surface (May–June 2026)

The first tags, `v0.1.0` and `v0.1.1`, were published on May 21 and 23, 2026. The project added API compatibility, scraping, search, and a CLI through the `v0.2.0`–`v0.7.0` releases from May 24 to June 10. The `v0.6.0` release added the fast/rich search spectrum; the `v0.7.0` release included grounded answers and continued API capability growth. See the tags and release entries in `CHANGELOG.md`.

### Service architecture and browser work (June–August 2026)

By `v0.8.0` (June 18) and `v0.9.0` (June 24), the repository had more explicit service boundaries, the crawler and browser path, and a growing set of deterministic tests. Releases through `v0.12.1` (July 5) built on search, sessions, semantic retrieval, and service operations. The changelog records these releases; `docs/adr/0038-crawl-engine.md` records the BFS crawl design.

### Compatibility and bounded research (August–October 2026)

The `v0.13.0` and `v0.14.0` releases landed in August and September. On October 15, 2026, `v1.0.0` marked a major release with an expanded research substrate and compatibility documentation; `v1.0.1` followed on October 16. The current accepted decisions for adoption and live durable research are `docs/adr/0069-adopt-bounded-research-substrate.md` and `docs/adr/0070-execute-live-durable-research.md`. These are distinct from the older GroktoCrawl X experiment records in `docs/adr/experimental/groktocrawl-x/README.md`.

### Durable contracts and operations (October–December 2026)

The `v1.1.0` release arrived on December 12, followed by `v1.2.0` on December 18. This period added or formalized retained evidence, PostgreSQL migration checks, crawl auditing, offline exports, and portal research. `docs/adr/0072-valkey-leased-legacy-job-recovery.md` superseded the older deferred recovery decision; `docs/adr/0087-automatic-additive-migrations.md` requires registered, verifiable schema upgrades. Proposed ADRs remain proposals rather than runtime features.

The `v1.2.1`, `v1.2.2`, and `v1.2.3` tags were published December 20–21. The releases included an SSRF fix for mapping and portal saved-research behavior; `CHANGELOG.md` has upgrade notes. On December 23, #914 added a security and resource-boundary fix, following the Droid Wiki refresh workflow (#911).

On December 25, #943 tightened CI runner placement and declared read-only or job-scoped `GITHUB_TOKEN` permissions, including in `.github/workflows/fast-tests.yml`, `.github/workflows/architecture.yml`, and `.github/workflows/docker.yml`. The answer-evaluation lane moved from self-hosted to GitHub-hosted `ubuntu-latest` (`.github/workflows/answer-evals.yml`); the repository runbook later records its hosted qualification and the self-hosted access boundary (`docs/runbooks/self-hosted-runner-fork-protection.md`). The same day, #945 aligned the branch-policy verifier with a sole-maintainer policy: require pull requests and resolved review threads, with zero required approvals and no separate last-push approval (`scripts/enforce-branch-protection.py`). This documents the intended policy; the verifier is not evidence of an independently inspected live GitHub setting. #944 also pinned external Actions to commit SHAs across `.github/workflows/`.

On December 26, #949 updated the runner runbook to record the verified hosted-runner cutover and qualification evidence (`docs/runbooks/self-hosted-runner-fork-protection.md`). #948 split automated review into an uncredentialed pull-request intake workflow and a credentialed review from the protected default-branch workflow-run context, routing review through configured LiteLLM (`.github/workflows/droid-review-intake.yml`, `.github/workflows/droid-nous-review.yml`, `scripts/droid-nous/droid_nous_review.py`). #947 separated wiki generation from publication: the inference job uses the `wiki-inference` environment with LiteLLM and read-only repository permissions, while publishing has its own `wiki-publish` environment and write-scoped permissions (`.github/workflows/droid-wiki-refresh.yml`). The current repository head is December 26, 2026.

## Long-standing features

The Firecrawl-compatible HTTP API, CLI, and generic scraping path are present from the early releases and remain part of the current project. Their current contracts have since accumulated adapters, browser rendering, quality checks, and additional service boundaries; see `CHANGELOG.md`, `docs/guides/api.md`, and `scraper-svc/scraper/fetch.py`. Git object history alone cannot establish that a particular implementation has survived continuously unchanged.

## Replaced or superseded designs

- The initial decision to defer restart-safe execution in `docs/adr/0047-defer-restart-safe-execution.md` is superseded by the fenced queued-job recovery and active-job failure contract in `docs/adr/0072-valkey-leased-legacy-job-recovery.md`.
- ADR-0026 documented Qdrant persistence for semantic search; ADR-0069 later allowed deployments that complete migration to use PostgreSQL/pgvector. Qdrant remains the default for unmigrated deployments and a rollback option. See `docs/adr/README.md` and `docs/adr/0071-use-pgvector-for-research-memory-with-reversible-rollback.md`.
- The project moved from SearXNG to SlopSearX under accepted `docs/adr/0043-migration-to-slopsearx.md`; Compose and agent settings now wire SlopSearX.

## Major architecture changes

The research architecture moved from a more conventional agent loop toward separate retained-evidence execution and publication contracts, described by ADR-0069 and ADR-0070. The public legacy job path remains distinct and follows ADR-0072. In storage, pgvector was introduced as an explicit, reversible alternative rather than an automatic replacement for Qdrant. In scraper and semantic services, the repository has proposed module-splitting ADRs (`docs/adr/0036-split-scraper-fetch-modules.md` and `docs/adr/0037-split-semantic-svc-app-modules.md`); their proposed status should not be mistaken for a fully accepted architectural record.

## Growth trajectory

Git tags span May 21 to December 21, 2026, from `v0.1.0` through `v1.2.3`. The current checkout has grown to more than 2,800 tracked files and 500 Markdown files. Those counts include extensive tests, fixtures, specifications, runbooks, and ADRs, not just deployed code. The project now uses multiple Compose services and eight Python workspace packages, with additional standalone services described in `docker-compose.yml`.

## Related pages

Current architecture is described in [Architecture](overview/architecture.md).
