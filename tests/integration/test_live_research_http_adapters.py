"""HTTP acceptance tests for durable objective-driven research.

The search, capture, and OpenAI-compatible model endpoints here are local digital
twins. Valkey and PostgreSQL must be the isolated acceptance services configured
by the caller; no paid or public provider is contacted.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import os
import re
import socket
import sys
import threading
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from time import perf_counter
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest
import pytest_asyncio
import uvicorn
from agent.experimental.artifact_authority import ArtifactAuthority
from agent.experimental.durable_research import DurableResearchLedger
from agent.portal_owner import retained_owner_middleware
from agent.routes import experimental_research as experimental
from agent.scraper_client import ScraperClient
from agent.searxng_client import SearXNGClient
from fastapi import FastAPI
from redis import Redis

OBJECTIVES = {
    "What does the Aurora battery pilot report?": (
        "https://research.test/aurora",
        "AURORA DIGITAL TWIN: The pilot measured 18 percent lower charging loss.",
    ),
    "What does the Birch heat-pump trial report?": (
        "https://research.test/birch",
        "BIRCH DIGITAL TWIN: The trial measured 11 percent lower winter electricity use.",
    ),
}

CAPTURE_INCIDENT_QUERY = "What did the Alder greenhouse measurements show?"
CAPTURE_INCIDENT_SOURCES = tuple(
    (
        f"https://research.test/alder/observation-{index}",
        f"Alder greenhouse observation {index} measured an interior temperature of {17 + index} degrees Celsius.",
    )
    for index in range(1, 6)
)


class LocalProviderTwin:
    """Three local HTTP endpoints with request logs and deterministic responses."""

    def __init__(self) -> None:
        self.current_claim = False
        self.portal_ask = False
        self.incomplete_ask = False
        self.capture_incident: str | None = None
        self.browser_started = threading.Event()
        self.capture_release = threading.Event()
        self.capture_finished = threading.Event()
        self.limit_on_model_call: int | None = None
        self.search_requests: list[dict] = []
        self.capture_requests: list[dict] = []
        self.model_requests: list[dict] = []
        self.callback_requests: list[tuple[bytes, dict]] = []
        self.session_contexts: list[str] = []
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return

            def _reply(self, status: int, value: dict) -> None:
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_portal_answer(self, answer: str, stream: bool) -> None:
                if not stream:
                    self._reply(
                        200,
                        {
                            "choices": [
                                {
                                    "finish_reason": "stop",
                                    "message": {"content": answer},
                                }
                            ]
                        },
                    )
                    return
                events = (
                    {
                        "choices": [
                            {"delta": {"content": answer}, "finish_reason": None}
                        ]
                    },
                    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                )
                if owner.incomplete_ask:
                    events = events[:1]
                frames = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
                body = (
                    frames + ("" if owner.incomplete_ask else "data: [DONE]\n\n")
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path.split("?", 1)[0] != "/search":
                    self._reply(404, {"error": "unknown path"})
                    return
                from urllib.parse import parse_qs, urlparse

                query = parse_qs(urlparse(self.path).query).get("q", [""])[0]
                with owner._lock:
                    owner.search_requests.append({"query": query, "path": self.path})
                if query == CAPTURE_INCIDENT_QUERY and owner.capture_incident:
                    if owner.capture_incident == "search_lost":
                        self.close_connection = True
                        return
                    rows = [
                        {"url": url, "title": f"Alder observation {i}", "content": ""}
                        for i, (url, _) in enumerate(CAPTURE_INCIDENT_SOURCES, 1)
                    ]
                    self._reply(
                        200,
                        {
                            "query": query,
                            "number_of_results": len(rows),
                            "results": rows,
                        },
                    )
                    return
                selected = next(
                    (
                        item
                        for objective, item in OBJECTIVES.items()
                        if query
                        in (
                            objective,
                            objective + " independent replication",
                            objective + " limitations",
                        )
                    ),
                    None,
                )
                rows = (
                    [
                        {
                            "url": selected[0]
                            + (
                                "/replication"
                                if query.endswith(" independent replication")
                                else "/limits"
                                if query.endswith(" limitations")
                                else ""
                            ),
                            "title": "Local source",
                            "content": "",
                        }
                    ]
                    if selected
                    else []
                )
                self._reply(
                    200,
                    {
                        "query": query,
                        "number_of_results": len(rows),
                        "results": rows,
                        "engines": [{"name": "local-twin", "results": len(rows)}],
                    },
                )

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                if self.path == "/callback":
                    with owner._lock:
                        owner.callback_requests.append((raw, dict(self.headers)))
                    self._reply(200, {"received": True})
                    return
                try:
                    payload = json.loads(raw)
                except Exception:
                    self._reply(400, {"error": "invalid JSON"})
                    return
                if self.path == "/scrape":
                    url = payload.get("url", "")
                    with owner._lock:
                        owner.capture_requests.append(payload)
                    if owner.capture_incident and any(
                        url == source for source, _ in CAPTURE_INCIDENT_SOURCES
                    ):
                        self._scrape_capture_incident(
                            url, payload.get("force_browser", False)
                        )
                        return
                    body = next(
                        (
                            text
                            for source_url, text in OBJECTIVES.values()
                            if url == source_url
                            or url
                            in (source_url + "/replication", source_url + "/limits")
                        ),
                        None,
                    )
                    if body is None:
                        self._reply(404, {"success": False, "error": "unknown source"})
                        return
                    self._reply(
                        200,
                        {
                            "success": True,
                            "data": {
                                "url": url,
                                "markdown": body,
                                "source": "local-digital-twin",
                                "metadata": {"title": "Original captured title"},
                                **(
                                    {
                                        "preserved_html": "<h2>Original capture</h2><script>evil()</script>",
                                        "preserved_url": url,
                                    }
                                    if payload.get("preserve_html")
                                    else {}
                                ),
                            },
                        },
                    )
                    return
                if self.path == "/chat/completions":
                    with owner._lock:
                        owner.model_requests.append(payload)
                        limited = len(owner.model_requests) == owner.limit_on_model_call
                    if limited:
                        self._reply(
                            200,
                            {
                                "choices": [
                                    {
                                        "finish_reason": "length",
                                        "message": {"content": "PRIVATE RESPONSE"},
                                    }
                                ],
                                "usage": {
                                    "prompt_tokens": 123,
                                    "completion_tokens": 8192,
                                },
                            },
                        )
                        return
                    user = payload["messages"][1]["content"]
                    ask = payload["messages"][0]["content"].startswith(
                        "You are GroktoCrawl, a helpful Q&A agent."
                    )
                    if payload.get("stream") or (owner.portal_ask and ask):
                        if owner.capture_incident and CAPTURE_INCIDENT_QUERY in user:
                            index = 5 if owner.capture_incident == "all_good" else 1
                            evidence = CAPTURE_INCIDENT_SOURCES[index - 1][1]
                            self._send_portal_answer(
                                f"{evidence} [{index}]", payload.get("stream") is True
                            )
                            return
                        evidence = next(
                            text
                            for _url, text in OBJECTIVES.values()
                            if any(
                                text in message["content"]
                                for message in payload["messages"]
                            )
                        )
                        self._send_portal_answer(
                            evidence + " [1]", payload.get("stream") is True
                        )
                        return
                    session_query = user.startswith(
                        "Here is the information I gathered:"
                    )
                    request = {} if session_query else json.loads(user)
                    if session_query:
                        with owner._lock:
                            owner.session_contexts.append(user)
                        reference = re.search(r"research_[0-9a-f]{24}", user)
                        assert reference is not None
                        text = next(
                            text for _url, text in OBJECTIVES.values() if text in user
                        )
                        answer = text + " [" + reference.group() + "]"
                    elif request.get("planning"):
                        objective = request["objective"]
                        answer = {
                            "reasoning": "Controlled multiquery acceptance plan",
                            "research_strategy": "deep",
                            "focused_queries": [
                                objective,
                                objective + " independent replication",
                                objective + " limitations",
                            ],
                        }
                    elif "sources" in request and "objective" in request:
                        source = request["sources"][0]
                        line = source["lines"][0]["text"].rstrip("\n")
                        answer = {
                            "schema_version": "research-construction/4",
                            "evidence": [
                                {"source_index": 1, "start_line": 1, "end_line": 1}
                            ],
                            "claims": [
                                {
                                    "text": f"The captured source reports: {line}",
                                    "qualifiers": [
                                        "One source captured by the local acceptance twin"
                                    ],
                                    "temporal_scope": "current"
                                    if owner.current_claim
                                    and request.get("answer_basis")
                                    != "captured_sources"
                                    else "historical",
                                    "supported_by": [1],
                                    "contradicted_by": [],
                                }
                            ],
                            "answer_claim_index": 1,
                            "answer_status": "answered",
                            "conflicts": [],
                        }
                    elif "checks" in request:
                        answer = {
                            "schema_version": "model-review-batch/1",
                            "decisions": [
                                {
                                    "check_index": item["check_index"],
                                    "outcome": "indeterminate"
                                    if owner.current_claim
                                    and item["check_type"] == "freshness"
                                    else "supported"
                                    if item["check_type"] == "assessment"
                                    else "pass",
                                    "reason": "Local deterministic acceptance response; not an independent quality judgment.",
                                }
                                for item in request["checks"]
                            ],
                        }
                    else:
                        assessment = request.get("check_type") == "assessment"
                        answer = {
                            "schema_version": "model-review-decision/1",
                            "input_digest": request["input_digest"],
                            "outcome": "supported" if assessment else "pass",
                            "reason": "Local deterministic acceptance response; not an independent quality judgment.",
                        }
                    self._reply(
                        200,
                        {
                            "model": "acceptance-local-model",
                            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                            "choices": [
                                {
                                    "finish_reason": "stop",
                                    "message": {
                                        "content": answer
                                        if isinstance(answer, str)
                                        else json.dumps(answer)
                                    },
                                }
                            ],
                        },
                    )
                    return
                self._reply(404, {"error": "unknown path"})

            def _scrape_capture_incident(self, url: str, browser: bool) -> None:
                mode = owner.capture_incident
                rank = next(
                    i
                    for i, (source, _) in enumerate(CAPTURE_INCIDENT_SOURCES, 1)
                    if source == url
                )
                if mode == "all_blocked":
                    self._reply(
                        503, {"success": False, "error_code": "BARRIER_DETECTED"}
                    )
                    return
                if mode in {"slow", "transport", "model_lost"}:
                    if rank == 5 and not browser:
                        self._reply(
                            502, {"success": False, "error_code": "UPSTREAM_ERROR"}
                        )
                        return
                    if rank == 5:
                        owner.browser_started.set()
                        if mode != "slow":
                            self.close_connection = True
                            return
                        # Keep the prospective success behind a test-owned barrier.
                        owner.capture_release.wait(8)
                    else:
                        # Ensure the browser was already dispatched by the time four
                        # usable lightweight responses become available.
                        owner.browser_started.wait(6)
                if mode == "timeout" and rank == 5:
                    owner.capture_release.wait(8)
                try:
                    self._reply(
                        200,
                        {
                            "success": True,
                            "data": {
                                "url": url,
                                "markdown": CAPTURE_INCIDENT_SOURCES[rank - 1][1],
                                "source": "local-digital-twin",
                                "metadata": {"title": f"Alder observation {rank}"},
                            },
                        },
                    )
                except (BrokenPipeError, ConnectionResetError):
                    # The harness can deliberately settle the local request
                    # before this synthetic upstream sends its late reply.
                    if rank != 5 or mode not in {"slow", "timeout"}:
                        raise
                finally:
                    if rank == 5:
                        owner.capture_finished.set()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.capture_release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class LocalAdmission:
    """Keep the test focused on the configured HTTP capture adapter."""

    @staticmethod
    def weight_for(_resource_class: str) -> int:
        return 1

    @staticmethod
    async def acquire(_resource_class: str, *, weight: int) -> None:
        assert weight == 1

    @staticmethod
    def release(_resource_class: str, *, weight: int) -> None:
        assert weight == 1


@pytest.fixture
def provider_twin():
    twin = LocalProviderTwin()
    try:
        yield twin
    finally:
        twin.close()


@pytest_asyncio.fixture
async def durable_apps(
    monkeypatch: pytest.MonkeyPatch, provider_twin: LocalProviderTwin
):
    redis_url = os.environ.get("DURABLE_RESEARCH_REDIS_URL") or os.environ.get(
        "VALKEY_URL"
    )
    postgres_dsn = os.environ.get("DURABLE_RESEARCH_POSTGRES_DSN")
    if not redis_url or not postgres_dsn:
        pytest.fail(
            "acceptance requires isolated DURABLE_RESEARCH_REDIS_URL/VALKEY_URL and DURABLE_RESEARCH_POSTGRES_DSN"
        )
    from urllib.parse import urlsplit

    from agent.settings import load_settings

    address = urlsplit(redis_url)
    monkeypatch.setenv("VALKEY_HOST", address.hostname)
    monkeypatch.setenv("VALKEY_PORT", str(address.port or 6379))
    monkeypatch.setenv("VALKEY_DB", address.path.strip("/") or "0")
    load_settings.cache_clear()

    for flag in (
        "EXPERIMENTAL_RESEARCH",
        "EXPERIMENTAL_RESEARCH_RUNS",
        "EXPERIMENTAL_RESEARCH_DURABLE",
        "EXPERIMENTAL_RESEARCH_POSTGRES_ARTIFACTS",
    ):
        monkeypatch.setenv(f"FEATURE_{flag}", "true")
    monkeypatch.setenv("FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS", "false")

    fixture_namespace = f"groktocrawl:test:live-http:{uuid4()}"
    redis = Redis.from_url(redis_url, decode_responses=True)
    original_factory = experimental.DurableResearchLedger
    created_ledgers: list[DurableResearchLedger] = []

    def namespaced_ledger(
        url: str, *, namespace: str | None = None
    ) -> DurableResearchLedger:
        isolated = f"{fixture_namespace}:portal" if namespace else fixture_namespace
        ledger = original_factory(url, namespace=isolated)
        created_ledgers.append(ledger)
        return ledger

    monkeypatch.setattr(experimental, "DurableResearchLedger", namespaced_ledger)
    for cache in (
        experimental._RUNS,
        experimental._IDEMPOTENCY,
        experimental._DURABLE_LEDGERS,
        experimental._ARTIFACT_AUTHORITIES,
    ):
        cache.clear()

    def make_app() -> FastAPI:
        app = FastAPI()
        app.middleware("http")(retained_owner_middleware)
        app.state.valkey_url = redis_url
        app.state.searxng_url = provider_twin.base_url
        app.state.scraper_url = provider_twin.base_url
        app.state.research_postgres_dsn = postgres_dsn
        app.state.searxng_client = SearXNGClient(provider_twin.base_url, max_searches=5)
        app.state.scraper_client = ScraperClient(
            provider_twin.base_url, admission=LocalAdmission()
        )
        app.state.llm_base_url = provider_twin.base_url
        app.state.llm_api_key = "local-acceptance-only"
        app.state.llm_model = "acceptance-local-model"
        app.include_router(experimental.router)
        from agent.routes.followup import router as followup_router
        from agent.routes.session import router as session_router

        app.include_router(followup_router)
        app.include_router(session_router)
        return app

    apps = [make_app()]
    cleanup_research_ids: list[str] = []
    cleanup_clients = []
    try:
        yield (
            apps,
            fixture_namespace,
            redis,
            created_ledgers,
            make_app,
            cleanup_research_ids,
            cleanup_clients,
        )
    finally:
        if cleanup_research_ids and apps:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=apps[-1]),
                base_url="http://acceptance",
                headers={"Authorization": "Bearer live-http-acceptance-owner"},
            ) as cleanup_client:
                for research_id in cleanup_research_ids:
                    await cleanup_client.delete(
                        f"/experimental/research/v1/research/{research_id}"
                    )
        for app in apps:
            for name in ("searxng_client", "scraper_client"):
                client = getattr(app.state, name, None)
                if client is not None:
                    await client.close()
        for client in cleanup_clients:
            await client.close()
        for ledger in created_ledgers:
            ledger.redis.close()
        for cache in (
            experimental._RUNS,
            experimental._IDEMPOTENCY,
            experimental._DURABLE_LEDGERS,
            experimental._ARTIFACT_AUTHORITIES,
        ):
            cache.clear()
        prefix = f"{fixture_namespace}:"
        for key in redis.scan_iter(match=f"{prefix}*"):
            redis.delete(key)
        redis.close()
        load_settings.cache_clear()


async def _terminal(client: httpx.AsyncClient, url: str) -> dict:
    for _ in range(600):
        response = await client.get(url)
        assert response.status_code == 200, response.text
        status = response.json()
        if status["state"] in {"completed", "failed", "cancelled"}:
            return status
        await asyncio.sleep(0.05)
    raise AssertionError("live research run did not reach a terminal state")


@asynccontextmanager
async def local_http_api(app):
    """Serve the same app on its current loop so retained-store pools stay local."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    listener.setblocking(False)
    server = uvicorn.Server(
        uvicorn.Config(app, lifespan="off", log_level="error", loop="asyncio")
    )
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        for _ in range(200):
            if server.started:
                break
            if task.done():
                await task
                raise AssertionError("Local API server stopped before readiness")
            await asyncio.sleep(0.01)
        assert server.started, "Local API server did not become ready"
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, 5)
        finally:
            listener.close()


