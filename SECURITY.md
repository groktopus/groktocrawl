# Security Policy

> [!IMPORTANT]
> **<ins>NO BUG BOUNTY. NO MONETARY REWARDS.</ins>**
>
> GroktoCrawl does not pay bounties, rewards, tips, gratuities, or other
> compensation for security disclosures. We appreciate responsible disclosures
> and offer public credit, if desired.

## Reporting a Vulnerability

GroktoCrawl is a self-hosted open source project. We take security
vulnerabilities seriously and appreciate responsible disclosure.

If you discover a security vulnerability, please report it privately by
emailing **magnus@groktop.us**.

Please do not open public GitHub issues for security vulnerabilities.

### Recognition and Rewards

We're grateful to everyone who takes the time to responsibly report security
vulnerabilities. GroktoCrawl is an open source project run by an individual,
not by a company. We do not have a bug bounty program and are not in a
position to offer payments, tips, gratuities, or other monetary rewards for
security disclosures. What we can offer is our sincere thanks and public
credit for your contribution, if you wish to be acknowledged.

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

The GroktoCrawl maintainers developed the patches for these reports.

“First report” means the earliest actionable report we received.
We credit independent reports and local validation of the same issue.
Validation refers to the original behavior. It does not imply that a
researcher tested the release candidate.

- **Ahmad Hidayat** discovered and first reported the scraper redirect,
  browser script, llms.txt and sitemap discovery issues. He supplied local
  reproductions, including a simulated sitemap response.
- **An independent researcher** first reported unauthenticated scraper and
  semantic service exposure and supplied configuration and code evidence.
  They tested the semantic service’s authentication function in isolation
  with and without a configured key. They did not run the full service.
- **Rizhan** independently reported and locally reproduced redirect and
  discovery issues. Rizhan identified redirect risks in the browser,
  metadata fetcher and crawler through code review. Rizhan also reported
  service exposure, destination policy inconsistencies and diagnostic
  data exposure.
- **Nyxrowen** independently reported service exposure and redirects and
  supplied local validation of excessive batch worker allocation. Nyxrowen
  reported sitemap request amplification and measured both request growth
  and gzip expansion in local tests. Nyxrowen also reported semantic
  migration target selection, webhook filters, download overwrites, cache
  identity, job recovery, GitHub request scope, Substack responsiveness
  and enrichment scheduling.
  Nyxrowen also supplied local evidence on MCP export handling, request
  logging, portal capacity, credential scope, redaction and eval isolation.
- **Putri Laila** identified the sitemap decompression concern and supplied
  local evidence for redirects, nested sitemap requests and direct scraper
  access. She also reported semantic service exposure.
- **Flavaflap** independently discovered and reported scraper redirects,
  browser navigation risks and direct llms.txt fetching. Flavaflap identified
  the crawl audit disclosure and supplied local evidence for scraper redirects,
  audit metadata and links in generated output.
- **Alfa Haedar Ali** independently discovered and reported scraper redirects,
  including the metadata endpoint, and reported direct scraper exposure.
  He supplied local redirect test results.
- **Jo Arsy** reported that the shared clearance cache collected cookies
  from multiple origins and reused them across hosts. Jo supplied local
  browser evidence for both findings.
