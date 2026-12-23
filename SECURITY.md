# Security Policy

## Reporting a Vulnerability

GroktoCrawl is a self-hosted open source project. We take security
vulnerabilities seriously and appreciate responsible disclosure.

If you discover a security vulnerability, please report it privately by
emailing **magnus@groktop.us**.

Please do not open public GitHub issues for security vulnerabilities.

### What to Include

- A clear description of the vulnerability
- The affected component and version
- Steps to reproduce (proof of concept)
- Any suggested mitigation (optional but appreciated)

### Response Timeline

- **Acknowledgement:** Within 48 hours
- **Initial assessment:** Within 5 business days
- **Fix timeline:** Depends on severity — critical issues are typically
  resolved within a week

## Security Features

### API Authentication (v0.5.0+)

Set `API_KEY` in your `.env` file to enable bearer token authentication.
Send `Authorization: Bearer <key>` or `X-API-Key: <key>` to authenticated agent endpoints.

When no `API_KEY` is configured, every response includes an
`X-Security-Warning` header and a structured warning in the `/health`
endpoint body. The CLI prints a one-time warning on first use.

See the [README](README.md#security) for setup instructions.

### Private Network Protection (v0.5.0+)

The browser service and scraper service block navigation to:

- **RFC 1918** private IP ranges (10.x, 172.16-31.x, 192.168.x)
- **Loopback** (127.x, ::1)
- **Link-local** (169.254.x)
- **Cloud metadata endpoints** (169.254.169.254)
- **Docker host** (*.docker.internal)

### Internal service access

The supplied Compose files keep browser, scraper, semantic and parse services
off host ports. The protected scraper ingress and scale-out gateway are also
internal. Use the agent API for public requests. Review the
[direct-client migration guide](docs/guides/deployment.md#migrating-direct-scraper-and-semantic-clients)
when upgrading from an earlier release.

### Self-Hosted CI Runner Fork-PR Protection

Pull requests from forks run workflows from the PR merge ref, so in-repo
guards (fork conditions, detection steps) are defense in depth only — a
workflow edit can strip them. The authoritative control is platform-level
(org runner-group restriction and workflow-run approval). See
[docs/runbooks/self-hosted-runner-fork-protection.md](docs/runbooks/self-hosted-runner-fork-protection.md)
for the shipped in-repo controls (#562), the exact org-level remediation
steps (`allows_public_repositories=false`, optional
`restricted_to_workflows` + allowlist, "Require approval for all external
contributors"), and the residual risk while those org-level settings are
deferred.

## Supported Versions

We provide security fixes for the latest stable release only. Older versions
do not receive backports. See the [latest release](https://github.com/groktopus/groktocrawl/releases/latest)
for fixes and compatibility notes.

## Acknowledgments

We thank the following individuals for their responsible disclosures:

- **Bertie** — Reported the unauthenticated browser pivot and private
  network SSRF vector that led to the v0.5.0 security release.
- **Ahmad Hidayat** — Reported private-network access through scraper
  redirects, browser sessions, llms.txt generation and sitemap discovery.
- **An independent researcher** — Reported unauthenticated host access to
  the scraper and semantic services.
- **Rizhan** — Reported overlapping service exposure and SSRF issues and
  highlighted destination validation and diagnostic data concerns.
- **Nyxrowen** — Reported excessive batch worker allocation, redirect
  handling, unauthenticated service exposure, semantic migration target
  selection, sitemap request amplification, webhook event validation and
  implicit download overwrites.
- **Putri Laila** reported unbounded sitemap decompression and independently
  reported redirect and sitemap destination issues.
- **Flavaflap** independently reported scraper redirect handling and browser
  navigation risks. Flavaflap also reported disclosure of page metadata
  through crawl audits after redirects.
- **Alfa Haedar Ali** independently reported redirects on the scraper and
  metadata endpoints and direct exposure of the scraper service.