@pytest.mark.asyncio
async def test_two_objectives_use_http_adapters_and_recover_actual_bytes_through_mcp(
    durable_apps, provider_twin: LocalProviderTwin, monkeypatch: pytest.MonkeyPatch
):
    apps, _, _, _, make_app, cleanup_research_ids, cleanup_clients = durable_apps
    app = apps[0]
    owner = {"Authorization": "Bearer live-http-acceptance-owner"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://acceptance",
        headers=owner,
    ) as client:
        first_objective = next(iter(OBJECTIVES))
        first = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "aurora-objective"},
            json={"objective": first_objective},
        )
        assert first.status_code == 202, first.text
        first_admission = first.json()
        cleanup_research_ids.append(first_admission["research_id"])
        duplicate = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "aurora-objective"},
            json={"objective": first_objective},
        )
        assert duplicate.status_code == 202
        assert duplicate.json()["run_id"] == first_admission["run_id"]
        first_status = await _terminal(client, first_admission["status_url"])
        assert first_status["state"] == "completed", first_status

        mcp_dir = str(Path(__file__).resolve().parents[2] / "mcp-svc")
        if mcp_dir not in sys.path:
            sys.path.insert(0, mcp_dir)
        mcp_server = importlib.import_module("mcp_server")
        from groktocrawl_client import GroktocrawlClient

        mcp_client = GroktocrawlClient(base_url="http://acceptance")
        cleanup_clients.append(mcp_client)
        mcp_client._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://acceptance",
            headers=owner,
        )
        prior_client = mcp_server._client
        monkeypatch.setattr(mcp_server, "_client", mcp_client)
        second_objective = tuple(OBJECTIVES)[1]
        mcp_response, _structured = await mcp_server.mcp.call_tool(
            "research_create",
            {"objective": second_objective, "idempotency_key": "birch-objective"},
        )
        second_admission = json.loads(mcp_response[0].text)
        cleanup_research_ids.append(second_admission["research_id"])
        second_status = await _terminal(client, second_admission["status_url"])
        assert second_status["state"] == "completed", second_status
        assert second_status["result"]["research_id"] == second_admission["research_id"]
        mcp_status_response, _structured = await mcp_server.mcp.call_tool(
            "research_status", {"run_id": second_admission["run_id"]}
        )
        assert json.loads(mcp_status_response[0].text)["state"] == "completed"

        assert [item["query"] for item in provider_twin.search_requests] == [
            first_objective,
            first_objective + " independent replication",
            first_objective + " limitations",
            second_objective,
            second_objective + " independent replication",
            second_objective + " limitations",
        ]
        assert len(provider_twin.capture_requests) == 6
        assert all(
            item.get("lightweight_only") is True
            for item in provider_twin.capture_requests
        )
        assert len(provider_twin.model_requests) == 6
        assert all(
            item["model"] == "acceptance-local-model"
            for item in provider_twin.model_requests
        )
        model_inputs = [
            json.loads(item["messages"][1]["content"])
            for item in provider_twin.model_requests
        ]
        for objective, (_url, source_body) in OBJECTIVES.items():
            construction = next(
                item
                for item in model_inputs
                if item.get("objective") == objective and "sources" in item
            )
            assert source_body in "".join(
                line["text"]
                for source in construction["sources"]
                for line in source["lines"]
            )

        # Drop all route process state, create a distinct FastAPI app, and recover
        # source bytes/artifacts through the durable ledger + PostgreSQL authority.
        for current_app in apps:
            for name in ("searxng_client", "scraper_client"):
                await getattr(current_app.state, name).close()
        experimental._RUNS.clear()
        experimental._IDEMPOTENCY.clear()
        experimental._DURABLE_LEDGERS.clear()
        experimental._ARTIFACT_AUTHORITIES.clear()
        recovered_app = make_app()
        apps.append(recovered_app)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=recovered_app),
            base_url="http://acceptance",
            headers=owner,
        ) as recovered:
            observations = []
            for admission, objective, expected_url, expected_body, objective_marker in (
                (
                    first_admission,
                    first_objective,
                    *OBJECTIVES[first_objective],
                    "AURORA",
                ),
                (
                    second_admission,
                    second_objective,
                    *OBJECTIVES[second_objective],
                    "BIRCH",
                ),
            ):
                workspace = await recovered.get(
                    f"/experimental/research/v1/workspace/{admission['run_id']}"
                )
                assert workspace.status_code == 200, workspace.text
                document = workspace.json()
                assert document["state"] == "completed"
                assert document["objective"] == objective
                evidence_link = next(
                    item
                    for item in document["evidence"]
                    if item.get("source", {}).get("canonical_url") == expected_url
                )
                evidence = await recovered.get(evidence_link["url"])
                assert evidence.status_code == 200, evidence.text
                assert evidence.json()["body"].encode() == expected_body.encode()
                assert (
                    evidence.json()["content_digest"]
                    == hashlib.sha256(expected_body.encode()).hexdigest()
                )
                summary_url = document["actions"]["render_summary"]["url"]
                summary = await recovered.get(summary_url)
                assert summary.status_code == 200
                assert objective_marker in summary.text
                assert expected_body in summary.text
                observations.append((evidence.json()["body"], summary.text))

            assert observations[0][0] != observations[1][0]
            assert observations[0][1] != observations[1][1]
        monkeypatch.setattr(mcp_server, "_client", prior_client)


