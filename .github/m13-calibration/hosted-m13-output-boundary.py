"""Exercise the real output adapter, memory and public routes with fixture inputs."""

import asyncio
from contextlib import contextmanager
import hashlib
import hmac
import io
import json
import logging
import os
from datetime import datetime
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from agent import webhook, worker
from agent.app import app
from agent.experimental.source_scope import SourceScope
from agent.job_execution import JobExecutionCoordinator
from agent.models import AgentRequest
from agent.research.claim_challenge import ChallengeBudget
from agent.research.claim_shadow import ShadowJob, run_shadow_challenge
from agent.research.claim_shadow_store import read_shadow_receipt, write_shadow_receipt
from agent.research_memory import EMBED_DIM
from agent.routes.agent import fingerprint_from_agent_request
from hosted_m13_fixture import (
    check_url,
    fixture,
    marker,
    preliminary,
    requests_by_arm,
    ThreadingHTTPServer,
)
from scripts.run_m13_claim_shadow import open_shadow_adapters

QUESTION = "Is the synthetic Aurora library release generally available?"
SCOPE = "m13-disposable-output-qualification"
CALLBACK = "https://webhook.example.test/research"
CALLBACK_FIXTURE = "http://127.0.0.1:8085/research"
CALLBACK_SIGNING_KEY = "fixture-only-m13-signing-key"


def assert_clean(payload, surface):
    assert marker not in payload and check_url not in payload, surface


@contextmanager
def fixture_receiver():
    captured = {"control": [], "shadow": []}
    callbacks = []

    class Receiver(fixture("fixture")):
        def do_POST(self):
            if self.path == "/research":
                body = self.rfile.read(int(self.headers["content-length"]))
                callbacks.append((body, self.headers.get("X-Webhook-Signature")))
                self.send_response(204)
                self.end_headers()
                return
            if self.path not in {"/embed", "/control/documents/texts", "/shadow/documents/texts"}:
                return super().do_POST()
            raw = self.rfile.read(int(self.headers["content-length"]))
            if self.path == "/embed":
                self.send_json({"embeddings": [[1.0] + [0.0] * (EMBED_DIM - 1)]})
                return
            captured[self.path.split("/")[1]].append(raw.decode())
            self.send_json({"status": "success", "track_id": "synthetic"})

    server = ThreadingHTTPServer(("127.0.0.1", 8085), Receiver)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield captured, callbacks
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


async def submit(api, body, *, headers=None):
    created = await api.post("/v2/agent", json=body, headers=headers)
    created.raise_for_status()
    assert_clean(created.text, "create")
    job_id = created.json()["id"]
    async with asyncio.timeout(20):
        while True:
            polled = await api.get(f"/v2/agent/{job_id}")
            polled.raise_for_status()
            assert_clean(polled.text, "poll")
            payload = polled.json()
            if payload["status"] == "completed":
                return payload["data"]
            assert payload["status"] == "processing", payload["status"]
            await asyncio.sleep(0.05)


async def drain_configured_outputs():
    output = app.state.output_service
    async with httpx.AsyncClient(trust_env=False) as client:
        for destination in output.destinations.values():
            while await output.drain_one(client, destination):
                pass


def comparable_exports(messages):
    documents = {}
    for raw in messages:
        assert_clean(raw, "HTTP export")
        payload = json.loads(raw)
        assert set(payload) == {"texts", "file_sources"}
        filename, = payload["file_sources"]
        text, = payload["texts"]
        assert preliminary in text
        metadata, body = text.split("\n\n", 1)
        if filename.startswith("groktocrawl-source-"):
            kind = "source"
            stable_lines = []
            capture_dates = []
            for line in metadata.splitlines():
                if line.startswith("Captured: "):
                    capture_dates.append(datetime.fromisoformat(line.removeprefix("Captured: ")))
                else:
                    stable_lines.append(line)
            assert len(capture_dates) == 1
            comparable = (filename, tuple(stable_lines), body)
        else:
            kind = "synthesis"
            assert filename.startswith("groktocrawl-synthesis-")
            run, published = metadata.splitlines()
            assert run.startswith("Run: ") and published.startswith("Published: ")
            datetime.fromisoformat(published.removeprefix("Published: "))
            comparable = (body,)
        assert kind not in documents
        documents[kind] = comparable
    assert set(documents) == {"source", "synthesis"}
    return documents


