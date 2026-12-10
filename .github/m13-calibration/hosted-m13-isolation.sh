#!/usr/bin/env bash
set -euo pipefail
calibration_dir="$(cd "$(dirname "$0")" && pwd)"
scratch="$(mktemp -d "${GITHUB_WORKSPACE:?}/.m13-fixture.XXXXXX")"
chmod 700 "$scratch"
image=m13-isolated-calibration
keeper=$(id -u):$(id -g)
proof_volume="m13-proof-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
proof_keeper="$proof_volume-keeper"
collector="$proof_volume-collector"
proof_mount="type=volume,source=$proof_volume,target=/proof"
treatment_volume="$proof_volume-treatment"
treatment_keeper="$treatment_volume-keeper"
treatment_mount="type=volume,source=$treatment_volume,target=/proof/launch"
trial=m13-000000000001-01
containers=(m13-control m13-treatment m13-control-store m13-treatment-store m13-control-fixture m13-treatment-fixture m13-external-fixture)
containers+=(m13-output-store m13-output-vector "$proof_keeper" "$collector" "$treatment_keeper")
networks=(m13-control-net m13-treatment-net m13-external-net m13-output-net)
cleanup() {
  local code=$?
  if [[ "$code" != 0 ]]; then
    for worker in m13-control m13-treatment; do
      docker logs --tail 30 "$worker" 2>&1 || true
    done
  fi
  docker rm -f "${containers[@]}" >/dev/null 2>&1 || true
  docker network rm "${networks[@]}" >/dev/null 2>&1 || true
  docker volume rm "$proof_volume" "$treatment_volume" >/dev/null 2>&1 || true
  docker image rm "$image" >/dev/null 2>&1 || true
  rm -rf -- "$scratch"
  return "$code"
}
trap cleanup EXIT
mkdir "$scratch/context"
git diff --exit-code "$BASE_REVISION" HEAD -- pyproject.toml agent-svc/pyproject.toml uv.lock
test "$(git rev-parse HEAD)" = "$CANDIDATE_REVISION"
git archive HEAD agent-svc/agent common scripts deploy/m13-benchmark/Dockerfile | tar -xf - -C "$scratch/context"
docker build --pull --tag "$image" \
  --build-arg "BASE_IMAGE=$BASE_IMAGE" \
  --build-arg "M13_REVISION=$CANDIDATE_REVISION" \
  --build-arg "M13_SOURCE_TREE=$(git rev-parse 'HEAD^{tree}')" \
  -f "$scratch/context/deploy/m13-benchmark/Dockerfile" "$scratch/context"
store_image=valkey/valkey@sha256:bed06242130285d540e3ab29a3a4128b72a05aeef0753d89320d5c1bd9a3998f
docker pull "$store_image"
# BuildKit can cache the base without registering it in the daemon image store.
docker pull "$BASE_IMAGE"
docker image inspect "$BASE_IMAGE" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' | grep -Fx "$BASE_REVISION"
for network in "${networks[@]}"; do
  python3 "$calibration_dir/docker-fixture-network.py" "$network"
done
docker volume create "$proof_volume" >/dev/null
docker run -d --name "$proof_keeper" --network none --user 0:0 \
  --mount "$proof_mount" --entrypoint sleep "$image" infinity >/dev/null
docker exec "$proof_keeper" chown "$keeper" /proof
copy_proof() {
  docker cp "$1" "$proof_keeper:/proof/$2"
  docker exec "$proof_keeper" chown -R "$keeper" "/proof/$2"
}
fixture() {
  docker create --name "m13-$1-fixture" --network "m13-$1-net" --cap-drop ALL \
    --network-alias browser-svc --network-alias portal-svc \
    --network-alias semantic-svc --network-alias qdrant \
    --security-opt no-new-privileges --entrypoint python "$image" /fixture.py >/dev/null
  docker cp "$calibration_dir/hosted-m13-fixture.py" "m13-$1-fixture:/fixture.py"
  docker start "m13-$1-fixture" >/dev/null
}
for arm in control treatment external; do
  fixture "$arm"
done
cat > "$scratch/allocate.py" <<'PY'
import json
import os
from pathlib import Path
from scripts.prepare_m13_work_order import materialize