@pytest.mark.asyncio
async def test_seeds_only_run_never_searches_and_cites_only_seed(
    durable_apps, provider_twin: LocalProviderTwin
):
    apps, _, _, ledgers, _, cleanup_research_ids, _ = durable_apps
    app = apps[0]
    objective = next(iter(OBJECTIVES))
    seed, _body = OBJECTIVES[objective]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://acceptance",
        headers={"Authorization": "Bearer live-http-acceptance-owner"},
    ) as client:
        response = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "seeds-only-official"},
            json={
                "objective": objective,
                "source_scope": {"mode": "seeds_only", "seed_urls": [seed]},
            },
        )
        assert response.status_code == 202, response.text
        admission = response.json()
        cleanup_research_ids.append(admission["research_id"])
        duplicate = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "seeds-only-official"},
            json={
                "objective": objective,
                "source_scope": {"mode": "seeds_only", "seed_urls": [seed]},
            },
        )
        assert duplicate.status_code == 202
        assert duplicate.json()["run_id"] == admission["run_id"]
        conflict = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "seeds-only-official"},
            json={
                "objective": objective,
                "source_scope": {
                    "mode": "allowlist",
                    "allowed_hosts": ["research.test"],
                },
            },
        )
        assert conflict.status_code == 409
        status = await _terminal(client, admission["status_url"])
        assert status["state"] == "completed", status
        workspace = await client.get(
            f"/experimental/research/v1/workspace/{admission['run_id']}"
        )
        assert workspace.status_code == 200, workspace.text
        urls = {
            item["source"]["canonical_url"]
            for item in workspace.json()["evidence"]
            if item.get("source")
        }
        assert urls == {seed}

    assert provider_twin.search_requests == []
    assert [item["url"] for item in provider_twin.capture_requests] == [seed]
    admitted = ledgers[0].get(admission["run_id"])
    assert admitted is not None
    assert admitted.payload["policy_version"] == "durable-live/6"
    assert admitted.payload["source_scope"]["mode"] == "seeds_only"


@pytest.mark.asyncio
async def test_unavailable_permitted_source_fails_with_explicit_scope_error(
    durable_apps, provider_twin: LocalProviderTwin
):
    apps, _, _, _, _, cleanup_research_ids, _ = durable_apps
    app = apps[0]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://acceptance",
        headers={"Authorization": "Bearer live-http-acceptance-owner"},
    ) as client:
        response = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "seeds-only-missing"},
            json={
                "objective": "Verify a source that is not available",
                "source_scope": {
                    "mode": "seeds_only",
                    "seed_urls": ["https://research.test/missing"],
                },
            },
        )
        assert response.status_code == 202, response.text
        admission = response.json()
        cleanup_research_ids.append(admission["research_id"])
        status = await _terminal(client, admission["status_url"])
        assert status["state"] == "failed", status
        assert status["error"]["code"] == "source_scope_unavailable"
        assert status["error"]["coverage"] == "insufficient"

    assert provider_twin.search_requests == []
    assert [item["url"] for item in provider_twin.capture_requests] == [
        "https://research.test/missing"
    ]


@pytest.mark.asyncio
async def test_allowlist_with_no_permitted_result_fails_explicitly(
    durable_apps, provider_twin: LocalProviderTwin
):
    apps, _, _, _, _, cleanup_research_ids, _ = durable_apps
    app = apps[0]
    objective = next(iter(OBJECTIVES))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://acceptance",
        headers={"Authorization": "Bearer live-http-acceptance-owner"},
    ) as client:
        response = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "allowlist-no-match"},
            json={
                "objective": objective,
                "source_scope": {
                    "mode": "allowlist",
                    "allowed_hosts": ["allowed.test"],
                },
            },
        )
        assert response.status_code == 202, response.text
        admission = response.json()
        cleanup_research_ids.append(admission["research_id"])
        status = await _terminal(client, admission["status_url"])
        assert status["state"] == "failed", status
        assert status["error"]["code"] == "source_scope_unavailable"
        assert status["error"]["coverage"] == "insufficient"

    assert provider_twin.search_requests
    assert provider_twin.capture_requests == []


@pytest.mark.asyncio
async def test_live_search_failure_is_not_reported_as_success(
    durable_apps, provider_twin
):
    apps, _, _, _, _, cleanup_research_ids, _cleanup_clients = durable_apps
    app = apps[0]
    objective = "What does the unavailable local source establish?"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://acceptance"
    ) as client:
        created = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "empty-search"},
            json={"objective": objective},
        )
        assert created.status_code == 202, created.text
        cleanup_research_ids.append(created.json()["research_id"])
        status = await _terminal(client, created.json()["status_url"])
        assert status["state"] == "failed"
        assert status["error"]["code"] in {"research_run_failed", "outcome_unknown"}
        assert "result" not in status or status["result"] is None
        assert any(item["query"] == objective for item in provider_twin.search_requests)
        assert not provider_twin.capture_requests
        assert len(provider_twin.model_requests) == 1
        assert (
            json.loads(provider_twin.model_requests[0]["messages"][1]["content"])[
                "planning"
            ]
            is True
        )


