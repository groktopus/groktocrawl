# Scheduled monitors

Active contributors: Magnus Hedemark

Agent-svc exposes monitor CRUD in `agent-svc/agent/routes/monitor.py`; `agent-svc/agent/monitor.py` stores configurations and bounded history in Valkey and runs scrape-change or search-new-result checks. Scheduling is external to request handling: the documented deployment invokes monitor checks through Ofelia. Creating a monitor does not itself start an independent in-process timer.

Scrape monitors retain the prior content and compute a bounded diff; search monitors retain seen URLs and report new results. Optional webhook notification targets are validated before outbound delivery. Check failure, history retention and scheduler invocation are distinct from API job processing.

| Source | Purpose |
|---|---|
| `agent-svc/agent/routes/monitor.py` | Monitor create/list/get/update/delete and trigger routes |
| `agent-svc/agent/monitor.py` | Valkey config/history, check and diff logic |
| `agent-svc/agent/webhook.py` | Validated outbound callback transport |
| `docker-compose.yml` | Scheduler deployment wiring |

For durable job-completion callbacks, see [Monitors and webhooks](monitors-webhooks.md); the job outbox uses stable webhook IDs and at-least-once delivery, which is a distinct mechanism from scheduled monitor checks.
