# Deployment

GroktoCrawl runs as a Docker Compose service graph, with optional profiles for fixtures, indexing and specialized capabilities. The compose topology, network boundaries, volumes and health checks are defined in `docker-compose.yml`; detailed upgrade procedures are in `docs/guides/deployment.md`.

## Starting the stack

For a disposable development environment, create `.env` from `.env.sample` only when no existing configuration is present, then use `docker compose --profile fixture up --build -d`. The production-compatible default starts with `docker compose up -d`. Configure a real model endpoint and search provider credentials before expecting useful live results. Avoid replacing an existing deployment `.env` with sample settings.

The main agent API listens on host port 8080, portal on 8082, SlopSearX on 8081. The MCP profile adds the direct SlopSearX MCP endpoint. Semantic indexing is optional; it requires its compose profile and model cache preparation. Optional profile requirements and port details are in `docs/guides/deployment.md` and `docs/reference/public-surface.md`.

## Persistent data and updates

Preserve Valkey, PostgreSQL, Qdrant and archive volumes across image updates. Back up database data, Valkey state and credential files together where features depend on them. Do not delete persistent volumes to address authentication or migration errors. Use matching Compose definitions and service images; validate rendered configuration with `docker compose config --quiet` before rollout.

PostgreSQL schema changes follow the versioned additive migration contract in `docs/adr/0087-automatic-additive-migrations.md`. Bundled storage may authorize automatic additions; external storage defaults to verify-only. Upgrades do not automatically downgrade databases. Feature-specific verification and rollback steps belong to the owning runbook.

## Protected capture and profiles

The standard stack separates browser control from its renderer and routes renderer/source traffic through capture egress. Protected deployments use the supplied compose overlays and must validate subnet non-overlap with host and Docker routes before starting. Do not enable a partial source proxy overlay without its corresponding guarded networks. See `docs/guides/deployment.md` and `docs/runbooks/README.md`.

## CI runners and repository protection

GitHub Actions CI jobs, including the Docker integration lane and answer evaluations, use GitHub-hosted `ubuntu-latest` runners. Docker integration tests admit eligible same-repository pull requests, merge groups and release qualification; fork pull requests are excluded. The fork protections are defense in depth, not a substitute for platform controls: workflows evaluated from a pull-request merge ref can be modified by that pull request.

The Docker workflow's `changes` job runs `scripts/ci_fork_pr_guard.py` for pull requests and fails classification when a fork changes `.github/workflows/**`. The integration job accepts pull requests only when the fork flag renders exactly as `false`; deleted-fork/null values remain excluded. GitHub expression loose equality can conflate null and false, so the workflow uses a string-rendered comparison instead of a direct boolean/null comparison. See [the fork-protection runbook](../docs/runbooks/self-hosted-runner-fork-protection.md) for the detector and verification procedure.

The runbook describes the runner posture as hosted execution with no direct or inherited self-hosted runner access for GroktoCrawl, and calls for requiring approval for external contributors. These are platform-level settings, not guarantees made by repository workflow code. Verify direct repository runner inventory, inherited organization runner-group access and approval policy in GitHub Settings; this page does not assert those live settings have been independently verified. Organization runner-group restrictions remain authoritative because repository code cannot prevent an altered workflow from requesting a self-hosted runner.

The main-branch ruleset verifier is a separate read-only check: `python3 scripts/enforce-branch-protection.py --verify-rulesets` uses GET requests to confirm the `main review policy` and `main required checks` rulesets exist by name, are active, and match the expected policy. A changed API-assigned ruleset ID is informational warning only; missing, inactive, or drifted rulesets fail verification. Service tests in `tests/service/test_enforce_branch_protection.py` cover the GET-only behavior and verification outcomes.

## CI secret boundaries and automated reviews

The [Droid Wiki Refresh workflow](../.github/workflows/droid-wiki-refresh.yml) runs after pushes to `main` and separates generation from publication using two GitHub environments. The read-only `wiki-refresh` job uses `wiki-inference`; it needs `WIKI_FACTORY_API_KEY` and `WIKI_LITELLM_API_KEY` secrets plus the `LITELLM_BASE_URL` and `LITELLM_MODEL` variables. It generates the incremental wiki and passes the pages as an artifact. The `wiki-publish` job uses `wiki-publish` with contents and pull-request write permissions to update the rolling `factory/droid-wiki` branch and open or update a pull request. `WIKI_PUBLISH_TOKEN` is optional; the workflow falls back to its `GITHUB_TOKEN`. Configure the secrets and variables in their respective environments. Environment definitions, reviewers and protection rules are GitHub settings; the workflow source alone does not establish those controls.

Droid auto-review has a separate no-secret intake and trusted review path. [Droid Review Intake](../.github/workflows/droid-review-intake.yml) is a pull-request workflow with no permissions and no secrets. It only signals readiness when `DROID_AUTO_REVIEW_ENABLED` is `true`, the actor is `magnus919`, the PR is non-draft and its head repository is this repository. [Droid LiteLLM Review](../.github/workflows/droid-nous-review.yml) handles the successful intake through `workflow_run` in the `droid-review` environment; its conditions further limit eligible runs and PRs. The review job reads bounded PR metadata and patch data, uses `DROID_REVIEW_LITELLM_API_KEY` with `LITELLM_BASE_URL` and `LITELLM_MODEL`, performs candidate and validation passes, and publishes an advisory comment bound to the reviewed commit. A maintainer-only `workflow_dispatch` route is also defined. The enablement variable and credentials must be configured in GitHub settings; their presence in workflow source does not confirm that automatic review is enabled.

External GitHub Actions in `.github/workflows/` are pinned to full commit SHAs; preserve that pinning when editing workflows.

## Jev compatibility automation

The weekly Jev compatibility workflow runs on the default branch and uses the GitHub `jev-ci` environment for the synthetic provider credential. The probe job receives `JEV_COMPATIBILITY_API_KEY` only as `JEV_CI_API_KEY`; the proposal job has no provider secret. It resolves the stable alias and compares exact model versions against synthetic fixtures. On a passing upgrade, it may open a reviewable PR that changes only the pinned model, with guarded recovery if a push succeeded but PR creation failed. See `.github/workflows/jev-compatibility.yml`, `scripts/check_jev_compatibility.py` and `docs/runbooks/jev-compatibility.md` for the gate and setup instructions.

## Operational checks

Check `docker compose ps`, service logs and health endpoints before routing traffic. Basic agent `/health` reports status; authenticated health carries expanded diagnostics. Internal scraper and semantic ports should remain private. Prometheus configuration and alerts are operator-managed; see [How to monitor](how-to-monitor/index.md). Security boundaries and required secrets are summarized in [Security](security.md).
