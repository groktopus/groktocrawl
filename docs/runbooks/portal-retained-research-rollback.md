# Roll back retained portal research

Use this runbook with the service owner's approval after qualifying the exact
candidate. It covers the portal-owned Ask, Deep Research, history and whole-run
ZIP path. The [public durable research API](../guides/durable-research.md)
and the legacy portal's v2 Ask and Deep Research remain available in compatible
images under their existing controls.

## Close the affected capability

| Objective | Effective controls |
|---|---|
| Pause portal Ask admissions | In `agent-svc`, set `FEATURE_PORTAL_RETAINED_RESEARCH_ASK=false`. |
| Pause portal Deep Research admissions | In `agent-svc`, set `FEATURE_PORTAL_RETAINED_RESEARCH_DEEP=false`. |
| Close whole-run ZIP admission and retrieval | In `agent-svc`, set `FEATURE_PORTAL_RETAINED_RESEARCH_WHOLE_RUN_EXPORTS=false`. |
| Restore the legacy portal home | In `portal-svc`, set `FEATURE_PORTAL_RETAINED_RESEARCH=false`. This also closes the retained browser facade on that instance. |
| Contain an owner-isolation incident | Block delegated reads and writes at ingress immediately, including `/workspace`, `/research/api` and the private agent grant path. Set `FEATURE_PORTAL_RETAINED_RESEARCH_OWNERS=false` in both services. |

Keep the owner and presentation controls, native durable research flags, and
schema readiness enabled while pausing admissions. Existing portal runs then
retain compatible workers, status, events and history. Keep the ZIP control on
if users still need downloads. Use the ingress block first during an isolation
incident. Resume draining with a compatible worker on a private path after
containment. The legacy v2 portal is available by switching the home flag on a
compatible instance. Maintain a separate authenticated instance if the browser
history must remain reachable while the main home serves the legacy flows.
Use the same stable issuer and subject mapping for a separate retained portal.

## Capture the baseline and apply the gate

Record the approved Compose project, Docker context, effective agent and portal
image digests, relevant non-secret settings, backup locations, and owner for
the operation. Record the immutable previous and candidate image references.
Save the effective configuration privately. Verify the existing project and
file list before applying each change.

For a Compose deployment, set `PORTAL_DOCKER_CONTEXT`, `PORTAL_COMPOSE_PROJECT`,
`PORTAL_ENV_FILE`, `PORTAL_BASE_COMPOSE` and `PORTAL_SITE_COMPOSE` to its approved
values. Use a private `PORTAL_ROLLBACK_OVERLAY` containing only the intended
service-level environment and image overrides. Keep existing authentication,
network restrictions, routes and private mounts in the site configuration.

```sh
portal_compose() {
  docker --context "$PORTAL_DOCKER_CONTEXT" compose \
    --project-name "$PORTAL_COMPOSE_PROJECT" \
    --env-file "$PORTAL_ENV_FILE" \
    -f "$PORTAL_BASE_COMPOSE" -f "$PORTAL_SITE_COMPOSE" \
    -f "$PORTAL_ROLLBACK_OVERLAY" "$@"
}
portal_compose config --quiet
portal_compose config --images
portal_compose up -d --no-deps --no-build --pull never --wait agent-svc portal-svc
portal_compose ps
```

