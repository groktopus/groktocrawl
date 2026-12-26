# By the numbers

Snapshot date: **2026-12-26**, at repository HEAD `7b4293c252d46a905249fe63da54179596fd7031`. Counts are reproducible checkout snapshots, not runtime capacity or performance measurements. All inventories use Git-tracked files at that commit and exclude `droid-wiki/`.

## Size

The source inventory has **1,026 files and 313,827 lines** across these source-file extensions: `.py`, `.js`, `.jsx`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.go`, `.rs`, `.java`, `.html`, `.htm`, `.css`, `.scss`, `.sh`, and `.bash`. Files present at this snapshot group as:

| Language | Files | Lines |
|---|---:|---:|
| Python | 1,004 | 312,051 |
| JavaScript | 6 | 1,041 |
| HTML | 7 | 390 |
| Shell | 9 | 345 |

```mermaid
xychart-beta
    title "Source lines by language"
    x-axis [Python, JavaScript, HTML, Shell]
    y-axis "Lines" 0 --> 320000
    bar [312051, 1041, 390, 345]
```

The inventory includes implementation, tests, fixtures, and scripts wherever they occur in the repository; categories are inferred from file extensions, not package boundaries. A path-based heuristic identifies **549 test files** and **88 configuration files**; these counts overlap the source inventory and each other. Configuration matching covers YAML, TOML, INI/CFG/CONF, common dotfiles, Dockerfiles, and Compose files. For example, [`pyproject.toml`](../pyproject.toml) defines the Python workspace, while [`docker-compose.yml`](../docker-compose.yml) describes the deployment graph.

## Activity

The 90 calendar days **2026-09-28 through 2026-12-26** contain **772 commits** by committer date. Monthly counts: September 52, October 472, November 46, and December 202 through the snapshot date. The October peak reflects concentrated project and test development, not a steady rate.

Frequently touched paths in that window, counted as commits with a change to the path:

- [`.github/workflows/runtime.yml`](../.github/workflows/runtime.yml): 49
- [`docs/adr/README.md`](../docs/adr/README.md): 49
- [`uv.lock`](../uv.lock): 41
- [`.github/workflows/docker.yml`](../.github/workflows/docker.yml): 36
- [`agent-svc/agent/routes/experimental_research.py`](../agent-svc/agent/routes/experimental_research.py): 36
- [`tests/service/test_experimental_runtime_workflow.py`](../tests/service/test_experimental_runtime_workflow.py): 34

These are churn indicators, not defects.

## Bot co-author trailer share

**17 of 772 commits (2.2%)** in the window have a `Co-authored-by` trailer whose identity text contains `[bot]` or `bot>`. This explicit trailer-matching method does not count assistant use without a matching trailer and does not establish what work a tool performed. No individual contributor statistics are included.

## Complexity snapshot

Largest source/test files by line count at HEAD include [`tests/integration/test_stack.py`](../tests/integration/test_stack.py) (11,258), [`agent-svc/agent/tests/test_stack.py`](../agent-svc/agent/tests/test_stack.py) (11,088), [`tests/integration/test_crawler.py`](../tests/integration/test_crawler.py) (6,149), [`agent-svc/agent/routes/experimental_research.py`](../agent-svc/agent/routes/experimental_research.py) (3,185), and [`tests/service/test_cli.py`](../tests/service/test_cli.py) (2,551). These counts measure file length only; test files may contain broad scenario coverage. No cross-service complexity score is reported because no consistent metric is defined for this snapshot.

## Related pages

For subsystem details, see [Services](services/index.md) and [Features](features/index.md).