async def defer_inline_delivery(*args, **kwargs):
    """Leave fixture callback deliveries for one explicit drain of the real outbox."""


async def drain_fixture_callbacks(store, expected, callbacks):
    def validate_destination(url):
        assert url == CALLBACK

    async def forward_fixture(request):
        assert str(request.url) == CALLBACK
        async with httpx.AsyncClient(trust_env=False) as receiver:
            return await receiver.post(CALLBACK_FIXTURE, content=request.content,
                                       headers=request.headers)

    def callback_client(**config):
        assert config["follow_redirects"] is False
        return httpx.AsyncClient(transport=httpx.MockTransport(forward_fixture), **config)

    with patch.object(webhook, "validate_outbound_webhook_url", validate_destination), \
         patch.object(webhook, "httpx", SimpleNamespace(AsyncClient=callback_client)):
        assert await webhook.replay_pending_webhooks(store) == len(expected)
        assert await webhook.replay_pending_webhooks(store) == 0

    assert len(callbacks) == len(expected)
    delivered = {}
    for body, signature in callbacks:
        assert_clean(body.decode(), "accepted HTTP callback")
        expected_signature = hmac.new(CALLBACK_SIGNING_KEY.encode(), body, hashlib.sha256).hexdigest()
        assert signature == "sha256=" + expected_signature
        payload = json.loads(body)
        assert payload["success"] is True and payload["type"] == "completed"
        event_id = payload["webhookId"]
        assert event_id not in delivered
        delivered[event_id] = body.decode()
    assert delivered == {item["webhookId"]: item["body"] for item in expected}


