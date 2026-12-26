# Scrape caching

Active contributors: Magnus Hedemark

The scraper cache is implemented in `scraper-svc/scraper/cache.py` and integrated into the conditional fetch flow in `scraper-svc/scraper/fetch.py`. It stores scrape results in Valkey and uses freshness-aware revalidation, including ETag and Last-Modified where available, content hashing, and per-domain TTL policy. It can return cached content, perform a conditional request, or defer/background a revalidation depending on tier and request path; it is not a single uniform cache hit policy.

Cache controls include freshness/TTL settings and domain overrides in scraper configuration. Stable content can extend effective freshness, while repeatedly changing content receives tighter TTL bounds. Cache results preserve source/extraction metadata and validators so revalidation can distinguish unchanged content from refreshed output. Crawl's `maxAge`/`minAge` controls are a separate job-level cache contract implemented by `agent-svc/agent/crawl_cache.py`.

| Source | Role |
|---|---|
| `scraper-svc/scraper/cache.py` | Cache lookup, storage and conditional revalidation |
| `scraper-svc/scraper/fetch.py` | Cache dispatch integration with adapters and tiers |
| `scraper-svc/scraper/settings.py` | Scraper cache configuration |
| `agent-svc/agent/crawl_cache.py` | Crawl-specific freshness and cache-only semantics |

Cache behavior interacts with the [Scraping pipeline](scraping-pipeline.md). It does not make fetches or downstream indexing transactional.
