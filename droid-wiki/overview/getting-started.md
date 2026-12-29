# Getting started

The quickest local path is the fixture-backed Docker Compose profile, which starts a local model fixture and test websites without external provider credentials. For a real deployment, use the standard profile with configured model, search, and API credentials; the supported setup is described in `README.md` and `docs/guides/deployment.md`. Playwright's browser installer disables Node's JIT when building the browser or scraper image for ARM64 under emulation, but leaves native ARM64 and other builds unchanged. `browser-svc/Dockerfile` and `scraper-svc/Dockerfile` contain the build condition.

## Prerequisites

- Docker Engine with Docker Compose plugin.
- `uv` and Python 3.12 for tests run directly from the checkout.
- A disposable development checkout for running the fixture stack. Do not point these commands at production data.

## Fixture demo

Create `.env` only if it does not already exist, then start the fixture services:

```bash
test -f .env || cp .env.sample .env
docker compose --profile fixture up --build -d
curl http://localhost:8080/health
./groktocrawl scrape https://example.com
```

The fixture profile starts `llm-svc`, fixture websites, and a fixture agent alongside the normal stack. The host-facing API defaults to port 8080. Check `.env.sample` and the `fixture` profile in `docker-compose.yml` before adding credentials or exposing ports.

## Production minimum

Configure a model provider with `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL`, web search with `BRAVE_API_KEY`, and API authentication with `API_KEY`. Then start the standard stack without the fixture profile:

```bash
docker compose up --build -d
curl http://localhost:8080/health
./groktocrawl scrape https://example.com
```

Do not expose an unauthenticated API to an untrusted network. The portal and internal service network need their own deployment access controls. Review `docs/guides/deployment.md` for public ingress, secrets, storage, and backup guidance.

## Run the fast tests

From a checkout with the locked dependencies available:

```bash
uv sync --locked --no-dev --group fast-tests
PYTHONPATH=agent-svc:scraper-svc:llm-svc:parse-svc:portal-svc:browser-svc:semantic-svc:. \
  uv run --no-sync pytest tests/unit/ tests/service/ --no-cov
```

These are Docker-free unit and service tests. Full integration tests need the isolated fixtures and dependencies provisioned by the CI workflows; the fast command is not a substitute. `CONTRIBUTING.md` documents the local checks and `docs/guides/deployment.md` covers live-stack health checks.

## Optional capabilities

Semantic indexing and vector retrieval need the `indexing` profile and a pre-created model cache volume. PostgreSQL profiles and their migration requirements are separate; do not enable a pgvector mode before following the documented backfill, parity, and rollback procedure in `docs/runbooks/research-memory-pgvector.md`. Other opt-in profiles, including MCP and protected Flare, are listed in `docker-compose.yml` and the deployment guide.

## Related pages

For configuration details, see [Configuration](../reference/configuration.md).
