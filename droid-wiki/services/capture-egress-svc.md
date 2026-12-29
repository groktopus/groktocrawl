# capture-egress-svc

Active contributors: Magnus Hedemark

## Purpose

`capture-egress-svc` provides bounded outbound proxying for source capture and a model-only proxy mode. The service is a network-policy boundary, not an HTTP scraping or TLS inspection service: CONNECT tunnels are relayed without terminating TLS. Its strict request parser, connection caps and destination validation live in `capture-egress-svc/capture_egress_svc/proxy.py`; startup is in `capture-egress-svc/capture_egress_svc/__main__.py`.

## Proxy behavior

The proxy accepts bounded HTTP/1.x requests, permits configured ports, resolves and validates a destination, then connects to the exact vetted peer through shared `common/capture_destination.py` primitives. It applies request/header/body/transfer/time bounds and fails closed for invalid or disallowed destinations. A separate health handler does not echo target URLs. Model traffic can use `capture-egress-svc/capture_egress_svc/model_proxy.py`, which limits access to fixed configured authorities and uses model-target connection validation.

| Source | Responsibility |
|---|---|
| `capture-egress-svc/capture_egress_svc/proxy.py` | HTTP proxy protocol, bounded relay, destination validation and health listener |
| `capture-egress-svc/capture_egress_svc/model_proxy.py` | Fixed-authority model-only proxy configuration |
| `capture-egress-svc/capture_egress_svc/__main__.py` | Process startup |
| `common/capture_destination.py` | Shared authority, resolution and pinned-connection primitives |
| `common/source_http.py` | Shared source transport policy client primitives |

## Integrations

Source clients in the scraper and other capture paths use configured transports to route outbound acquisition through this boundary. A separate model proxy protects configured LLM/CAPTCHA vision destinations. These are configuration-dependent paths; no claim that every deployment routes all traffic through the proxy should be inferred. See [Security and capture egress](../features/security-capture-egress.md) and [Scraper service](scraper-svc.md).
