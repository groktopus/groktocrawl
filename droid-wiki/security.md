# Security

GroktoCrawl processes untrusted URLs, credentials, captured page content and durable research artifacts. The trust boundaries are enforced across the agent, internal service authentication, destination validation and isolated renderer networks. Relevant implementation and operator procedures are in `agent-svc/agent/auth.py`, `common/`, `scraper-svc/scraper/`, `capture-egress-svc/` and `docs/guides/deployment.md`.

## Public API credentials

Set a high-entropy `API_KEY` and place the API behind TLS and trusted ingress controls. Without it, public API routes are open and responses carry a security warning. Keep API keys and provider keys out of browser code, request logs and source control. `/health` supports an unauthenticated minimal probe; `/metrics` requires API authentication when enabled. API auth is shared-key caller scope, not individual-user identity.

Internal scraper and semantic services use distinct service credentials provisioned by `service-auth-init`; these are not interchangeable with the public API key. Mount tokens read-only and transmit them only over trusted internal service paths. Portal retained-owner mode has separate proxy and owner tokens and relies on a trusted proxy that strips client-supplied identity headers. Follow the exact ingress and secret-mount requirements in `docs/guides/deployment.md`.

## URL and browser egress

The scraper validates source destinations and redirects, pins vetted addresses for direct HTTP, and blocks private and special-use destinations by policy. The guarded capture gateway applies destination policy to isolated browser and downloader traffic. Keep `SCRAPER_PRIVATE_URL_ALLOWLIST` empty in public deployments; its exception is intended for controlled fixtures. Do not publish internal service ports to restore old integrations. See `docs/adr/0020-proxy-support-with-guardrails.md` and `docs/guides/deployment.md`.

Browser renderer and Flare recovery use isolated services and guarded egress. Treat captured page contents as untrusted input to downstream models. Challenge solving is best effort, not an access guarantee; unsupported barriers should remain failures rather than bypass policy.

## Webhooks and persistence

Outbound webhook destinations are validated, and optional `WEBHOOK_SECRET` signs deliveries. Async terminal events use a durable at-least-once outbox; validate receivers and deduplicate using the stable `webhookId`. Protect persisted Valkey, PostgreSQL, Qdrant and archive volumes as sensitive data. Session and research history may contain user questions and captured source content.

## Reporting

Report vulnerabilities privately by emailing magnus@groktop.us. Do not open public GitHub issues for security vulnerabilities. Include the affected component and version, and reproduction steps. Suggested mitigations are optional. GroktoCrawl does not run a bug bounty or provide payments, tips, gratuities, or other monetary rewards for security disclosures. Reporters may receive public credit if they wish to be acknowledged. The project targets acknowledgement within 48 hours and initial assessment within 5 business days; fix timelines depend on severity. See repository-root `SECURITY.md` for the full policy and supported-version scope. See [API reference](api/index.md) for auth headers and [Deployment](deployment.md) for operational secret and network handling.