@pytest.fixture
def terminal_callback_url(monkeypatch, provider_twin):
    from agent import webhook

    from common import source_http

    local_url = httpx.URL(provider_twin.base_url + "/callback")
    public_url = local_url.copy_with(host="callback.test")
    pinned_url = public_url.copy_with(host="8.8.8.8")
    destination = str(public_url)
    resolve_and_validate = source_http.resolve_and_validate

    def local_test_destination(url):
        assert url in {destination, destination + "?rotation=1"}

    async def resolve_fixture(host, port):
        assert (host, port) == (public_url.host, public_url.port)
        return [pinned_url.host]

    async def validate_fixture(authority):
        return await resolve_and_validate(authority, resolver=resolve_fixture)

    class CallbackTwinWire(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            # The guarded transport must pin the request before it reaches
            # this test-only wire. Connect only to the controlled HTTP twin.
            assert request.url == pinned_url
            assert request.headers["host"] == public_url.netloc.decode("ascii")
            request.url = local_url
            return await super().handle_async_request(request)

    monkeypatch.setattr(
        experimental, "validate_outbound_webhook_url", local_test_destination
    )
    monkeypatch.setattr(
        webhook, "validate_outbound_webhook_url", local_test_destination
    )
    monkeypatch.setattr(source_http, "resolve_and_validate", validate_fixture)
    monkeypatch.setattr(
        webhook,
        "SourceHTTPTransport",
        lambda: source_http.SourceHTTPTransport(
            transport=CallbackTwinWire(trust_env=False)
        ),
    )
    return destination


@pytest.mark.asyncio
@pytest.mark.parametrize("successful", [True, False])
@pytest.mark.parametrize("endpoint", ["runs", "followup"])
async def test_real_http_terminal_callback_has_stable_identity_and_status(
    durable_apps, provider_twin, terminal_callback_url, successful, endpoint
):
    from agent.experimental.research_notifications import deliver_notifications

    apps, _, _, ledgers, _, cleanup_research_ids, _ = durable_apps
    destination = terminal_callback_url
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=apps[0]),
        base_url="http://acceptance",
        headers={"Authorization": "Bearer live-http-acceptance-owner"},
    ) as client:
        objective = (
            next(iter(OBJECTIVES))
            if successful
            else "Unavailable callback test evidence"
        )
        route = (
            "/experimental/research/v1/runs"
            if endpoint == "runs"
            else "/v2/followup/execute"
        )
        request_body = {
            "objective" if endpoint == "runs" else "wording": objective,
            "webhook": destination,
        }
        created = await client.post(
            route,
            headers={"Idempotency-Key": "callback-" + str(successful)},
            json=request_body,
        )
        assert created.status_code == 202, created.text
        admission = created.json()
        cleanup_research_ids.append(admission["research_id"])
        status = await _terminal(client, admission["status_url"])
        state = "completed" if successful else "failed"
        assert status["state"] == state, status
        assert status["webhook"] == {"state": "pending", "attempts": 0}
        replay = await client.post(
            route,
            headers={"Idempotency-Key": "callback-" + str(successful)},
            json=request_body,
        )
        assert replay.status_code == 202, replay.text
        assert replay.json()["run_id"] == admission["run_id"]
        conflict = await client.post(
            route,
            headers={"Idempotency-Key": "callback-" + str(successful)},
            json={**request_body, "webhook": destination + "?rotation=1"},
        )
        assert conflict.status_code == 409, conflict.text
        await deliver_notifications(ledgers[0])
        assert len(provider_twin.callback_requests) == 1
        body = json.loads(provider_twin.callback_requests[0][0])
        assert body["type"] == "research." + state
        assert body["webhookId"] == body["id"] == admission["run_id"]
        assert body["data"]["research_id"] == admission["research_id"]
        assert body["success"] is successful
        status = (await client.get(admission["status_url"])).json()
        assert status["webhook"] == {"state": "delivered", "attempts": 1}
        assert destination not in json.dumps(status)


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["runs", "followup"])
async def test_as_of_never_turns_a_new_capture_into_historical_evidence(
    durable_apps, endpoint
):
    apps, _, _, _, _, cleanup_research_ids, _ = durable_apps
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=apps[0]),
        base_url="http://acceptance",
        headers={"Authorization": "Bearer live-http-acceptance-owner"},
    ) as client:
        response = await client.post(
            "/experimental/research/v1/runs"
            if endpoint == "runs"
            else "/v2/followup/execute",
            headers={"Idempotency-Key": "past-evaluation"},
            json={
                "objective" if endpoint == "runs" else "wording": next(
                    iter(OBJECTIVES)
                ),
                "as_of": "2026-01-01T00:00:00Z",
            },
        )
        assert response.status_code == 202, response.text
        cleanup_research_ids.append(response.json()["research_id"])
        status = await _terminal(client, response.json()["status_url"])
        assert status["state"] == "failed", status
        assert status["error"]["code"] == "historical_validity_unestablished"
        assert status["result"] is None


@pytest.mark.asyncio
async def test_live_retained_source_drives_independent_followup_and_owned_session(
    durable_apps, provider_twin, monkeypatch
):
    from agent.session_store import SessionStore

    apps, _, _, ledgers, make_app, cleanup_roots, cleanup_clients = durable_apps
    owner = {"Authorization": "Bearer live-http-acceptance-owner"}
    session_id = None
    store = SessionStore(
        redis_url=os.environ.get("DURABLE_RESEARCH_REDIS_URL")
        or os.environ["VALKEY_URL"]
    )
    try:
        async with (
            local_http_api(apps[0]) as api_url,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=apps[0]),
                base_url="http://acceptance",
                headers=owner,
            ) as client,
        ):
            created = await client.post(
                "/experimental/research/v1/runs",
                headers={"Idempotency-Key": "followup-original"},
                json={"objective": next(iter(OBJECTIVES))},
            )
            assert created.status_code == 202, created.text
            original = created.json()
            cleanup_roots.append(original["research_id"])
            assert (await _terminal(client, original["status_url"]))[
                "state"
            ] == "completed"
            workspace = (
                await client.get(
                    f"/experimental/research/v1/workspace/{original['run_id']}"
                )
            ).json()
            original_url, original_body = next(iter(OBJECTIVES.values()))
            source = next(
                item
                for item in workspace["evidence"]
                if item.get("source", {}).get("canonical_url") == original_url
            )
            retained = (await client.get(source["url"])).json()
            assert retained["body"] == original_body
            selection = {
                "kind": "root",
                "container_id": original["research_id"],
                "ref_id": source["snapshot_id"],
                "subject": "Aurora battery pilot",
            }
            followup_body = {"wording": tuple(OBJECTIVES)[1], "selected": [selection]}
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                str(Path(__file__).resolve().parents[2] / "groktocrawl"),
                "--server",
                api_url,
                "--json",
                "followup",
                json.dumps(followup_body),
                "--execute",
                "--idempotency-key",
                "followup-root-selection",
                env={
                    **os.environ,
                    "GROKTOCRAWL_API_KEY": "live-http-acceptance-owner",
                    "API_KEY": "",
                },
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(process.communicate(), 30)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            assert process.returncode == 0, stderr.decode()
            admission = json.loads(stdout)
            assert admission["success"] is True
            cleanup_roots.append(admission["research_id"])
            assert admission["run_id"] != original["run_id"]
            assert admission["research_id"] != original["research_id"]
            assert (await _terminal(client, admission["status_url"]))[
                "state"
            ] == "completed"
            before = (
                len(provider_twin.search_requests),
                len(provider_twin.capture_requests),
                len(provider_twin.model_requests),
            )
            duplicate = await client.post(
                "/v2/followup/execute",
                headers={"Idempotency-Key": "followup-root-selection"},
                json=followup_body,
            )
            assert duplicate.status_code == 202, duplicate.text
            assert duplicate.json()["run_id"] == admission["run_id"]
            assert before == (
                len(provider_twin.search_requests),
                len(provider_twin.capture_requests),
                len(provider_twin.model_requests),
            )
            constructed = next(
                json.loads(item["messages"][1]["content"])
                for item in provider_twin.model_requests
                if json.loads(item["messages"][1]["content"]).get("objective")
                == tuple(OBJECTIVES)[1]
                and "sources" in json.loads(item["messages"][1]["content"])
            )
            text = "".join(
                line["text"]
                for item in constructed["sources"]
                for line in item["lines"]
            )
            assert original_body in text
            assert OBJECTIVES[tuple(OBJECTIVES)[1]][1] in text
            durable = ledgers[0].get(admission["run_id"])
            assert (
                durable.payload["selected_sources"][0]["origin_id"]
                == f"root:{original['research_id']}:{source['snapshot_id']}"
            )
            assert (
                durable.payload["selected_sources"][0]["lineage_id"]
                == retained["content_digest"]
            )
            assert (
                durable.payload["selected_sources"][0]["retrieved_at"]
                == retained["retrieved_at"]
            )

            session = await client.post("/v2/session/create", json={"ttl": 120})
            assert session.status_code == 200, session.text
            session_id = session.json()["sessionId"]
            attached = await client.post(
                f"/experimental/research/v1/sessions/{session_id}/attachments",
                json={"run_id": original["run_id"], "expected_revision": 0},
            )
            assert attached.status_code == 200, attached.text
            stored_refs = {
                ref: await store.aget_ref(session_id, ref)
                for ref in attached.json()["ref_ids"]
            }
            ref_id = next(
                ref
                for ref, material in stored_refs.items()
                if material["url"] == original_url
            )
            saved = await store.aget_ref(session_id, ref_id)
            assert "markdown" not in saved
            assert saved["content_digest"] == retained["content_digest"]
            step = await client.post(
                f"/v2/session/{session_id}/step",
                json={
                    "action": "query",
                    "params": {
                        "question": "What does the Aurora battery pilot report?",
                        "ref_ids": [ref_id],
                    },
                },
            )
            assert step.status_code == 200, step.text
            assert original_body in provider_twin.session_contexts[-1]
            citation = step.json()["result"]["citations"][0]
            assert citation["ref_id"] == ref_id
            assert citation["content_digest"] == retained["content_digest"]
            session_selection = {
                "kind": "session",
                "container_id": session_id,
                "ref_id": ref_id,
                "subject": "Aurora battery pilot",
            }
            mcp_dir = str(Path(__file__).resolve().parents[2] / "mcp-svc")
            if mcp_dir not in sys.path:
                sys.path.insert(0, mcp_dir)
            mcp_server = importlib.import_module("mcp_server")
            from groktocrawl_client import GroktocrawlClient

            mcp_client = GroktocrawlClient(base_url=api_url)
            mcp_client._client = httpx.AsyncClient(base_url=api_url, headers=owner)
            cleanup_clients.append(mcp_client)
            monkeypatch.setattr(mcp_server, "_client", mcp_client)
            reply, _structured = await mcp_server.mcp.call_tool(
                "followup_execute",
                {
                    "request": {
                        "wording": tuple(OBJECTIVES)[1],
                        "selected": [session_selection],
                    },
                    "idempotency_key": "followup-linked-session",
                },
            )
            linked = json.loads(reply[0].text)
            assert linked["success"] is True, linked
            cleanup_roots.append(linked["research_id"])
            linked_status = await _terminal(client, linked["status_url"])
            assert linked_status["state"] == "completed", linked_status

        experimental._RUNS.clear()
        experimental._IDEMPOTENCY.clear()
        experimental._DURABLE_LEDGERS.clear()
        experimental._ARTIFACT_AUTHORITIES.clear()
        recovered_app = make_app()
        apps.append(recovered_app)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=recovered_app),
            base_url="http://acceptance",
            headers=owner,
        ) as client:
            followup_workspace = (
                await client.get(
                    f"/experimental/research/v1/workspace/{admission['run_id']}"
                )
            ).json()
            inherited = []
            for item in followup_workspace["evidence"]:
                evidence = (await client.get(item["url"])).json()
                if (
                    evidence["origin_id"]
                    == f"root:{original['research_id']}:{source['snapshot_id']}"
                ):
                    inherited.append(evidence)
            assert len(inherited) == 1
            assert inherited[0]["body"] == original_body
            assert inherited[0]["lineage_id"] == retained["content_digest"]
            assert inherited[0]["url"] == original_url
            assert inherited[0]["retrieved_at"] == retained["retrieved_at"]
            exact = await client.get(f"/v2/session/{session_id}/evidence/{ref_id}")
            assert exact.status_code == 200, exact.text
            assert (
                "".join(span["quote"] for span in exact.json()["spans"])
                == original_body
            )
            deleted = await client.delete(
                f"/experimental/research/v1/research/{original['research_id']}"
            )
            assert deleted.status_code == 202, deleted.text
            before = (
                len(provider_twin.search_requests),
                len(provider_twin.capture_requests),
                len(provider_twin.model_requests),
            )
            refused = await client.post(
                "/v2/followup/execute",
                headers={"Idempotency-Key": "followup-after-root-deletion"},
                json={"wording": tuple(OBJECTIVES)[1], "selected": [session_selection]},
            )
            assert refused.status_code == 410, refused.text
            assert before == (
                len(provider_twin.search_requests),
                len(provider_twin.capture_requests),
                len(provider_twin.model_requests),
            )
    finally:
        if session_id is not None:
            await store.adelete(session_id)
        store.redis.close()


