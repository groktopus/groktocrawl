#!/usr/bin/env bash
set -euo pipefail

# Reuse the running production image with a job-owned tag. The fixture runs
# in a separate container on isolated networks.
gateway_container=$(docker compose ps --status running -q capture-egress-svc)
gateway_image=$(docker inspect --format '{{.Image}}' "$gateway_container")
renderer_container=$(docker compose ps --status running -q browser-renderer-svc)
renderer_image=$(docker inspect --format '{{.Image}}' "$renderer_container")
export CAPTURE_FIXTURE_GATEWAY_IMAGE="groktocrawl-ci/capture-fixture-gateway:${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
docker image tag "$gateway_image" "$CAPTURE_FIXTURE_GATEWAY_IMAGE"
export COMPOSE_FILE="${COMPOSE_FILE}:${GITHUB_WORKSPACE}/compose.ci-browser-fixture.yml"
if [[ "${CI_EXPLICIT_COMPOSE_IPAM:-}" == 1 ]]; then
  overlay="${RUNNER_TEMP}/${COMPOSE_PROJECT_NAME}-fixture-ipam.json"
  python3 scripts/allocate-ci-network-subnets.py "$overlay" --network ci_browser_fixture
  export COMPOSE_FILE="${COMPOSE_FILE}:${overlay}"
fi
{
  printf 'COMPOSE_FILE=%s\n' "$COMPOSE_FILE"
  printf 'CAPTURE_FIXTURE_GATEWAY_IMAGE=%s\n' "$CAPTURE_FIXTURE_GATEWAY_IMAGE"
} >> "$GITHUB_ENV"

# Hosted runners use Docker's default pool. Shared runners allocate the fixture
# subnet from a fresh inventory after the base stack's networks exist.
docker compose --profile fixture up -d --wait --no-build --pull never test-site tier3-fixture
fixture_ip() {
  local service="$1" container
  container=$(docker compose --profile fixture ps -q "$service")
  docker inspect --format '{{json .NetworkSettings.Networks}}' "$container" |
    python3 -c 'import json, os, sys; from ipaddress import IPv4Address; address = json.load(sys.stdin)[os.environ["COMPOSE_PROJECT_NAME"] + "_ci_browser_fixture"]["IPAddress"]; print(IPv4Address(address))'
}
CAPTURE_FIXTURE_TEST_SITE_IP=$(fixture_ip test-site)
CAPTURE_FIXTURE_TIER3_SITE_IP=$(fixture_ip tier3-fixture)
export CAPTURE_FIXTURE_TEST_SITE_IP CAPTURE_FIXTURE_TIER3_SITE_IP

# Make teardown aware of the extra service even if it fails to start.
{
  printf 'CAPTURE_FIXTURE_TEST_SITE_IP=%s\n' "$CAPTURE_FIXTURE_TEST_SITE_IP"
  printf 'CAPTURE_FIXTURE_TIER3_SITE_IP=%s\n' "$CAPTURE_FIXTURE_TIER3_SITE_IP"
} >> "$GITHUB_ENV"

docker compose --profile fixture create --no-build --pull never capture-fixture-gateway
fixture_gateway=$(docker compose --profile fixture ps -a -q capture-fixture-gateway)
test -n "$fixture_gateway"
# Self-hosted runners can use an external daemon that cannot see the checkout.
# Copy the fixture to the stopped container, then start that same container.
docker cp tests/fixtures/browser_capture_gateway.py "$fixture_gateway:/app/fixture_capture_gateway.py"
if ! docker compose --profile fixture start --wait capture-fixture-gateway; then
  docker compose --profile fixture logs --no-color --tail 60 capture-fixture-gateway || true
  exit 1
fi
docker compose --profile fixture up -d --wait --no-build --pull never browser-svc
test "$(docker compose --profile fixture ps -q capture-fixture-gateway)" = "$fixture_gateway"
fixture_renderer=$(docker compose ps -q browser-renderer-svc)
test "$(docker inspect --format '{{.Image}}' "$fixture_gateway")" = "$gateway_image"
test "$(docker inspect --format '{{.Image}}' "$fixture_renderer")" = "$renderer_image"
test "$(docker compose ps -q capture-egress-svc)" = "$gateway_container"
