# By the numbers

Snapshot date: **2026-12-29**, at repository HEAD `a7a95af6479accdb9ec8f03643b35126ee0f383f`. Counts are reproducible checkout snapshots, not runtime capacity or performance measurements. All inventories use Git-tracked files at HEAD and exclude `droid-wiki/`.

## Size

The source inventory has **1,027 files and 314,280 lines** across `.py`, `.js`, `.jsx`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.go`, `.rs`, `.java`, `.html`, `.htm`, `.css`, `.scss`, `.sh`, and `.bash`. Non-empty language groups at this snapshot are:

| Language | Files | Lines |
|---|---:|---:|
| Python | 1,005 | 312,504 |
| JavaScript | 6 | 1,041 |
| HTML | 7 | 390 |
| Shell | 9 | 345 |

```mermaid
xychart-beta
    title "Source lines by language"
    x-axis [Python, JavaScript, HTML, Shell]
    y-axis "Lines" 0 --> 320000
    bar [312504, 1041, 390, 345]
```

Method: inventory files in `git archive HEAD`, excluding `droid-wiki/`; group extensions as shown above and count newline-delimited lines, including an unterminated final line. The inventory includes implementation, tests, fixtures, and scripts, so language and file counts are not package-boundary counts. Path heuristics identify **552 test files** (basename starts with `test` or path is under a `tests/` directory) and **87 configuration files** (YAML, TOML, INI/CFG/CONF, selected common dotfiles, Dockerfiles, and Compose files). These counts overlap the source inventory and each other. For example, [`pyproject.toml`](../pyproject.toml) defines the Python workspace, while [`docker-compose.yml`](../docker-compose.yml) describes the deployment graph.

## Activity

The trailing 90 days through the HEAD timestamp (**2026-09-30 16:27 UTC through 2026-12-29 16:27 UTC**) contain **751 commits** by committer timestamp. Monthly counts by committer date: September 30, October 472, November 46, and December 203 through the snapshot date. The October peak reflects concentrated project and test development, not a steady rate.

Frequently touched paths in that window, counted as commits with a change to the path:

- [`.github/workflows/runtime.yml`](../.github/workflows/runtime.yml): 45
- [`docs/adr/README.md`](../docs/adr/README.md): 43
- [`uv.lock`](../uv.lock): 38
- [`.github/workflows/docker.yml`](../.github/workflows/docker.yml): 33
- [`agent-svc/agent/routes/experimental_research.py`](../agent-svc/agent/routes/experimental_research.py): 32
- [`tests/service/test_experimental_runtime_workflow.py`](../tests/service/test_experimental_runtime_workflow.py): 30

These are churn indicators, not defects.

## Bot co-author trailer share

**17 of 751 commits (2.3%)** in the window have a `Co-authored-by` trailer whose identity text contains `[bot]` or `bot>`. This explicit trailer-matching method does not count assistant use without a matching trailer and does not establish what work a tool performed. No individual contributor statistics are included.

## Complexity snapshot

Largest source/test files by line count at HEAD include [`tests/integration/test_stack.py`](../tests/integration/test_stack.py) (11,258), [`agent-svc/agent/tests/test_stack.py`](../agent-svc/agent/tests/test_stack.py) (11,088), [`tests/integration/test_crawler.py`](../tests/integration/test_crawler.py) (6,149), [`agent-svc/agent/routes/experimental_research.py`](../agent-svc/agent/routes/experimental_research.py) (3,185), and [`tests/service/test_cli.py`](../tests/service/test_cli.py) (2,551). These counts measure file length only; test files may contain broad scenario coverage. Line volume is not a measure of behavioral or architectural complexity, and no cross-service complexity score is reported because no consistent metric is defined for this snapshot.

## Related pages

For subsystem details, see [Services](services/index.md) and [Features](features/index.md).