@pytest.mark.asyncio
async def test_current_undated_sources_explain_failure_and_survive_recovery(
    durable_apps, provider_twin
):
    apps, _, _, _, make_app, cleanup_ids, _ = durable_apps
    provider_twin.current_claim = True
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=apps[0]), base_url="http://acceptance"
    ) as client:
        response = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "unverified-source-freshness"},
            json={"objective": next(iter(OBJECTIVES))},
        )
        assert response.status_code == 202
        admitted = response.json()
        cleanup_ids.append(admitted["research_id"])
        status = await _terminal(client, admitted["status_url"])
        assert status["state"] == "failed"
        assert status["result"] is None
        assert status["error"]["code"] == "evidence_not_verified"
        assert status["error"]["reason"] == "source_freshness_unverified"
        assert "Source freshness could not be verified" in status["error"]["message"]
        assert status["error"]["retryable"] is False
        counts = (
            len(provider_twin.model_requests),
            len(provider_twin.search_requests),
            len(provider_twin.capture_requests),
        )
        assert counts[0] == 3  # planning, construction, review
        experimental._RUNS.clear()
        recovered = make_app()
        apps.append(recovered)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=recovered), base_url="http://acceptance"
        ) as fresh:
            reread = await fresh.get(admitted["status_url"])
            assert reread.json()["error"] == status["error"]
            events = await fresh.get(admitted["events_url"])
            assert "evidence_not_verified" in events.text
        assert counts == (
            len(provider_twin.model_requests),
            len(provider_twin.search_requests),
            len(provider_twin.capture_requests),
        )


@pytest.mark.asyncio
async def test_source_bounded_live_report_is_explicit_about_current_validity(
    durable_apps, provider_twin
):
    apps, _, _, ledgers, _, cleanup_ids, _ = durable_apps
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=apps[0]), base_url="http://acceptance"
    ) as client:
        capabilities = await client.get("/experimental/research/v1/capabilities")
        assert capabilities.status_code == 200
        assert (
            capabilities.json()["operations"]["runs"]["policy"]["timeout_seconds"]
            == 300
        )
        response = await client.post(
            "/experimental/research/v1/runs",
            headers={"Idempotency-Key": "source-bounded-answer"},
            json={"objective": next(iter(OBJECTIVES))},
        )
        assert response.status_code == 202
        admitted = response.json()
        assert (
            ledgers[-1].get(admitted["run_id"]).payload["policy_version"]
            == "durable-live/5"
        )
        cleanup_ids.append(admitted["research_id"])
        status = await _terminal(client, admitted["status_url"])
        assert status["state"] == "completed", status
        assert len(provider_twin.model_requests) == 3
        construction = json.loads(
            provider_twin.model_requests[1]["messages"][1]["content"]
        )
        assert construction["answer_basis"] == "captured_sources"
        for url in status["result"]["artifacts"].values():
            artifact = await client.get(url)
            assert artifact.status_code == 200
            assert (
                "does not independently confirm present-day validity" in artifact.text
            )
            assert "The captured sources report:" in artifact.text


@pytest.mark.asyncio
@pytest.mark.parametrize("limited_call", [1, 2, 3])
async def test_output_limit_is_retained_through_http_status_and_restart(
    durable_apps, provider_twin, limited_call
):
    apps, _, _, ledgers, make_app, cleanup_ids, _ = durable_apps
    provider_twin.limit_on_model_call = limited_call
    body = {"objective": next(iter(OBJECTIVES))}
    headers = {"Idempotency-Key": "output-limit-case"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=apps[0]), base_url="http://acceptance"
    ) as client:
        response = await client.post(
            "/experimental/research/v1/runs", headers=headers, json=body
        )
        assert response.status_code == 202
        admitted = response.json()
        cleanup_ids.append(admitted["research_id"])
        status = await _terminal(client, admitted["status_url"])
        assert status["state"] == "failed", status
        assert status["result"] is None
        assert status["error"] == {
            "code": "model_output_limit",
            "message": "Model response reached its output limit. No report was published.",
            "diagnostics": {
                "finish_reason": "length",
                "http_status": 200,
                "input_tokens": 123,
                "output_tokens": 8192,
            },
            "retryable": False,
        }
        ledger = ledgers[-1]
        retained = json.loads(ledger.redis.get(ledger._run_key(admitted["run_id"])))
        assert retained["operations"][f"model:{limited_call}"]["state"] == "receipt"
        assert not ledger.has_pending_dispatch(admitted["run_id"])
        assert "PRIVATE RESPONSE" not in json.dumps(retained["operations"])
        counts = (
            len(provider_twin.model_requests),
            len(provider_twin.search_requests),
            len(provider_twin.capture_requests),
        )
        assert counts[0] == limited_call
        experimental._RUNS.clear()
        recovered = make_app()
        apps.append(recovered)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=recovered), base_url="http://acceptance"
        ) as fresh:
            assert (await fresh.get(admitted["status_url"])).json()["error"] == status[
                "error"
            ]
            replay = await fresh.post(
                "/experimental/research/v1/runs", headers=headers, json=body
            )
            assert replay.status_code == 202
            assert replay.json()["run_id"] == admitted["run_id"]
            events = await fresh.get(admitted["events_url"])
            assert "model_output_limit" in events.text
            assert "PRIVATE RESPONSE" not in events.text
        assert counts == (
            len(provider_twin.model_requests),
            len(provider_twin.search_requests),
            len(provider_twin.capture_requests),
        )


async def _verify_offline_upgrade(db):
    """Exercise the actual component on the isolated schema-16 acceptance database."""
    from dataclasses import replace

    from agent.experimental.migration_runner import migrate
    from agent.experimental.offline_schema import OFFLINE_V1
    from agent.experimental.source_store import StorageConflictError

    async with db._transaction(read=True) as conn:
        initial = await OFFLINE_V1.inspect(conn)
        roots = await (
            await conn.execute(
                "SELECT research_id, scope_id FROM research_staging.research_artifact_sets"
            )
        ).fetchall()
    if initial == 0:
        with pytest.raises(StorageConflictError):
            await migrate(db, OFFLINE_V1, auto=False)

        async def interrupted(conn):
            await OFFLINE_V1.apply(conn)
            raise TimeoutError("lost before commit")

        with pytest.raises(TimeoutError):
            await migrate(db, replace(OFFLINE_V1, apply=interrupted), auto=True)
        async with db._transaction(read=True) as conn:
            assert await OFFLINE_V1.inspect(conn) == 0

    results = await asyncio.gather(
        migrate(db, OFFLINE_V1, auto=True),
        migrate(db, OFFLINE_V1, auto=True),
    )
    assert sum(results) == 1 - initial
    await db.install_offline()
    assert not await migrate(db, OFFLINE_V1, auto=False)
    async with db._transaction(read=True) as conn:
        retained = await (
            await conn.execute(
                "SELECT research_id, scope_id FROM research_staging.research_artifact_sets"
            )
        ).fetchall()
        assert {(r["scope_id"], r["research_id"]) for r in roots} <= {
            (r["scope_id"], r["research_id"]) for r in retained
        }
    # Inject drift inside rollback-only transactions. No fixture data is removed.
    for statement in (
        "ALTER TABLE research_staging.offline_requests RENAME TO offline_incomplete",
        "ALTER TABLE research_staging.offline_exports ALTER COLUMN generation DROP NOT NULL",
        "ALTER TABLE research_staging.offline_version RENAME COLUMN version TO wrong_version",
        "ALTER TABLE research_staging.offline_exports ALTER COLUMN omissions DROP DEFAULT",
    ):
        with pytest.raises(StorageConflictError):
            async with db._transaction() as conn, conn.transaction(force_rollback=True):
                await conn.execute(statement)
                await OFFLINE_V1.inspect(conn)
    assert not await migrate(db, OFFLINE_V1, auto=True)


