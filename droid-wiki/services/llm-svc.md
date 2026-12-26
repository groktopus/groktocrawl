# llm-svc

Active contributors: Magnus Hedemark

## Purpose

`llm-svc` is a deterministic OpenAI-compatible model fixture for local and automated tests, not a production model gateway. Its FastAPI implementation is `llm-svc/llm_svc/app.py`; it supports controlled chat-completion responses and scenarios for streaming, errors, truncation, refusal, invalid schema output, contradictory evidence and grounded-answer evaluations.

## Test behavior

The fixture makes model-facing workflows reproducible without a remote provider. Scenario selection allows test suites to exercise transport and synthesis failure cases. Diagnostics deliberately avoid retaining prompt or secret data. Use isolated test configuration and do not point a production deployment at this fixture.

| Source | Responsibility |
|---|---|
| `llm-svc/llm_svc/app.py` | OpenAI-compatible fixture routes, scenario responses and diagnostics |
| `agent-svc/agent/llm.py` | Agent-side configured model client |
| `tests/integration/` | Multi-service acceptance using explicit test fixtures |

## Integration

The service is selected through the same model base URL configuration used by the agent. Its deterministic behavior is useful for API, streaming and answer tests; it does not stand in for production-provider compatibility, credentials, limits or quality. See [Research and durable execution](../features/research-durable-execution.md).
