#!/bin/sh
# Rehearse the retained portal on the CI storage fixture, never a live Compose project.
set -eu
case "${COMPOSE_PROJECT_NAME:-}" in
  research-ci-*|portal-rollback-*) ;;
  *) echo 'Use a disposable research storage Compose project.' >&2; exit 2 ;;
esac
if [ "$#" -ne 1 ]; then
  echo 'Usage: sh scripts/rehearse-portal-rollback.sh <private-evidence-directory>' >&2
  exit 2
fi
export COMPOSE_FILE=compose.research-storage.yml
export COMPOSE_PROFILES=storage
umask 077
mkdir -p "$1"
evidence="$(cd "$1" && pwd -P)"
scratch="$(mktemp -d "$evidence/.portal-restore.XXXXXX")"
trap 'rm -rf "$scratch"' EXIT
trap 'exit 130' INT TERM
mkdir "$scratch/source" "$scratch/restored"

docker compose config --quiet
docker compose run --rm -T --no-deps --pull never \
  --volume "$scratch/source:/portal-archives" storage-adapter portal-rollback-seed \
  > "$scratch/seed.json"
docker compose exec -T research-postgres pg_dump -U research_owner \
  -d research_experiment --no-owner --no-privileges > "$scratch/backup.sql"

start="$(python3 -c 'import time; print(time.monotonic_ns())')"
docker compose exec -T research-postgres createdb -U research_owner research_portal_rollback_restore
docker compose exec -T research-postgres psql -X -U research_owner \
  -d research_portal_rollback_restore --set=ON_ERROR_STOP=1 --single-transaction \
  < "$scratch/backup.sql" > "$evidence/postgres-restore.log"
cp -p "$scratch/source"/gc-*.zip "$scratch/restored/"
docker compose run --rm -T --no-deps --pull never \
  --volume "$scratch/restored:/portal-archives" -e PGDATABASE=research_portal_rollback_restore \
  storage-adapter portal-rollback-verify < "$scratch/seed.json" > "$scratch/result.json"

python3 - "$scratch/result.json" "$start" > "$evidence/portal-rollback-result.json" <<'PY'
import json
from pathlib import Path
import sys
import time

report = json.loads(Path(sys.argv[1]).read_text())
report["restore_and_verification_ms"] = (time.monotonic_ns() - int(sys.argv[2])) // 1_000_000
print(json.dumps(report, indent=2, sort_keys=True))
PY
cat "$evidence/portal-rollback-result.json"
