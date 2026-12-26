# Configuration

Runtime settings are supplied through environment variables and the root `.env` file loaded by Compose. `.env.sample` is the starting point for names, defaults and safety notes; `docs/reference/public-surface.md` provides a checked list of configuration keys. Keep production secrets in protected files or a secret manager, not in the repository.

## Core settings

| Area | Common settings | Notes |
|---|---|---|
| Public API | `API_KEY`, `LOG_LEVEL`, `GROKTOCRAWL_REVISION` | API auth is optional but recommended; without it the API is open. |
| Model | `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_TOKEN_PARAMETER`, token budgets, `LLM_CALL_TIMEOUT` | All configured models must accept the selected token-budget field. Fixture model runs only under fixture profile. |
| Search | `SEARXNG_URL`, `BRAVE_API_KEY`, `ENGINE_SEMANTICSCHOLAR_API_KEY`, optional `TYPESAFE_API_KEY` | TypeSafe is explicit paid routing opt-in. |
| Storage and vectors | `VALKEY_URL`, durable research PostgreSQL settings, `QDRANT_URL`, `VECTOR_STORE_MODE`, `RESEARCH_MEMORY_VECTOR_MODE` | Page index and research-memory vectors have separate modes. |
| Service security | `SCRAPER_URL`, `SEMANTIC_URL`, service-token file paths, portal origin and secret files | Keep internal URLs and credentials private. |
| Capture and capacity | `SCRAPER_PROXY_URL`, politeness and browser limits, cache TTLs, admission limits | Follow network and capacity guidance in `.env.sample` and deployment guide. |

## Token budget selection

`LLM_TOKEN_PARAMETER` selects `max_tokens` or `max_completion_tokens` explicitly. No automatic model-name conversion occurs. `LLM_MAX_TOKENS` and `LLM_MAX_COMPLETION_TOKENS` configure the corresponding limits; per-request model overrides use the same selected field. Consult `.env.sample` before changing provider-specific limits.

## Configuration source of truth

Use `.env.sample` and `docker-compose.yml` together: Compose may set internal service defaults or profile-specific values not intended for public override. The inventory checker catches drift in the documented key list. See [Deployment](../deployment.md) and [Security](../security.md).