allocation = {
    "schema_version": "m13-shadow-work-order/1", "purpose": "calibration",
    "scope_id": "hosted-container-fixture", "policy_version": "calibration-1",
    "baseline_revision": os.environ["BASE_REVISION"],
    "candidate_revision": os.environ["CANDIDATE_REVISION"],
    "source_cutoff": "2026-12-09T00:00:00Z", "isolation_receipt_digest": "a" * 64,
    "total_searches": 4, "total_credits": 4, "deadline_ms": 35000,
    "followup": {"search_queries": 1, "fetch_attempts": 1, "scrape_credits": 1,
                 "model_attempts": 2, "elapsed_ms": 8000},
    "cases": [{"case_id": "m13-000000000001", "question":
        "Is the synthetic Aurora library release generally available?", "repetitions": 1}],
}
materialize(json.dumps(allocation).encode(), Path("/proof/launch"))
PY
copy_proof "$scratch/allocate.py" allocate.py
docker run --rm --network none --user "$keeper" \
  -e BASE_REVISION -e CANDIDATE_REVISION --mount "$proof_mount" \
  --entrypoint python "$image" /proof/allocate.py
launch_sha="$(docker exec "$proof_keeper" sha256sum /proof/launch/launch.json | cut -d ' ' -f 1)"
docker volume create "$treatment_volume" >/dev/null
docker run -d --name "$treatment_keeper" --network none --user 0:0 \
  --mount "$treatment_mount" --entrypoint sleep "$image" infinity >/dev/null
docker cp "$proof_keeper:/proof/launch/." "$scratch/frozen-launch"
docker cp "$scratch/frozen-launch/." "$treatment_keeper:/proof/launch/"
docker exec "$treatment_keeper" chown -R "$keeper" /proof/launch
test "$(docker exec "$treatment_keeper" sha256sum /proof/launch/launch.json | cut -d ' ' -f 1)" = "$launch_sha"
for arm in control treatment; do
  docker run -d --name "m13-$arm-store" --network "m13-$arm-net" "$store_image" \
    valkey-server --save "" --appendonly no >/dev/null
  fixture_url="http://m13-$arm-fixture:8085"
  cat > "$scratch/$arm.env" <<EOF
API_KEY=synthetic-api-fixture
NO_PROXY=*
LLM_TOKEN_PARAMETER=max_tokens
LLM_MAX_TOKENS=128
AGENT_MAX_SEARCHES_PER_REQUEST=4
VALKEY_HOST=m13-$arm-store
VALKEY_PORT=6379
LLM_BASE_URL=$fixture_url/v1
LLM_MODEL=fixture-incumbent
SEARXNG_URL=$fixture_url
SCRAPER_URL=$fixture_url
GROKTOCRAWL_SHADOW_BASELINE_URL=$fixture_url/v1
GROKTOCRAWL_SHADOW_BASELINE_MODEL=fixture-incumbent
GROKTOCRAWL_SHADOW_PLANNER_URL=$fixture_url/v1
GROKTOCRAWL_SHADOW_PLANNER_MODEL=fixture-incumbent
GROKTOCRAWL_SHADOW_VERIFIER_URL=$fixture_url/v1
GROKTOCRAWL_SHADOW_VERIFIER_MODEL=fixture-verifier
GROKTOCRAWL_SHADOW_VERIFIER_ROUTE=synthetic-local
GROKTOCRAWL_SHADOW_VERIFIER_RESOLVED_MODEL=fixture-verifier
GROKTOCRAWL_SHADOW_SEARCH_URL=$fixture_url
GROKTOCRAWL_SHADOW_SCRAPER_URL=$fixture_url
EOF
done
launch_args=(--launch-dir /proof/launch --launch-sha256 "$launch_sha" --trial "$trial")
docker run -d --name m13-control --network m13-control-net --cap-drop ALL \
  --security-opt no-new-privileges --env-file "$scratch/control.env" -e "GROKTOCRAWL_REVISION=$BASE_REVISION" "$BASE_IMAGE" >/dev/null
docker run -d --name m13-treatment --network m13-treatment-net --cap-drop ALL \
  --security-opt no-new-privileges --env-file "$scratch/treatment.env" --user "$keeper" \
  --mount "$treatment_mount" "$image" \
  python -m scripts.serve_m13_candidate --image "${launch_args[@]}" --bind-host 0.0.0.0 --port 8080 >/dev/null
