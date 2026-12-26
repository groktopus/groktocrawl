# Research and durable execution

Active contributors: Magnus Hedemark

## Standard agent research

The standard `/v2/agent` flow in `agent-svc/agent/routes/agent.py` starts or streams research through `agent-svc/agent/research/loop.py`. Research combines search discovery, source acquisition through scraper-svc, evidence budgeting and synthesis, with citation validation/recovery. The stream path publishes discovery events separately from accepted synthesis output; `agent-svc/agent/research/streaming.py` and related event modules define event behavior. Job-style agent requests use Valkey-backed job handling; streaming requests run inline and have a separate response contract. See [Search and grounded answers](search-answer.md).

## Durable live research

The `/experimental/research/v1` path implemented in `agent-svc/agent/routes/experimental_research.py` is a distinct execution contract, not simply a more persistent `/v2/agent` job. It is enabled only under configured server-side research controls. Admission captures policy and source scope; PostgreSQL retains source bytes and audited report/artifact sets, while Valkey holds scoped admission/ownership state, operation intents/receipts and terminal projections. `agent-svc/agent/experimental/live_runner.py` uses server-owned adapters. Leases, fencing, publication locks and cancellation/deletion rules protect state transitions.

Ambiguous external operation outcomes are not blindly retried: recovery checks committed results and preserves unknown outcomes rather than issuing an unrecorded paid dispatch. Terminal callbacks use a separate durable outbox; callback retries do not restart research. The feature's runtime availability must not be inferred from code presence or an accepted experiment proposal. Read [ADR-0070](../../docs/adr/0070-execute-live-durable-research.md) and the [durable research execution contract](../../docs/guides/durable-research.md) before changing this boundary.

| Source | Responsibility |
|---|---|
| `agent-svc/agent/routes/agent.py` | Standard agent/answer endpoints |
| `agent-svc/agent/research/loop.py` | Research and answer coordination |
| `agent-svc/agent/research/evidence.py` | Evidence construction and budgeting |
| `agent-svc/agent/research/citation_recovery.py` | Synthesis validation and bounded correction |
| `agent-svc/agent/routes/experimental_research.py` | Durable research public route and lifecycle controls |
| `agent-svc/agent/experimental/live_runner.py` | Server-owned live execution |
| `agent-svc/agent/experimental/durable_research.py` | Durable ledger contract and transitions |
| `agent-svc/agent/experimental/source_store.py` | Retained source storage |
| `agent-svc/agent/experimental/publication.py` | Result publication boundary |
| `common/research_config.py` | Runtime feature/admission controls |

Portal retained research is a scoped client to this capability; see [Portal saved research](portal-saved-research.md).