@pytest.mark.asyncio
async def test_offline_export_uses_retained_capture_and_retries_only_publication(
    durable_apps, provider_twin, monkeypatch, tmp_path
):
    from io import BytesIO
    from zipfile import ZipFile

    from agent import auth
    from agent.experimental.export_jobs import Exports, collect_exports
    from agent.job_execution import JobExecutionCoordinator
    from agent.outputs.service import OutputService
    from agent.routes import offline_exports
    from agent.store import JobStore
    from agent.tasks import TaskTracker

    apps, _, _, _, _, cleanup, _ = durable_apps
    app = apps[0]
    key = "live-http-acceptance-owner"
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "API_KEY", key)
    headers = {"Authorization": f"Bearer {key}"}
    db = Exports(app.state.research_postgres_dsn)
    await _verify_offline_upgrade(db)
    app.include_router(offline_exports.router)
    app.state.output_service = OutputService(
        app.state.valkey_url,
        json.dumps(
            {
                "artifact_destination": {
                    "type": "private_download",
                    "name": "fixture",
                    "directory": str(tmp_path / "archives"),
                }
            }
        ),
    )
    target = app.state.output_service.artifact_destination
    store = app.state.job_store = JobStore(app.state.valkey_url)
    tracker = app.state.task_tracker = TaskTracker()
    app.state.job_executor = JobExecutionCoordinator(store, tracker, app)
    base = "/experimental/research/v1"

    async def check_sweep():
        scope, research = uuid4(), uuid4()
        capture = await db.stage_html(scope, research, "url", "url", "md", "html")
        async with db._transaction() as conn:
            await conn.execute(
                "UPDATE research_staging.offline_captures SET staged_at=now()-interval '2 hours' WHERE capture_id=%s",
                (capture,),
            )
        fresh = await db.stage_html(scope, research, "new", "new", "md", "html")
        query = "SELECT capture_id FROM research_staging.offline_captures WHERE research_id=%s"
        async with db._transaction() as conn:
            await db._lock_execution(conn, scope, research)
            await asyncio.wait_for(collect_exports(db, target), 5)
            assert len(await (await conn.execute(query, (research,))).fetchall()) == 2
        await collect_exports(db, target)
        async with db._transaction() as conn:
            rows = await (await conn.execute(query, (research,))).fetchall()
            assert [str(row["capture_id"]) for row in rows] == [fresh]
            await conn.execute(
                "DELETE FROM research_staging.offline_captures WHERE research_id=%s",
                (research,),
            )

    async def wait(job):
        for _ in range(300):
            actual = store.get_job(job["job_id"])
            if actual and actual["status"] != "processing":
                return actual["status"]
            await asyncio.sleep(0.05)
        raise AssertionError("export worker did not terminate")

    try:
        from agent.experimental.offline_startup import start_offline

        monkeypatch.setenv("GROKTOCRAWL_MIGRATIONS", "verify")
        await start_offline(app, target)
        assert app.state.offline_ready
        await check_sweep()
        async with (
            local_http_api(app) as url,
            httpx.AsyncClient(base_url=url, headers=headers) as client,
        ):
            response = await client.post(
                base + "/runs",
                json={"objective": next(iter(OBJECTIVES)), "preserve_html": True},
                headers={"Idempotency-Key": "preserve-offline"},
            )
            assert response.status_code == 202, response.text
            run = response.json()
            cleanup.append(run["research_id"])
            state = await _terminal(client, run["status_url"])
            assert state["state"] == "completed", state
            before = (
                len(provider_twin.capture_requests),
                len(provider_twin.model_requests),
            )
            assert provider_twin.capture_requests[-1]["preserve_html"]
            assert "Original capture" not in json.dumps(provider_twin.model_requests)
            body = {"run_id": run["run_id"]}
            path = base + "/exports"

            async def create():
                reply = await client.post(
                    path, json=body, headers={"Idempotency-Key": "export-one"}
                )
                assert reply.status_code == 202, reply.text
                return reply.json()

            def outage(*args):
                raise OSError("fixture publication unavailable")

            with monkeypatch.context() as patch:
                patch.setattr(target, "open_verified", outage)
                first, second = await asyncio.gather(create(), create())
                assert first == second
                assert await wait(first) == "failed"
            status = first["status_url"]
            failed = (await client.get(status)).json()
            assert (failed["generation"], failed["delivery"]) == ("ready", "failed"), (
                failed
            )
            original = list(target.directory.glob("gc-*.zip"))
            assert len(original) == 1
            inode = original[0].stat().st_ino
            with monkeypatch.context() as patch:
                patch.setattr(target, "store", outage)
                for i in range(2):
                    retry = await client.post(
                        status + "/retry",
                        json={},
                        headers={"Idempotency-Key": f"retry-{i}"},
                    )
                    assert retry.status_code == 202, retry.text
                    assert await wait(retry.json()) == "completed"
            assert original[0].stat().st_ino == inode
            assert before == (
                len(provider_twin.capture_requests),
                len(provider_twin.model_requests),
            )
            ready = (await client.get(status)).json()
            archive = await client.get(ready["download_url"])
            assert (
                hashlib.sha256(archive.content).hexdigest()
                == ready["digest"]
                == failed["digest"]
            )
            with ZipFile(BytesIO(archive.content)) as bundle:
                page = bundle.read("sources/0001/index.html")
                assert b"Original capture" in page and b"evil()" not in page
            from tests.service.test_cli import _cli_ns

            monkeypatch.setenv("GROKTOCRAWL_API_KEY", key)
            cli = _cli_ns["Client"](server=url)
            destination = tmp_path / "download.zip"
            await asyncio.to_thread(
                cli.save_export, first["export_id"], str(destination)
            )
            assert destination.read_bytes() == archive.content
            monkeypatch.syspath_prepend(
                str(Path(__file__).resolve().parents[2] / "mcp-svc")
            )
            from groktocrawl_client import GroktocrawlClient

            mcp_client = GroktocrawlClient(base_url=url, api_key=key)
            try:
                assert (
                    await mcp_client.offline_bytes(first["export_id"], 2 * 1024 * 1024)
                    == archive.content
                )
            finally:
                await mcp_client.close()
            wrong = await client.get(
                ready["download_url"], headers={"Authorization": "Bearer wrong"}
            )
            assert wrong.status_code == 403
            conflict = await client.post(
                path,
                json={**body, "formats": ["html"]},
                headers={"Idempotency-Key": "export-one"},
            )
            assert conflict.status_code == 409
            single = await client.post(
                path,
                json={**body, "snapshots": ["source-1"], "formats": ["html"]},
                headers={"Idempotency-Key": "single"},
            )
            assert await wait(single.json()) == "completed"
            await client.delete(base + "/research/" + run["research_id"])
            assert (await client.get(ready["download_url"])).status_code == 404
            await collect_exports(db, target)
            assert not target.stored_ids()
    finally:
        await tracker.shutdown()
        store.redis.close()
        await app.state.output_service.redis.aclose()


def _portal_headers(subject: str, token: str, key: str = "portal-service-key") -> dict:
    return {
        "Authorization": f"Bearer {key}",
        "X-GroktoCrawl-Portal-Subject": subject,
        "X-GroktoCrawl-Portal-Token": token,
    }


async def _enable_portal_profiles(app, monkeypatch, tmp_path) -> str:
    from agent import auth
    from agent.experimental.migration_runner import migrate
    from agent.experimental.portal_schema import PORTAL_PRESENTATION_V1

    for flag in (
        "PORTAL_RETAINED_RESEARCH_OWNERS",
        "PORTAL_RETAINED_RESEARCH_PRESENTATION",
        "PORTAL_RETAINED_RESEARCH_ASK",
        "PORTAL_RETAINED_RESEARCH_DEEP",
    ):
        monkeypatch.setenv(f"FEATURE_{flag}", "true")
    token = "fixture-portal-owner-token-with-minimum-length"
    path = tmp_path / "owner-token"
    path.write_text(token)
    monkeypatch.setenv("PORTAL_RESEARCH_OWNER_TOKEN_FILE", str(path))
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "API_KEY", "portal-service-key")
    await migrate(
        ArtifactAuthority(app.state.research_postgres_dsn),
        PORTAL_PRESENTATION_V1,
        auto=True,
    )
    app.state.portal_presentation_ready = True
    return token


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["ask", "deep"])
async def test_portal_profile_publishes_exact_owned_result_and_survives_ledger_expiry(
    durable_apps, provider_twin, monkeypatch, tmp_path, profile
):
    apps, namespace, _redis, ledgers, make_app, _, _ = durable_apps
    app = apps[0]
    token = await _enable_portal_profiles(app, monkeypatch, tmp_path)
    objective, (source_url, source_text) = next(iter(OBJECTIVES.items()))
    root = "/experimental/research/v1"
    owner = _portal_headers("issuer:reader", token)
    foreign = _portal_headers("issuer:other", token)
    header = {"Idempotency-Key": "agreed-run"}
    payload = {"objective": objective, "profile": profile}

    async with (
        local_http_api(app) as base_url,
        httpx.AsyncClient(base_url=base_url, headers=owner) as client,
    ):
        cap = await client.get(f"{root}/capabilities")
        assert cap.json()["operations"]["runs"]["profiles"][profile]["available"]
        response = await client.post(f"{root}/runs", json=payload, headers=header)
        assert response.status_code == 202, response.text
        run = response.json()
        try:
            status = await _terminal(client, run["status_url"])
            assert status["state"] == "completed", status
            if profile == "ask":
                assert len(provider_twin.model_requests) == 1
                assert provider_twin.model_requests[0]["stream"]
                assert status["result"]["artifacts"] == {}
            else:
                assert len(provider_twin.model_requests) > 1
                assert set(status["result"]["artifacts"]) == {
                    "summary",
                    "analysis",
                    "dossier",
                }

            workspace_url = f"{root}/workspace/{run['run_id']}"
            view = (await client.get(workspace_url)).json()
            saved = view["presentation"]
            assert saved["profile"] == profile
            assert saved["run_id"] == run["run_id"]
            assert saved["sources"][0]["url"] == source_url
            assert saved["sources"][0]["title"] == "Original captured title"
            assert (
                saved["citations"][0]["snapshot_id"]
                == saved["sources"][0]["snapshot_id"]
            )
            assert "[1]" in saved["answer_markdown"]
            assert source_text in saved["answer_markdown"]
            assert f"[1]: <{source_url}>" in saved["copy_markdown"]
            if profile == "deep":
                expected = await client.get(status["result"]["artifacts"]["summary"])
                assert expected.text == saved["answer_markdown"]
            evidence_url = f"{root}/research/{run['research_id']}/evidence/{saved['sources'][0]['snapshot_id']}"
            assert (await client.get(evidence_url)).json()["body"] == source_text
            for url in (
                workspace_url,
                run["status_url"],
                run["events_url"],
                evidence_url,
            ):
                assert (await client.get(url, headers=foreign)).status_code == 404

            dispatches = tuple(
                len(values)
                for values in (
                    provider_twin.search_requests,
                    provider_twin.capture_requests,
                    provider_twin.model_requests,
                )
            )
            repeated = await client.post(f"{root}/runs", json=payload, headers=header)
            assert repeated.json()["run_id"] == run["run_id"]
            cross_mode = await client.post(
                f"{root}/runs",
                json={**payload, "profile": "deep" if profile == "ask" else "ask"},
                headers=header,
            )
            assert cross_mode.status_code == 409
            for name in ("ASK", "DEEP"):
                monkeypatch.setenv(f"FEATURE_PORTAL_RETAINED_RESEARCH_{name}", "false")
            disabled = await client.post(
                f"{root}/runs",
                json=payload,
                headers={"Idempotency-Key": "new-when-disabled"},
            )
            assert disabled.status_code == 503
            omitted = await client.post(
                f"{root}/runs",
                json={"objective": objective},
                headers={"Idempotency-Key": "owner-omitting-profile"},
            )
            assert omitted.status_code == 422
            retry = await client.post(f"{root}/runs", json=payload, headers=header)
            assert retry.json()["run_id"] == run["run_id"]

            portal_ledger = next(
                ledger
                for ledger in ledgers
                if ledger.namespace == f"{namespace}:portal"
            )
            legacy_ledger = next(
                ledger for ledger in ledgers if ledger.namespace == namespace
            )
            assert legacy_ledger.get(run["run_id"]) is None
            portal_ledger.redis.delete(portal_ledger._run_key(run["run_id"]))
            experimental._RUNS.clear()
            fresh_app = make_app()
            fresh_app.state.portal_presentation_ready = True
            apps.append(fresh_app)
            async with (
                local_http_api(fresh_app) as fresh_url,
                httpx.AsyncClient(base_url=fresh_url, headers=owner) as fresh,
            ):
                restored = await fresh.get(workspace_url)
                assert restored.status_code == 200, restored.text
                assert restored.json()["presentation"] == saved
                assert (await fresh.get(evidence_url)).json()["body"] == source_text
                assert (
                    await fresh.delete(
                        f"{root}/research/{run['research_id']}", headers=foreign
                    )
                ).status_code == 404
            assert (
                tuple(
                    len(values)
                    for values in (
                        provider_twin.search_requests,
                        provider_twin.capture_requests,
                        provider_twin.model_requests,
                    )
                )
                == dispatches
            )
        finally:
            deleted = await client.delete(f"{root}/research/{run['research_id']}")
            assert deleted.status_code == 202, deleted.text