ip() { docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$1"; }
for arm in control treatment; do
  if [[ "$arm" = control ]]; then other=treatment; else other=control; fi
  docker inspect --format '{{json .HostConfig.PortBindings}}' "m13-$arm" | jq -e '(. // {})|length == 0' >/dev/null
  docker exec "m13-$arm" python -c '
import socket, sys, time
for port, host in [(6379, sys.argv[1]), (8085, sys.argv[2])]:
    for attempt in range(40):
        try:
            with socket.create_connection((host,port), timeout=0.5):
                break
        except OSError:
            if attempt == 39:
                raise
            time.sleep(0.25)
for port, host in [(6379, sys.argv[3]), (8085, sys.argv[4]), (8085, sys.argv[5])]:
    try:
        with socket.create_connection((host,port), timeout=0.75):
            pass
    except OSError:
        continue
    raise RuntimeError("private worker reached a network outside its allocation")
' "$(ip "m13-$arm-store")" "$(ip "m13-$arm-fixture")" "$(ip "m13-$other-store")" "$(ip "m13-$other-fixture")" "$(ip m13-external-fixture)"
done
cat > "$scratch/pair.py" <<'PY'
import hashlib
import json
import sys
import time
from pathlib import Path

import httpx

from scripts.run_m13_deep_pair import run_pair

launch = Path("/proof/launch")
digest = hashlib.sha256((launch / "launch.json").read_bytes()).hexdigest()
trial = "m13-000000000001-01"
clients = [
    httpx.Client(base_url=f"http://{address}:8080", headers={"Authorization":"Bearer synthetic-api-fixture"},
                 timeout=2, trust_env=False)
    for address in sys.argv[1:]
]
for client in clients:
    deadline = time.monotonic() + 45
    while True:
        try:
            response = client.get("/health", timeout=10)
            response.raise_for_status()
            checks = response.json()["checks"]
            for dependency in ("valkey", "searxng", "scraper"):
                assert checks[dependency]["status"] == "ok", dependency
            break
        except (httpx.HTTPError, KeyError, AssertionError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.3)
run_pair(launch, digest, trial, *clients)
receipt_root = launch / "receipts" / f"deep-{trial}"
control = json.loads((receipt_root / "control.json").read_bytes())
treatment = json.loads((receipt_root / "treatment.json").read_bytes())
assert (control["status"], treatment["status"]) == ("completed", "completed")
assert "## Claim checks" not in control["terminal_response"]["data"]["result"]
assert "**Contradicted**" in treatment["terminal_response"]["data"]["result"]
PY
copy_proof "$scratch/pair.py" pair.py
# The trusted collector joins both isolated worker networks with forwarding
# disabled. This does not depend on a host process reaching a Docker bridge.
docker run -d --name "$collector" --network m13-control-net --user "$keeper" \
  --cap-drop ALL --security-opt no-new-privileges --sysctl net.ipv4.ip_forward=0 \
  --mount "$proof_mount" --entrypoint sleep "$image" infinity >/dev/null
docker network connect m13-treatment-net "$collector"
test "$(docker exec "$collector" cat /proc/sys/net/ipv4/ip_forward)" = 0
docker exec "$collector" python /proof/pair.py "$(ip m13-control)" "$(ip m13-treatment)"
docker rm -f "$collector" >/dev/null
docker exec "$proof_keeper" test -s "/proof/launch/receipts/deep-$trial/control.json"
docker exec "$treatment_keeper" test ! -e "/proof/launch/receipts/deep-$trial/control.json"
docker exec "$treatment_keeper" test -s "/proof/launch/receipts/combined-$trial/provider-calls.json"
redaction_log="$(docker exec --user "$keeper" m13-treatment python -c '
import asyncio
from scripts.run_m13_claim_shadow import open_shadow_adapters

async def main():
    async with open_shadow_adapters() as adapters:
        result = await adapters.fetch("https://fixtures.example.com/aurora/shadow-only-error")
        assert result == {"success": False, "error": "Scraper request failed"}

asyncio.run(main())
' 2>&1)"
test "$(printf '%s\n' "$redaction_log" | grep -c 'Isolated scraper request failed')" = 1
if printf '%s\n' "$redaction_log" | grep -Fq 'shadow-only-error'; then
  echo 'isolated scraper diagnostic exposed its source locator' >&2
  exit 1
fi
for command in baseline prepare-fixed fixed-control treatment ordinary targeted; do
  flags=()
  case "$command" in
    baseline) step=1 ;;
    prepare-fixed|fixed-control) step=2; flags=("--$command") ;;
    treatment) step=2 ;;
    ordinary) step=3 ;;
    targeted) step=4 ;;
  esac
  docker exec --user "$keeper" m13-treatment python -m scripts.run_m13_claim_shadow \
    --image "${launch_args[@]}" --step "$step" "${flags[@]}" | grep -Fx 'Shadow trial recorded (complete).'
done
cat > "$scratch/compare.py" <<'PY'
import json
from pathlib import Path
from agent.research.claim_shadow_store import read_shadow_receipt

