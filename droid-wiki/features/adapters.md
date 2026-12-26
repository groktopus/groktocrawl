# Site adapters

Active contributors: Magnus Hedemark

Adapters are the scraper's pre-pipeline extension point for sources whose content is better retrieved through a site-specific API or specialized conversion. `scraper-svc/scraper/adapters/base.py` defines the adapter contract, registration decorator and registry; `scraper-svc/scraper/fetch.py` invokes adapter dispatch before the normal acquisition path. The available adapters are discovered from the package rather than represented by a fixed count.

Adapters can have their own fetch/normalization behavior and return scrape-shaped results. The standard pipeline remains an important fallback when an adapter fails or does not accept a URL. Shared destination checks and response limits remain relevant: the adapter mechanism is not a security exemption. Consult [Scraping pipeline](scraping-pipeline.md) for the conditional flow and [Security and capture egress](security-capture-egress.md) for outbound policy.

| Source | Role |
|---|---|
| `scraper-svc/scraper/adapters/base.py` | `SiteAdapter`, context, registry and decorator |
| `scraper-svc/scraper/adapters/_helpers.py` | Shared adapter helpers |
| `scraper-svc/scraper/adapters/` | Site-specific implementations |
| `scraper-svc/scraper/fetch.py` | Adapter-first dispatch and fallback |

Concrete implementation families include source-code hosting, social content, video transcripts, security databases and hosted job-board/blog platforms. Keep adapter-local assumptions behind the shared contract so the main fetch path can continue to provide quality, cache and safety behavior consistently.