@pytest.mark.asyncio
async def test_portal_ask_missing_provider_terminal_frame_never_replays(
    durable_apps, provider_twin, monkeypatch, tmp_path
):
    apps, _, _, _, _, _, _ = durable_apps
    app = apps[0]
    token = await _enable_portal_profiles(app, monkeypatch, tmp_path)
    provider_twin.incomplete_ask = True
    objective = next(iter(OBJECTIVES))
    root = "/experimental/research/v1"
    headers = {
        **_portal_headers("issuer:reader", token),
        "Idempotency-Key": "interrupted-ask",
    }
    async with (
        local_http_api(app) as base_url,
        httpx.AsyncClient(base_url=base_url, headers=headers) as client,
    ):
        payload = {"objective": objective, "profile": "ask"}
        response = await client.post(f"{root}/runs", json=payload)
        assert response.status_code == 202, response.text
        run = response.json()
        try:
            status = await _terminal(client, run["status_url"])
            assert status["state"] == "failed"
            assert status["result"] is None
            assert status["error"]["code"] == "outcome_unknown"
            assert (await client.post(f"{root}/runs", json=payload)).json()[
                "run_id"
            ] == run["run_id"]
            experimental._RUNS.clear()
            assert (await client.get(run["status_url"])).json()["state"] == "failed"
            assert len(provider_twin.model_requests) == 1
        finally:
            await client.delete(f"{root}/research/{run['research_id']}")


@pytest.mark.asyncio
async def test_portal_ask_empty_evidence_is_saved_with_explicit_verification(
    durable_apps, provider_twin, monkeypatch, tmp_path
):
    apps, _, _, _, _, _, _ = durable_apps
    app = apps[0]
    token = await _enable_portal_profiles(app, monkeypatch, tmp_path)
    root = "/experimental/research/v1"
    headers = _portal_headers("issuer:reader", token)
    payload = {"objective": "Unmatched fixture objective", "profile": "ask"}
    async with (
        local_http_api(app) as base_url,
        httpx.AsyncClient(base_url=base_url, headers=headers) as client,
    ):
        monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_ASK", "false")
        offered = (await client.get(f"{root}/capabilities")).json()["operations"][
            "runs"
        ]["profiles"]
        assert not offered["ask"]["available"] and offered["deep"]["available"]
        closed = await client.post(
            f"{root}/runs", json=payload, headers={"Idempotency-Key": "closed"}
        )
        assert closed.status_code == 503
        assert provider_twin.search_requests == []
        monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_ASK", "true")
        rejected = await client.post(
            f"{root}/runs",
            json={
                **payload,
                "source_scope": {
                    "mode": "seeds_only",
                    "seed_urls": ["https://example.test/"],
                },
            },
            headers={"Idempotency-Key": "invalid-scope"},
        )
        assert rejected.status_code == 422
        assert provider_twin.search_requests == []
        response = await client.post(
            f"{root}/runs", json=payload, headers={"Idempotency-Key": "empty"}
        )
        assert response.status_code == 202, response.text
        run = response.json()
        try:
            status = await _terminal(client, run["status_url"])
            assert status["state"] == "completed", status
            assert status["result"]["verification"] == "insufficient_evidence"
            view = await client.get(f"{root}/workspace/{run['run_id']}")
            assert view.status_code == 200, view.text
            saved = view.json()["presentation"]
            assert saved["verification"] == "insufficient_evidence"
            assert saved["citations"] == saved["sources"] == []
            assert saved["copy_markdown"] == saved["answer_markdown"]
            assert len(provider_twin.search_requests) == 1
            assert provider_twin.capture_requests == provider_twin.model_requests == []
        finally:
            await client.delete(f"{root}/research/{run['research_id']}")


@asynccontextmanager
async def _ask_incident_archive(app, monkeypatch, tmp_path):
    from agent.experimental.offline_startup import start_offline
    from agent.job_execution import JobExecutionCoordinator
    from agent.outputs.service import OutputService
    from agent.routes import offline_exports
    from agent.store import JobStore
    from agent.tasks import TaskTracker

    monkeypatch.setenv("GROKTOCRAWL_MIGRATIONS", "auto")
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_WHOLE_RUN_EXPORTS", "true")
    app.include_router(offline_exports.router)
    tracker = app.state.task_tracker = TaskTracker()
    jobs = app.state.job_store = JobStore(app.state.valkey_url)
    app.state.job_executor = JobExecutionCoordinator(jobs, tracker, app)
    app.state.output_service = output = OutputService(
        app.state.valkey_url,
        json.dumps(
            {
                "artifact_destination": {
                    "name": "fixture-ask-incident",
                    "type": "private_download",
                    "directory": str(tmp_path / "ask-incident-archives"),
                }
            }
        ),
    )
    try:
        await start_offline(app, output.artifact_destination)
        assert app.state.offline_ready
        yield
    finally:
        await tracker.shutdown()
        jobs.redis.close()
        await output.redis.aclose()


async def _ask_incident_frames(client, path, started):
    frames = []
    first_answer = None
    async with client.stream("GET", path) as response:
        assert response.status_code == 200
        frame = ""
        async for line in response.aiter_lines():
            if line.startswith("event: "):
                frame = line.removeprefix("event: ")
            elif line.startswith("data: "):
                frames.append((frame, json.loads(line.removeprefix("data: "))))
                if frame == "answer" and first_answer is None:
                    first_answer = perf_counter() - started
    return frames, first_answer