For a flags-only change, use the running image digests and recreate the
affected service names only. Compose waits for running or healthy containers.
Verify the intended behavior separately through authenticated capabilities and
retained reads. [Compose configuration](https://docs.docker.com/reference/cli/docker/compose/config/),
[Compose service update](https://docs.docker.com/reference/cli/docker/compose/up/).

After pausing both profiles, capabilities should show Ask and Deep unavailable.
Attempt fixture admission only in a disposable clone. A fresh owner request,
including one without a profile, must fail without creating a run. Check a
known owned run's status, recent-history entry and exact saved Copy digest.
When closing ZIP, capabilities should stop advertising `whole_run`, and an
existing whole-run download should close while Copy remains available.

## Drain and retain compatible readers

Use a read-only count from the effective portal execution ledger in a compatible
agent container. This command uses the same configured store as the running
agent. It returns states and counts without user content or credentials.

```sh
portal_compose exec -T agent-svc python - <<'PY'
from collections import Counter
import json

from fastapi import Request

from agent.app import app
from agent.routes.experimental_research import _durable_ledger

ledger = _durable_ledger(Request({"type": "http", "app": app}), portal=True)
counts = Counter(item.state for item in ledger.retained())
print(json.dumps(dict(counts), sort_keys=True))
PY
```

While admissions are closed, let compatible workers settle queued and claimed
runs. Inspect known pending IDs through the authenticated status route.
Continue only after admitted, accepted, running and cancellation-pending counts
are zero, and any pending ZIP jobs have completed or have been accounted for
under the private export runbook. Show that these observations remain stable
across two consecutive checks. Compare durable terminal status with PostgreSQL
publication before treating a disconnected run as failed. Leave uncertain
provider dispatches fenced. If authority is unavailable, keep admissions closed
and retain the compatible recovery image.

Take coordinated, private backups of PostgreSQL, Valkey and the dedicated ZIP
directory after drain. Pause mutations and background file cleanup for a common
recovery point. Confirm the backup includes portal execution state separately
from legacy runs and private archive bytes separately from database rows. Keep the destination name and the archive directory path
inside the compatible agent unchanged so retained destination revisions still match.
PostgreSQL's logical dump covers one database. Preserve separately managed
roles and grants as required. Do not combine independently captured live stores
and describe them as one recovery point. [PostgreSQL dump and restore](https://www.postgresql.org/docs/current/app-pgdump.html).

Prefer a flags-only rollback while existing owned records require the new
presentation or archive reader. For an image rollback, use the exact previous
digests and compatibility checks recorded in the rehearsal. Pass the approved
image override through `portal_compose` using the same commands above. A
pre-portal agent cannot serve new presentations or recover portal admissions.
Retain the additive schema and keep a compatible private reader whenever the
previous version cannot reopen retained results. A pre-isolation agent also
requires its public job and activity routes closed until private portal export
jobs expire. Preserve the authenticated ingress and all owner and destination
mapping. An application rollback keeps data in place. Restore data from backup
only through the separate recovery decision and verification procedure.

After rollback, verify the actual image IDs and health, the legacy intake
route, the closed capabilities, owner isolation, all retained result and ZIP
digests expected to remain readable, and the effective expiry. Hold traffic
closed on a mismatch. Record the time from authorized rollback start to those
checks passing, any backlog disposition and remaining unavailable operations.

## Disposable rehearsal and evidence

The PostgreSQL Storage Probes CI job invokes
`sh scripts/rehearse-portal-rollback.sh portal-rollback-evidence` after native
storage and archive checks. The script expects an existing disposable
`compose.research-storage.yml` project with populated core schema 16, the portal
presentation extension, the offline extension, Valkey, and a built candidate
storage adapter. It requires the test project-name prefix and the known
internal database addresses. It creates a new restore database and uses a
separate Valkey database and archive directory. It never reuses the source
database as a restore destination.

The rehearsal reports the clone restore and verification time separately
from download, admission and production measurements. It compares the retained
answer's Copy hash and expiry after removal of the restored execution record,
checks the preserved deletion and unreplayable operation, verifies a ZIP copy
with its stored checksum, tests cross-owner denial, and closes the controls
in the running candidate API with zero worker starts. The raw data and SQL
backup stay in private scratch and are removed after the probe. CI publishes
only the outcome report and PostgreSQL restore log. A passing synthetic run
qualifies these paths in the tested revision. Record and verify the exact
previous image, effective operator commands, job drain time and rollback
measurement on a populated deployment clone before production activation.