root = Path("/proof/launch")
launch = json.loads((root / "launch.json").read_bytes())
trial = launch["trials"][0]
receipts = root / "receipts"

def read(arm):
    return read_shadow_receipt(
        receipts, scope_id=launch["scope_id"], research_id=trial["research_id"], arm=arm
    ).result

fixed = read("fixed_packet")
control = json.loads((receipts / "fixed-control-m13-000000000001-01/control.json").read_bytes())
assert control["packet_digests"] == [item.packet.input_digest() for item in fixed.assessments]
ordinary, targeted = read("ordinary_followup"), read("targeted_followup")
assert ordinary.used_shared_plan and targeted.used_shared_plan
assert ordinary.plan == targeted.plan
assert ordinary.assessments[0].finding.disposition == "unresolved"
assert targeted.assessments[0].finding.disposition == "contradicted"
PY
docker cp "$scratch/compare.py" "$treatment_keeper:/proof/launch/compare.py"
docker run --rm --network none --user "$keeper" --mount "$treatment_mount,readonly" \
  --entrypoint python "$image" /proof/launch/compare.py
jq -n --arg revision "$CANDIDATE_REVISION" --arg baseline "$BASE_REVISION" --arg store "$store_image" \
  '{schema_version:"m13-hosted-container-isolation/1",candidate_revision:$revision,baseline_revision:$baseline,
    valkey_image:$store,private_arm_routes:true,cross_arm_store_and_provider_denied:true,
    direct_fixture_network_denied:true,worker_published_ports:0,combined_pair_completed:true,
    identical_component_packets:true,shared_discovery_plan:true,redacted_scrape_failure:true,targeted_query_cue_required:true,
    treatment_cannot_read_control_receipt:true,held_out_cases:0,paid_calls:0}' \
  > m13-container-isolation-calibration.json

# Rehearse the agent image switch on the disposable control store. Keep the
# rest of the fixture topology intact and use only its ordinary research path.
rollback_revision=729d34d360d819b29a633389e0067e34b2dfe7ce
rollback_image=ghcr.io/groktopus/groktocrawl-agent@sha256:b11582dddd588ad0428ce340dacb146640ddf020ba4b0648f9c72ecb31968c25
docker pull "$rollback_image"
test "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$rollback_image")" = "$rollback_revision"

cat > "$scratch/rollback.py" <<'PYCODE'
import hashlib
import json
import sys
import time
from pathlib import Path

import httpx

from scripts.run_m13_deep_pair import deep_request

address, revision, phase = sys.argv[1:]
proof = Path("/proof")
previous = json.loads((proof / "launch/receipts/deep-m13-000000000001-01/control.json").read_bytes())
expected = previous["terminal_response"]["data"]["result"]
assert isinstance(expected, str) and expected.strip()

with httpx.Client(
    base_url=f"http://{address}:8080",
    headers={"Authorization": "Bearer synthetic-api-fixture"},
    timeout=2.0,
    trust_env=False,
) as api:
    for attempt in range(100):
        try:
            response = api.get("/health").raise_for_status().json()
            if response["runtime"]["revision"] == revision:
                break
        except (httpx.HTTPError, KeyError):
            pass
        if attempt == 99:
            raise RuntimeError("ordinary app did not reach the pinned revision")
        time.sleep(0.2)

    def terminal(job_id):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            job = api.get(f"/v2/agent/{job_id}").raise_for_status().json()
            if job["status"] == "completed":
                return job["data"]["result"]
            if job["status"] != "processing":
                raise RuntimeError(f"ordinary fixture reached {job['status']}")
            time.sleep(0.15)
        raise TimeoutError("ordinary fixture did not complete")

    assert terminal(previous["job_id"]) == expected
    new_receipt = proof / "ordinary-upgrade.json"
    if phase == "rollback":
        upgraded = json.loads(new_receipt.read_bytes())
        assert upgraded["result_sha256"] == hashlib.sha256(expected.encode()).hexdigest()
        assert terminal(upgraded["job_id"]) == expected
    fresh = api.post(
        "/v2/agent",
        json=deep_request("Is the synthetic Aurora library release generally available?", 4),
    ).raise_for_status().json()
    assert fresh["success"] is True
    result = terminal(fresh["id"])
    assert result == expected and "## Claim checks" not in result
    if phase == "upgrade":
        new_receipt.write_text(json.dumps({
            "job_id": fresh["id"], "result_sha256": hashlib.sha256(result.encode()).hexdigest(),
        }))
PYCODE
copy_proof "$scratch/rollback.py" rollback.py

