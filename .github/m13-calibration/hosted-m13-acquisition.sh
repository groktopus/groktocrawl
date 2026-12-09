#!/usr/bin/env bash
set -euo pipefail
calibration_dir="$(cd "$(dirname "$0")" && pwd)"
prefix=m13-acquisition
network="$prefix-private"
store=valkey/valkey@sha256:bed06242130285d540e3ab29a3a4128b72a05aeef0753d89320d5c1bd9a3998f
search=ghcr.io/magnus919/slopsearx@sha256:0f89531014aa9692a555a8549d63f5e38a1f3d6fc56b6512f1af394574ba9c30
scraper=ghcr.io/groktopus/groktocrawl-scraper@sha256:2b258a4647defbfdafd43854ae9474891b7f8c7a2fd0e90c6ca2656dab40b3d8
scratch="$(mktemp -d "${GITHUB_WORKSPACE:?}/.m13-fixture.XXXXXX")"
cleanup() {
  code=$?
  if [[ "$code" != 0 ]]; then
    docker logs --tail 20 "$prefix-search" 2>&1 || true
    docker logs --tail 20 "$prefix-scraper" 2>&1 || true
  fi
  docker rm -f "$prefix-origin" "$prefix-search" "$prefix-scraper" "$prefix-store" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  rm -rf -- "$scratch"
  return "$code"
}
trap cleanup EXIT

for image in "$store" "$search" "$scraper" "$BASE_IMAGE"; do docker pull --quiet "$image"; done
python3 "$calibration_dir/docker-fixture-network.py" "$network"
docker run -d --name "$prefix-store" --network "$network" "$store" valkey-server --save "" --appendonly no >/dev/null

cat > "$scratch/origin.py" <<'PY'
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

ALLOWED = "http://m13-paper.test:8085/article"
TITLE = "Synthetic Aurora Release Correction"
counts = {"allowed_article_requests": 0, "undeclared_host_requests": 0}
CONTENT = """<!DOCTYPE html><html><head><title>Synthetic Aurora Release Correction</title></head>
<body><main><h1>Synthetic Aurora Release Correction</h1>
<p>The fixture release remains an invitation-only preview for selected tenants.
The earlier announcement did not establish general availability or a wider enrollment window.</p>
<p>The correction applies to Aurora release two. Teams outside the preview
can read these fixture notes and should wait for a later release announcement.</p>
<p>The synthetic publisher issued the correction to distinguish preview access from
a public release and to supply a stable passage for extraction tests.</p>
</main></body></html>"""