async def qualify(captured, callbacks, logs):
    app.state.job_executor = JobExecutionCoordinator(app.state.job_store, app.state.task_tracker, app)
    ordinary = worker.run_research
    receipt_dir = Path("/proof/receipts")
    receipt_dir.mkdir(mode=0o700)
    calls = 0

    async def observe(snapshot):
        nonlocal calls
        calls += 1
        job = ShadowJob(
            objective=QUESTION, scope_id=SCOPE, research_id="output-fixture",
            policy_version="synthetic-output-1", source_scope=SourceScope(),
            baseline_captures=snapshot.captures, arm="targeted_followup",
            budget=ChallengeBudget(search_queries=1, fetch_attempts=1, scrape_credits=1,
                                   model_attempts=2, elapsed_ms=6000),
        )
        async with open_shadow_adapters() as adapters:
            result = await run_shadow_challenge(job, adapters)
        write_shadow_receipt(receipt_dir, job, result)

    async def shadowed(**kwargs):
        return await ordinary(**kwargs, first_pass_observer=observe)

    default = {
        "prompt": QUESTION, "search_type": "deep", "max_credits": 4,
        "webhook": {"url": CALLBACK},
    }
    auth = {"Authorization": f"Bearer {os.environ['API_KEY']}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://agent", headers=auth) as api:
        baseline = await submit(api, {**default, "force_fresh": True})
        assert calls == 0
        assert all(url != check_url for stage, url in requests_by_arm["fixture"]
                   if stage in {"search", "scrape"})
        worker.run_research = shadowed
        try:
            # The force-fresh baseline has a distinct compatibility fingerprint.
            # Populate the default fingerprint with the cold shadow-observed job.
            shadowed_report = await submit(api, default, headers={
                "X-GroktoCrawl-Output-Destinations": "shadow",
                "X-GroktoCrawl-Output-Key": os.environ["GROKTOCRAWL_OUTPUT_OPERATOR_KEY"],
            })
            assert not shadowed_report.get("from_cache")
        finally:
            worker.run_research = ordinary
        assert not any(captured.values())
        await drain_configured_outputs()
        assert comparable_exports(captured["control"]) == comparable_exports(captured["shadow"])
        fresh_export_counts = {arm: len(payloads) for arm, payloads in captured.items()}
        # Qdrant acknowledges the write before the vector is necessarily searchable.
        fingerprint = fingerprint_from_agent_request(AgentRequest.model_validate(default))
        async with asyncio.timeout(10):
            while not (await app.state.research_memory.query(
                QUESTION, fingerprint=fingerprint,
            ))["hit"]:
                await asyncio.sleep(0.1)
        replay = await submit(api, default)
        stream = await api.post("/v2/agent", json={**default, "stream": True})
        stream.raise_for_status()
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert '"type":"done"' in stream.text.replace(" ", "")
        assert preliminary in stream.text
        assert_clean(stream.text, "public replay events")
        metrics = await api.get("/metrics")
        metrics.raise_for_status()
        assert "# EOF" in metrics.text and "# TYPE" in metrics.text
        assert_clean(metrics.text, "OpenMetrics")
    assert calls == 1, calls
    assert replay["from_cache"] is True
    assert baseline["result"] == shadowed_report["result"] == replay["result"]
    assert baseline["sources"] == shadowed_report["sources"]

    records = app.state.job_store.list_pending_webhooks()
    assert len(records) == 3
    assert all(preliminary in item["body"] for item in records)
    for item in records:
        assert_clean(item["body"], "terminal callback envelope")
    await drain_fixture_callbacks(app.state.job_store, records, callbacks)

    memory_ids = app.state.redis.smembers("memory:index")
    assert len(memory_ids) == 2, len(memory_ids)
    for memory_id in memory_ids:
        raw = app.state.redis.get(f"memory:{memory_id}:data")
        assert preliminary in raw
        assert_clean(raw, "persisted memory")

    await drain_configured_outputs()
    for payloads in captured.values():
        for raw in payloads:
            assert_clean(raw, "HTTP replay export")

    receipt = read_shadow_receipt(receipt_dir, scope_id=SCOPE,
                                  research_id="output-fixture", arm="targeted_followup")
    assert receipt.result.outcome == "complete"
    finding = receipt.result.assessments[0].finding
    assert finding.disposition == "contradicted"
    assert any(marker in passage.quote for passage in finding.passages)
    assert (receipt_dir.stat().st_mode & 0o777) == 0o700
    log_text = logs.getvalue()
    assert "request_id" in log_text
    assert_clean(log_text, "request-correlated application logs")
    return {
        "schema_version": "m13-shadow-output-qualification/1",
        "revision": os.environ["CANDIDATE_REVISION"],
        "baseline_and_shadow_reports_equal": True,
        "persisted_memory_records": len(memory_ids),
        "stream_events_on_cache_replay": True,
        "checked_callback_envelopes": len(records),
        "equivalent_fresh_http_exports": True,
        "fresh_http_exports_by_arm": fresh_export_counts,
        "accepted_http_export_payloads": sum(map(len, captured.values())),
        "request_correlated_logs_and_metrics_clean": True,
        "accessible_shadow_receipt_with_expected_marker": True,
        "dispatcher_sent_callbacks": True,
        "signed_http_callbacks": len(callbacks),
        "callback_fixture_used_test_destination_validation": True,
        "external_trace_exporter_exercised": False,
        "held_out_cases": 0,
        "paid_calls": 0,
    }


logs = io.StringIO()
handler = logging.StreamHandler(logs)
root = logging.getLogger()
handler.setFormatter(root.handlers[0].formatter)
root.addHandler(handler)
with fixture_receiver() as (captured, callbacks), \
     patch.object(worker, "deliver_webhook", defer_inline_delivery), \
     patch.object(webhook, "_webhook_settings", SimpleNamespace(webhook_secret=CALLBACK_SIGNING_KEY)):
    evidence = asyncio.run(qualify(captured, callbacks, logs))
Path("/proof/m13-shadow-output-calibration.json").write_text(json.dumps(evidence) + "\n")