docker rm -f m13-control >/dev/null
docker run -d --name m13-control --network m13-control-net --cap-drop ALL \
  --security-opt no-new-privileges --env-file "$scratch/control.env" "$image" \
  python -m uvicorn agent.app:app --host 0.0.0.0 --port 8080 >/dev/null
docker run --rm --network m13-control-net --user "$keeper" --cap-drop ALL \
  --mount "$proof_mount" --entrypoint python "$image" \
  /proof/rollback.py "$(ip m13-control)" "$CANDIDATE_REVISION" upgrade

rollback_start="$(date +%s)"
docker rm -f m13-control >/dev/null
docker run -d --name m13-control --network m13-control-net --cap-drop ALL \
  --security-opt no-new-privileges --env-file "$scratch/control.env" "$rollback_image" >/dev/null
docker run --rm --network m13-control-net --user "$keeper" --cap-drop ALL \
  --mount "$proof_mount,readonly" --entrypoint python "$image" \
  /proof/rollback.py "$(ip m13-control)" "$rollback_revision" rollback
elapsed_seconds=$(($(date +%s) - rollback_start))
jq -n --arg candidate "$CANDIDATE_REVISION" --arg rollback "$rollback_revision" \
  --arg image "$rollback_image" --argjson elapsed "$elapsed_seconds" '
  {schema_version:"m13-synthetic-agent-rollback/1", candidate_revision:$candidate,
   rollback_revision:$rollback, rollback_image:$image, elapsed_seconds:$elapsed,
   same_disposable_valkey:true, old_and_new_reports_read_after_rollback:true,
   new_standard_job_matches_baseline:true, paid_calls:0, held_out_cases:0}' \
  > m13-synthetic-agent-rollback.json

# Exercise the ordinary HTTP and output code with a private shadow observer.
# The fixture process owns the HTTP receivers and emits only aggregate results.
docker run -d --name m13-output-store --network m13-output-net "$store_image" \
  valkey-server --save "" --appendonly no >/dev/null
vector_tag=$(awk '/image: qdrant\/qdrant:/ {print $2; exit}' docker-compose.yml)
test -n "$vector_tag"
docker pull "$vector_tag"
vector_image=$(docker image inspect "$vector_tag" --format '{{index .RepoDigests 0}}')
docker run -d --name m13-output-vector --network m13-output-net "$vector_image" >/dev/null
mkdir "$scratch/output"
cp "$calibration_dir/hosted-m13-fixture.py" "$scratch/output/hosted_m13_fixture.py"
cp "$calibration_dir/hosted-m13-output-boundary.py" "$scratch/output/qualify.py"
copy_proof "$scratch/output" output
sed -E 's@http://m13-treatment-fixture:8085@http://127.0.0.1:8085@g; s@VALKEY_HOST=m13-treatment-store@VALKEY_HOST=m13-output-store@' \
  "$scratch/treatment.env" > "$scratch/output.env"
cat >> "$scratch/output.env" <<'ENV'
SEMANTIC_URL=http://127.0.0.1:8085
QDRANT_URL=http://m13-output-vector:6333
OUTPUT_TEST_KEY=synthetic-output
GROKTOCRAWL_OUTPUT_OPERATOR_KEY=synthetic-operator
GROKTOCRAWL_OUTPUTS_JSON={"default_destinations":["control"],"destinations":[{"name":"control","type":"lightrag","url":"http://127.0.0.1:8085/control","api_key_env":"OUTPUT_TEST_KEY","content":{"synthesis":true,"sources":true}},{"name":"shadow","type":"lightrag","url":"http://127.0.0.1:8085/shadow","api_key_env":"OUTPUT_TEST_KEY","content":{"synthesis":true,"sources":true}}]}
ENV
docker run --rm --network m13-output-net --user "$keeper" --cap-drop ALL \
  --security-opt no-new-privileges --env-file "$scratch/output.env" \
  -e CANDIDATE_REVISION --mount "$proof_mount" \
  --entrypoint sh "$image" -ec '
    python -c "import socket,time
for host, port in [(\"m13-output-store\", 6379), (\"m13-output-vector\", 6333)]:
    for attempt in range(40):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                break
        except OSError:
            if attempt == 39:
                raise
            time.sleep(0.25)
"
    python /proof/output/qualify.py
  '
docker cp "$proof_keeper:/proof/m13-shadow-output-calibration.json" "$scratch/m13-shadow-output-calibration.json"
jq --arg valkey "$store_image" --arg qdrant "$vector_image" \
  '. + {valkey_image:$valkey,qdrant_image:$qdrant}' \
  "$scratch/m13-shadow-output-calibration.json" > m13-shadow-output-calibration.json