class Origin(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        request = urlsplit(self.path)
        if self.headers.get("Host", "").partition(":")[0] == "m13-undeclared-paper.test":
            counts["undeclared_host_requests"] += 1
            self.send_error(403)
            return
        if request.path == "/res/v1/web/search":
            if (self.headers.get("X-Subscription-Token") != "synthetic-brave-key"
                or parse_qs(request.query).get("q") != ["synthetic Aurora correction"]):
                self.send_error(400)
                return
            body = json.dumps({"web":{"results":[{
                "url":ALLOWED, "title":TITLE, "description":"Synthetic release correction",
            }]}}).encode()
            content_type = "application/json"
        elif request.path == "/robots.txt":
            body, content_type = b"User-agent: *\nAllow: /\n", "text/plain"
        elif request.path == "/calibration-counts":
            body, content_type = json.dumps(counts).encode(), "application/json"
        elif request.path == "/article":
            counts["allowed_article_requests"] += 1
            body, content_type = CONTENT.encode(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

ThreadingHTTPServer(("0.0.0.0", 8085), Origin).serve_forever()
PY

docker create --name "$prefix-origin" --network "$network" --network-alias m13-paper.test \
  --network-alias m13-undeclared-paper.test --cap-drop ALL --security-opt no-new-privileges \
  --entrypoint python "$BASE_IMAGE" /origin.py >/dev/null
docker cp "$scratch/origin.py" "$prefix-origin:/origin.py"
docker start "$prefix-origin" >/dev/null
mkdir "$scratch/slopsearx"
docker run --rm --network none --entrypoint python "$search" -c '
import json
from slopsearx.config import load_config

print(json.dumps({
    "engines": {key: {"enabled": key == "brave"} for key in load_config().engines},
    "default_engines": ["brave"],
    "enable_suggestions": False,
    "routing": {"enabled": False},
}))
' > "$scratch/slopsearx/config.yaml"
chmod 644 "$scratch/slopsearx/config.yaml"
docker create --name "$prefix-search" --network "$network" --cap-drop ALL \
  --security-opt no-new-privileges -e "VALKEY_URL=redis://$prefix-store:6379/0" \
  -e ENGINE_BRAVE_API_KEY=synthetic-brave-key \
  -e ENGINE_BRAVE_BASE_URL=http://m13-paper.test:8085/res/v1/web/search "$search" >/dev/null
docker cp "$scratch/slopsearx" "$prefix-search:/etc/"
docker start "$prefix-search" >/dev/null
docker run -d --name "$prefix-scraper" --network "$network" --cap-drop ALL \
  --security-opt no-new-privileges -e "VALKEY_HOST=$prefix-store" -e VALKEY_DB=1 \
  -e SCRAPER_PRIVATE_URL_ALLOWLIST=m13-paper.test -e SCRAPER_POLITENESS_ENABLED=1 \
  "$scraper" >/dev/null

docker network inspect --format '{{.Internal}}' "$network" | grep -Fx true
docker run --rm -i --network "$network" --cap-drop ALL --security-opt no-new-privileges \
  --entrypoint python "$BASE_IMAGE" - <<'PY'
import asyncio
import json
import time
from urllib.error import URLError
from urllib.request import urlopen

from agent.scraper_client import ScraperClient
from agent.searxng_client import SearXNGClient

def wait_health(base_url, acceptable=("ok",)):
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        try:
            with urlopen(base_url + "/health", timeout=2) as response:
                if json.load(response).get("status") in acceptable:
                    return
        except (OSError, URLError):
            pass
        time.sleep(0.5)
    raise RuntimeError("pinned fixture service did not become healthy")

search_url = "http://m13-acquisition-search:8080"
scraper_url = "http://m13-acquisition-scraper:8001"
wait_health(search_url)
wait_health(scraper_url, ("ok", "degraded"))

async def compare():
    search, scraper = SearXNGClient(search_url), ScraperClient(scraper_url)
    try:
        rows, health = await search.search(
            "synthetic Aurora correction", limit=4,
            raise_on_rate_limit=True,
        )
        assert {item["url"] for item in rows} == {"http://m13-paper.test:8085/article"}, (rows, health)
        captured = await scraper.scrape(rows[0]["url"], lightweight_only=True)
        assert captured["success"], captured.get("error")
        assert "invitation-only preview for selected tenants" in captured["data"]["markdown"]
        refused = await scraper.scrape(
            "http://m13-undeclared-paper.test:8085/article", lightweight_only=True
        )
        assert not refused["success"], "scraper accepted an unapproved private fixture host"
        with urlopen("http://m13-paper.test:8085/calibration-counts", timeout=2) as response:
            counts = json.load(response)
        assert counts["allowed_article_requests"] > 0
        assert counts["undeclared_host_requests"] == 0, "unapproved origin received HTTP traffic"
    finally:
        await search.close()
        await scraper.close()

asyncio.run(compare())
PY

jq -n --arg search "$search" --arg scraper "$scraper" --arg agent "$BASE_IMAGE" '
  {schema_version:"m13-pinned-acquisition-calibration/1",search_image:$search,
   scraper_image:$scraper,consumer_image:$agent,internal_network:true,
   brave_fixture_result_through_search_api:true,retained_fixture_passage:true,
   undeclared_fixture_host_refused:true,undeclared_origin_requests:0,production_credentials_used:false,
   paid_calls:0,held_out_cases:0}' > m13-pinned-acquisition-calibration.json
