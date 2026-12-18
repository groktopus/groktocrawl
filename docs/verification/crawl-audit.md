# Crawl audit acceptance

The [plan](../plans/crawl-audit.md) defines gates A1 through A8. The independent
[fixture](../../tests/service/test_crawl_audit_baseline.py) uses the real BFS
engine and controlled scraper and discovery transports. Run with pytest
on that file. No credentials or live site are required.

| Ledger | Original | Repaired |
|---|---:|---:|
| Scrape calls including two child retries on the original 404 | 8 | 6 |
| HTML discovery requests including redirect follow | 5 | 6 |
| Retained pages | 3 | 4 |
| Robots exclusions | 1 | 1 |
| Path exclusions | 1 | 1 |
| Distinct broken targets expected | 1 | 0 |
| Broken canonical targets expected | 1 | 0 |
| Duplicate title groups expected | 1 | 0 |
| Missing and empty alt counts expected | 1 each | 1 each |

The alias /old redirects to /a and has identical content. At the depth
boundary the child-only policy excludes /later from /a. A second link
to /a/later is eligible but unvisited. Neither target may be probed. /private is denied and /skip
is filtered. The external lookalike host is outside scope. /b canonicalizes
to /gone. The repair restores /gone and changes /b's title.

The two baseline cases passed on a4709fe3 before modifying runtime code.
Report and interface checks remain pending until implementation. Record
the tested heads, commands and observed outcomes here at closeout.
