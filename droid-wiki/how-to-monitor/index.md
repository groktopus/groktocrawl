# How to monitor

The repository includes structured application logs, health probes and Prometheus/OpenMetrics endpoints, but does not bundle a general Prometheus server, tracing backend or universal alerting stack. Operator runbooks and the optional semantic Grafana dashboard are the actionable monitoring sources: `docs/runbooks/README.md` and `docs/grafana/semantic-svc-dashboard.json`.

## Health and logs

Use `docker compose ps` and service health checks to see container readiness. Agent `/health` without credentials returns aggregate status; authenticated health exposes more diagnostics. Semantic service `/ready` and authenticated `/health` have different meanings; a healthy model/service probe does not prove a representative vector query succeeds. See `docs/guides/deployment.md` for endpoint caveats.

Logs are available through `docker compose logs --tail=200 <service>` and `docker compose logs -f <service>`. `LOG_LEVEL` controls service logging. Keep logs private because operational metadata can include request paths and identifiers; do not log credentials, captured bodies or prompt contents.

## Metrics

Agent `/metrics` exposes request, job and subsystem metrics. When `API_KEY` is enabled, scrape it with a protected Bearer credential. The semantic service exposes metrics on its internal endpoint; use its service token for authenticated inspection. Example collection commands are in `docs/runbooks/README.md`. A Grafana dashboard for semantic index capacity and inference/search behavior is `docs/grafana/semantic-svc-dashboard.json`.

Metrics are not equivalent to distributed traces. This repository's documented operator surface does not define a tracing backend or a universal alert manager. Configure Prometheus and alert delivery in the deployment environment. Existing alert procedures cover service-down, queue-depth and job-error conditions in `docs/runbooks/service-down.md`, `docs/runbooks/queue-depth-spike.md` and `docs/runbooks/high-job-error-rate.md`.

## Runbooks

Start with `docs/runbooks/README.md` for health commands, log commands, Valkey/Qdrant checks and links to incident procedures. For uncertain jobs after restart, use `docs/runbooks/interrupted-jobs.md`; do not blindly resubmit an `OUTCOME_UNKNOWN` operation. [Deployment](../deployment.md) describes persistent-state and restart boundaries.
