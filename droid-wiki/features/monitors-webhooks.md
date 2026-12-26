# Monitors and webhooks

Active contributors: Magnus Hedemark

## Scheduled monitors

The monitor API routes in `agent-svc/agent/routes/monitor.py` create, list, update, delete and inspect scrape or search monitors. Configurations and recent history are stored in Valkey by `agent-svc/agent/monitor.py`. Scheduled execution is driven by the deployment's scheduler (Ofelia in the documented stack) invoking the monitor check command; API creation alone is not a per-monitor in-process timer. Scrape monitors compare page content; search monitors track newly observed result URLs and store bounded history.

Monitor notifications use configured webhooks after checks. `agent-svc/agent/monitor.py` validates outbound destinations before sending and uses `WebhookStatusTransport` from `agent-svc/agent/webhook.py` to close callback responses without buffering or decoding their bodies. Webhook delivery must not be described as an exactly-once guarantee.

## Job terminal webhooks

For asynchronous jobs, terminal delivery intent is persisted through the Valkey job outbox. `agent-svc/agent/store.py` owns stable event identity, leases and delivery state; `agent-svc/agent/webhook.py` implements outbound delivery and retry mechanics. Delivery is at-least-once: receivers should deduplicate stable `webhookId` values. A failed callback retry is separate from rerunning the job. Direct delivery outside the durable outbox remains best-effort.

| Source | Responsibility |
|---|---|
| `agent-svc/agent/routes/monitor.py` | Monitor management endpoints |
| `agent-svc/agent/monitor.py` | Valkey config/history, checks and diff/new-result detection |
| `agent-svc/agent/webhook.py` | Destination validation and HTTP delivery |
| `agent-svc/agent/routes/webhook.py` | Webhook configuration/testing endpoint surface |
| `agent-svc/agent/store.py` | Durable terminal webhook outbox and leases |
| `docker-compose.yml` | Scheduler and service deployment wiring |

See [Crawl jobs and audits](crawl-jobs-audits.md) for crawl-specific job events and [Agent service](../services/agent-svc.md) for job execution semantics.
