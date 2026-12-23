# GroktoCrawl Runbooks

Operational runbooks for common incidents and maintenance procedures.

Owner: GroktoCrawl maintainers

## Alert Runbooks

- [HighJobErrorRate](high-job-error-rate.md)
- [QueueDepthSpike](queue-depth-spike.md)
- [ServiceDown](service-down.md)

## Maintenance Procedures

- [InterruptedJobs](interrupted-jobs.md) — identify and reconcile jobs stranded in `processing` after a restart
- [ReleaseDependencyTriage](release-dependency-triage.md) — weekly routine for triaging dependabot, pip-audit, and release-please PRs
- [Release Images](release-images.md) — promote verified published image indexes to stable and version tags
- [Retained portal research rollback](portal-retained-research-rollback.md) — pause admissions, preserve compatible readers and rehearse restore in isolation

## Emergency Procedures

- [Emergency Branch Protection Bypass](emergency-branch-protection-bypass.md)

---

## Service Health Check

These examples use standard Compose. The semantic service requires an indexing profile. With protected capture, check the scraper container health via `docker compose ps` because its worker uses a Unix socket. Supply the agent API key for detailed health and metrics when authentication is enabled.

```bash
# Check all services
docker compose ps

# Per-service health endpoints
curl -s http://localhost:8080/health   # agent-svc
docker compose exec -T scraper-svc python -c 'import urllib.request as u; print(u.urlopen("http://127.0.0.1:8001/health", timeout=5).read().decode())'   # scraper-svc
docker compose exec -T semantic-svc python -c 'import urllib.request as u; print(u.urlopen("http://127.0.0.1:8003/health", timeout=5).read().decode())'   # semantic-svc
curl -s http://localhost:8082/health   # portal-svc
```

## Restart a Service

```bash
docker compose up -d --force-recreate <service-name>
# Example:
docker compose up -d --force-recreate scraper-svc
```

## Valkey (Redis) Recovery

If Valkey is unavailable or the container will not start:

```bash
# Inspect the failure, restart or recreate the service, then verify it responds.
docker compose logs --tail=200 valkey
docker compose up -d --force-recreate valkey
docker compose exec valkey valkey-cli PING
```

## Qdrant Recovery

```bash
# Check Qdrant health
curl -s http://localhost:6333/health

# Restart Qdrant
docker compose restart qdrant

# If Qdrant OOMs (common with large indexes):
# The docker-compose.yml already sets mem_limit: 4g.
# If needed, increase: docker compose up -d --force-recreate qdrant
```

## Logs

```bash
# View logs for a specific service
docker compose logs -f agent-svc

# View recent errors across all services
docker compose logs --tail=200 | grep -i error
```

## Common Error Patterns

### "Playwright browser probe failed"
The scraper-svc couldn't start Chromium. Check:
- Docker host has enough memory (Chromium needs ~500MB)
- `--no-sandbox` is in the launch args (Dockerfiles handle this)

### "Connection refused" to Valkey
Valkey isn't ready yet. Wait for the health check to pass:
```bash
docker compose ps valkey
```

### "Qdrant OOM" / semantic-svc 503
Qdrant ran out of memory. Restart with higher memory limit or reduce index size.

## Monitoring

- agent-svc metrics: `curl http://localhost:8080/metrics`
- semantic-svc metrics: `docker compose exec -T semantic-svc python -c 'import urllib.request as u; from common.service_auth import service_auth_headers; print(u.urlopen(u.Request("http://127.0.0.1:8003/metrics", headers=service_auth_headers("semantic")), timeout=5).read().decode())'`
- Grafana dashboard: `docs/grafana/semantic-svc-dashboard.json`

- [Browser/scraper resource study and limits](../experiments/memory-soak/results.md) — bounded post-repair evidence and retained operational limits.

- [Model readiness probe outcomes](model-readiness.md) — streaming preflight uncertainty and failure classifications.
