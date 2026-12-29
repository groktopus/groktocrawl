# common/

Active contributors: Magnus Hedemark

## Purpose

`common/` contains cross-service contracts and utilities imported by multiple processes. It is not a deployable service. Changes here can affect several trust boundaries at once, especially source destination validation and internal service authentication.

| Source | Responsibility |
|---|---|
| `common/capture_destination.py` | Strict authority parsing, address vetting, resolve/connect and peer pinning |
| `common/source_http.py` | Shared source HTTP transport primitives |
| `common/url.py` | URL/domain and private-host utilities |
| `common/service_auth.py`, `common/service_auth_init.py` | Internal service credential validation and initialization |
| `common/middleware.py` | Shared request ID and middleware support |
| `common/portal_owner.py`, `common/portal_credentials.py` | Portal identity/credential contracts |
| `common/features.py`, `common/research_config.py` | Feature and research-mode configuration |
| `common/retry.py`, `common/circuit_breaker.py` | Bounded retry and circuit-breaker primitives |
| `common/metrics.py`, `common/stage_metrics.py`, `common/analytics.py` | Cross-service telemetry helpers |

## Network and trust contracts

`common/capture_destination.py` separates parsing, resolution, validation and connection so callers can avoid a second DNS lookup between checking and dialing. It provides shared primitives rather than a complete HTTP client, redirect policy or browser sandbox. Callers must retain their own protocol, redirect and lifecycle controls. `common/service_auth.py` handles service-to-service trust; internal service credentials are distinct from public API keys.

These helpers underpin [Security and capture egress](../features/security-capture-egress.md) and are consumed by [Scraper service](scraper-svc.md), [Browser service](browser-svc.md) and [Capture egress service](capture-egress-svc.md).
