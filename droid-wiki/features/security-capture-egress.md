# Security capture egress

Active contributors: See [maintainers](../maintainers.md) for current subsystem ownership.

## Purpose

GroktoCrawl validates destinations for outbound scraping and browser traffic, then routes browser acquisition through isolated renderer and capture-egress services. These controls protect internal services and special-use networks from user-supplied URLs; the current release also tightens resource limits across acquisition and dependent services.

## How it works

The scraper checks the source destination and redirects, including connection-time validation for direct HTTP. Browser work runs in an isolated renderer and uses the guarded capture gateway for outbound access. The gateway applies destination policy to browser and downloader traffic. Internal scraper and semantic calls use distinct credentials, while their services remain private in the supplied Compose deployment. See `SECURITY.md` for the operator-facing security summary and `docs/guides/deployment.md` for ingress and secret requirements.

```mermaid
graph LR
    Client -->|URL| Agent
    Agent -->|authenticated request| Scraper
    Scraper -->|validate destination and redirects| Policy
    Scraper -->|browser work| Renderer
    Renderer -->|guarded outbound traffic| Gateway
    Gateway -->|approved destination| Internet
```

## Release changes

The 1.2.4 release (2026-12-23) records a set of security and compatibility changes in `CHANGELOG.md`: connection-time destination checks and redirect validation, isolated browser rendering, private scraper and semantic service ingress, bounded batch worker scheduling, route-template metric labels, incremental bounded sitemap decompression, and tighter authenticated GitHub adapter requests. It also documents behavioral changes such as browser gateway ports being limited to 80 and 443, and the removal of the published FlareSolverr control port.

These release notes describe shipped behavior and operator consequences. They do not replace the detailed runtime contracts in the related feature pages or the runbooks.

## Key source files

| File | Purpose |
| --- | --- |
| `SECURITY.md` | Private reporting instructions and high-level security features |
| `CHANGELOG.md` | Release 1.2.4 security changes and compatibility notes |
| `docs/guides/deployment.md` | Deployment ingress, credentials, and direct-client migration guidance |
| `capture-egress-svc/` | Guarded outbound network service for capture traffic |
| `scraper-svc/scraper/` | Scraper acquisition and destination validation |
| `browser-svc/` | Isolated browser renderer |

## Related pages

- [Security](../security.md) covers trust boundaries, credentials, and operator requirements.
- [Scraping pipeline](scraping-pipeline.md) describes acquisition stages.
- [Deployment](../deployment.md) documents Compose network and service configuration.
