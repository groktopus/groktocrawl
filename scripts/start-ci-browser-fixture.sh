#!/usr/bin/env bash
set -euo pipefail

# Reuse the running production image with a job-owned tag. The fixture's
# entrypoint, mounts and private networks never modify the production service.
gateway_container=$(docker compose ps --status running -q capture-egress-svc)
gateway_image=$(docker inspect --format '{{.Image}}' "$gateway_container")
renderer_container=$(docker compose ps --status running -q browser-renderer-svc)
renderer_image=$(docker inspect --format '{{.Image}}' "$renderer_container")
export CAPTURE_FIXTURE_GATEWAY_IMAGE="groktocrawl-ci/capture-fixture-gateway:${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
docker image tag "$gateway_image" "$CAPTURE_FIXTURE_GATEWAY_IMAGE"
export COMPOSE_FILE="${COMPOSE_FILE}:${GITHUB_WORKSPACE}/compose.ci-browser-fixture.yml"
{
  printf 'COMPOSE_FILE=%s\n' "$COMPOSE_FILE"
  printf 'CAPTURE_FIXTURE_GATEWAY_IMAGE=%s\n' "$CAPTURE_FIXTURE_GATEWAY_IMAGE"
} >> "$GITHUB_ENV"

# Let Docker allocate the fixture subnet. Fixed IPAM pools collide on a shared
# runner when another stack uses the same fixture at the same time.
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

docker compose --profile fixture up -d --wait --no-build --pull never browser-svc
fixture_gateway=$(docker compose --profile fixture ps -q capture-fixture-gateway)
fixture_renderer=$(docker compose ps -q browser-renderer-svc)
test "$(docker inspect --format '{{.Image}}' "$fixture_gateway")" = "$gateway_image"
test "$(docker inspect --format '{{.Image}}' "$fixture_renderer")" = "$renderer_image"
test "$(docker compose ps -q capture-egress-svc)" = "$gateway_container"