async def _assert_ask_incident_archive(client, run, saved, foreign):
    path = "/experimental/research/v1/exports"
    reply = await client.post(
        path,
        headers={"Idempotency-Key": "capture-incident-export"},
        json={"run_id": run["run_id"], "scope": "whole_run", "formats": ["markdown"]},
    )
    assert reply.status_code == 202, reply.text
    async with asyncio.timeout(6):
        while True:
            status = (await client.get(reply.json()["status_url"])).json()
            if status.get("delivery") == "available":
                break
            assert status.get("delivery") != "failed", status
            await asyncio.sleep(0.05)
    assert status["completeness"] == "complete"
    download = await client.get(status["download_url"])
    assert download.status_code == 200
    assert hashlib.sha256(download.content).hexdigest() == status["digest"]
    assert (
        await client.get(status["download_url"], headers=foreign)
    ).status_code == 404
    with ZipFile(BytesIO(download.content)) as archive:
        assert archive.read("research.md") == saved["copy_markdown"].encode()
        document = json.loads(archive.read("manifest.json"))
        assert document["completeness"] == "complete"
        assert {item["snapshot_id"] for item in document["sources"]} == {
            item["snapshot_id"] for item in saved["sources"]
        }
        files = b"\n".join(archive.read(name) for name in archive.namelist())
        assert CAPTURE_INCIDENT_SOURCES[-1][0].encode() not in files
        assert CAPTURE_INCIDENT_SOURCES[-1][1].encode() not in files


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "slow",
        "restart",
        "transport",
        "timeout",
        "all_good",
        "all_blocked",
        "model_lost",
        "search_lost",
    ],
)
async def test_portal_ask_capture_acknowledgement_contract(
    durable_apps, provider_twin, monkeypatch, tmp_path, record_property, mode
):
    from agent.experimental import portal_ask_runner, quick_ask

    apps, namespace, _, ledgers, make_app, _, _ = durable_apps
    app = apps[0]
    token = await _enable_portal_profiles(app, monkeypatch, tmp_path)
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_ASK_STREAM", "true")
    monkeypatch.setenv("FEATURE_PORTAL_ASK_BACKGROUND_SAVE", "true")
    if mode == "timeout":
        monkeypatch.setattr(portal_ask_runner, "LIGHTWEIGHT_CAPTURE_TIMEOUT", 1.5)
    provider_twin.capture_incident = "slow" if mode == "restart" else mode
    provider_twin.incomplete_ask = mode == "model_lost"
    owner = _portal_headers("issuer:capture-incident", token)
    foreign = _portal_headers("issuer:other", token)
    payload = {"objective": CAPTURE_INCIDENT_QUERY, "profile": "ask"}
    header = {"Idempotency-Key": "capture-incident-admission"}
    root = "/experimental/research/v1"
    reached_evidence_builder = asyncio.Event()
    if mode == "restart":
        build = quick_ask.run_evidence_builder_async

        async def pause_before_first_build(*args, **kwargs):
            if not reached_evidence_builder.is_set():
                reached_evidence_builder.set()
                await asyncio.Event().wait()
            return await build(*args, **kwargs)

        monkeypatch.setattr(
            quick_ask, "run_evidence_builder_async", pause_before_first_build
        )

    async with (
        _ask_incident_archive(app, monkeypatch, tmp_path)
        if mode in {"slow", "transport", "timeout"}
        else nullcontext(),
        local_http_api(app) as base_url,
        httpx.AsyncClient(base_url=base_url, headers=owner, timeout=7) as client,
        AsyncExitStack() as restart_scope,
    ):
        started = perf_counter()
        response = await client.post(root + "/runs", json=payload, headers=header)
        assert response.status_code == 202, response.text
        run = response.json()
        stream_url = f"{root}/runs/{run['run_id']}/ask-stream"
        workspace_url = f"{root}/workspace/{run['run_id']}"
        research_url = f"{root}/research/{run['research_id']}"
        ledger = next(
            item for item in ledgers if item.namespace == f"{namespace}:portal"
        )
        try:
            if mode == "restart":
                await asyncio.wait_for(reached_evidence_builder.wait(), 6)
                prior = ledger.get(run["run_id"])
                assert prior is not None and prior.owner_generation == 1
                assert (
                    len(provider_twin.capture_requests) == 6
                    and provider_twin.model_requests == []
                )
                assert ledger.has_pending_dispatch(run["run_id"])
                assert not ledger.has_pending_dispatch(
                    run["run_id"], exclude_ask_captures=True
                )
                await experimental.stop_research_runs(app)
                ledger.redis.delete(ledger._lease_key(run["run_id"]))
                experimental._RUNS.clear()
                recovered_app = make_app()
                recovered_app.state.portal_presentation_ready = True
                apps.append(recovered_app)
                shutdown = asyncio.Event()
                recovery = asyncio.create_task(
                    experimental.recover_research_runs(recovered_app, shutdown)
                )

                async def finish_recovery():
                    shutdown.set()
                    await recovery
                    await experimental.stop_research_runs(recovered_app)

                restart_scope.push_async_callback(finish_recovery)
                recovered_url = await restart_scope.enter_async_context(
                    local_http_api(recovered_app)
                )
                client = await restart_scope.enter_async_context(
                    httpx.AsyncClient(base_url=recovered_url, headers=owner, timeout=7)
                )
                async with asyncio.timeout(6):
                    while ledger.get(run["run_id"]).owner_generation != 2:
                        await asyncio.sleep(0.05)
            if mode == "slow":
                async with client.stream("GET", stream_url) as initial_stream:
                    assert initial_stream.status_code == 200
                    async for line in initial_stream.aiter_lines():
                        if line.startswith("event: "):
                            break
            frames, first_answer = await _ask_incident_frames(
                client, stream_url, started
            )
            status = await _terminal(client, run["status_url"])
            assert len(provider_twin.search_requests) == 1
            if mode in {"slow", "timeout", "restart"}:
                # Both the answer and its saved terminal state arrive while the
                # fixture still holds the late HTTP body.
                assert not provider_twin.capture_finished.is_set()
                provider_twin.capture_release.set()
                assert await asyncio.to_thread(provider_twin.capture_finished.wait, 2)

            captured = {"all_good": 5, "all_blocked": 0, "search_lost": 0}.get(mode, 4)
            unconfirmed = int(
                mode in {"slow", "restart", "transport", "timeout", "model_lost"}
            )
            expected_urls = [url for url, _ in CAPTURE_INCIDENT_SOURCES[:captured]]
            browser = mode in {"slow", "restart", "transport", "model_lost"}
            capture_count = 0 if mode == "search_lost" else 5 + int(browser)
            model_count = int(mode not in {"all_blocked", "search_lost"})
            dispatches = (
                len(provider_twin.search_requests),
                len(provider_twin.capture_requests),
                len(provider_twin.model_requests),
            )
            assert dispatches == (1, capture_count, model_count)
            fifth_url, fifth_text = CAPTURE_INCIDENT_SOURCES[-1]
            assert [
                row["url"]
                for row in provider_twin.capture_requests
                if row.get("force_browser")
            ] == ([fifth_url] if browser else [])
            if model_count:
                model_input = "\n".join(
                    message["content"]
                    for message in provider_twin.model_requests[0]["messages"]
                )
                assert re.findall(
                    r"^\[(\d+)\] Source: (\S+)$", model_input, re.MULTILINE
                ) == [(str(i), url) for i, url in enumerate(expected_urls, 1)]
                for _, evidence in CAPTURE_INCIDENT_SOURCES[:captured]:
                    assert evidence in model_input
                if unconfirmed:
                    assert (
                        fifth_url not in model_input and fifth_text not in model_input
                    )

            durable = json.loads(ledger.redis.get(ledger._run_key(run["run_id"])))
            if unconfirmed:
                operations = durable["operations"]
                tier = "browser" if browser else "lightweight"
                missing = f"ask:scrape:{hashlib.sha256(fifth_url.encode()).hexdigest()}:{tier}"
                assert operations[missing]["state"] == "dispatch_intent"
                assert durable["capture_exclusions"][missing] == {
                    "input_digest": operations[missing]["input_digest"],
                    "reason": "unconfirmed",
                }
                assert ledger.has_pending_dispatch(run["run_id"])
            if mode in {"search_lost", "model_lost"}:
                assert status["state"] == "failed" and status["result"] is None, status
                assert status["error"] == {
                    "code": "outcome_unknown",
                    "retryable": False,
                    "operation": mode.removesuffix("_lost"),
                }
                assert ledger.has_pending_dispatch(
                    run["run_id"], exclude_ask_captures=True
                )
                assert first_answer is None
            else:
                assert status["state"] == "completed", status
                assert first_answer is not None
                record_property("first_usable_answer_ms", round(first_answer * 1000))
                workspace = (await client.get(workspace_url)).json()
                saved = workspace["presentation"]
                acquisition = saved["evidence_coverage"]["acquisition"]
                assert acquisition == {
                    "candidates": 5,
                    "captured": captured,
                    "unconfirmed": unconfirmed,
                    "skipped": 0,
                }
                answers = [
                    frame["presentation"]
                    for name, frame in frames
                    if name in {"answer", "saved"}
                ]
                assert answers and all(
                    item["evidence_coverage"]["acquisition"] == acquisition
                    for item in answers
                )
                assert [item["url"] for item in saved["sources"]] == expected_urls
                if captured:
                    rank = 5 if mode == "all_good" else 1
                    assert saved["answer_markdown"].endswith(f"[{rank}]")
                    assert [item["url"] for item in saved["citations"]] == [
                        expected_urls[rank - 1]
                    ]
                else:
                    assert (
                        saved["verification"] == "insufficient_evidence"
                        and saved["citations"] == []
                    )
                if unconfirmed:
                    assert not ledger.has_pending_dispatch(
                        run["run_id"], exclude_ask_captures=True
                    )
                    assert (
                        fifth_url not in saved["copy_markdown"]
                        and fifth_text not in saved["copy_markdown"]
                    )
                    if mode != "restart":
                        await _assert_ask_incident_archive(client, run, saved, foreign)
                for source, (_, expected_body) in zip(
                    saved["sources"], CAPTURE_INCIDENT_SOURCES[:captured], strict=True
                ):
                    retained = await client.get(
                        research_url + "/evidence/" + source["snapshot_id"]
                    )
                    assert (
                        retained.status_code == 200
                        and retained.json()["body"] == expected_body
                    )
                assert (
                    await client.get(workspace_url, headers=foreign)
                ).status_code == 404

            retry = await client.post(root + "/runs", json=payload, headers=header)
            assert retry.json()["run_id"] == run["run_id"]
            experimental._RUNS.clear()
            fresh_app = make_app()
            fresh_app.state.portal_presentation_ready = True
            apps.append(fresh_app)
            async with (
                local_http_api(fresh_app) as fresh_url,
                httpx.AsyncClient(base_url=fresh_url, headers=owner) as fresh,
            ):
                if mode in {"search_lost", "model_lost"}:
                    assert (await fresh.get(run["status_url"])).json()["error"][
                        "code"
                    ] == "outcome_unknown"
                else:
                    ledger.redis.delete(ledger._run_key(run["run_id"]))
                    replay = await fresh.get(workspace_url)
                    assert (
                        replay.status_code == 200
                        and replay.json()["presentation"] == saved
                    )
            assert dispatches == (
                len(provider_twin.search_requests),
                len(provider_twin.capture_requests),
                len(provider_twin.model_requests),
            )
        finally:
            provider_twin.capture_release.set()
            await client.delete(research_url)
            await experimental.stop_research_runs(app)
