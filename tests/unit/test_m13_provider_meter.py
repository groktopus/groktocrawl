import json
import stat
from pathlib import Path

import httpx
import pytest

from scripts.run_m13_deep_pair import write_receipt
from scripts.run_m13_provider_meter import create_meter, summarize

METER_AUTH = {"Authorization": "Bearer disposable-test"}
UPSTREAM_AUTH = "Bearer upstream-test"
COMPLETION = {
    "model": "fixture",
    "messages": [{"role": "user", "content": "private-fixture-prompt"}],
}


@pytest.mark.asyncio
async def test_meter_forwards_only_admitted_model_and_preserves_provider_cost(tmp_path):
    ledger = tmp_path / "billing"
    ledger.mkdir(mode=0o700)
    received = []

    def response(request):
        assert request.url == "https://fixture.test/v1/chat/completions"
        assert request.headers["Authorization"] == UPSTREAM_AUTH
        received.append(json.loads(request.content))
        amount = "0.00007520999999999999" if len(received) == 1 else "0"
        return httpx.Response(
            200,
            headers={
                "x-litellm-call-id": str(len(received)),
                "x-litellm-response-cost": amount,
            },
            json={
                "model": "fixture",
                "choices": [{"message": {"content": "private-fixture-reply"}}],
                "usage": {"prompt_tokens": 17, "completion_tokens": 2},
            },
        )

    transport = httpx.MockTransport(response)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="https://fixture.test/v1/",
        headers={"Authorization": UPSTREAM_AUTH},
    ) as upstream:
        app = create_meter(
            upstream, ledger, "disposable-test", frozenset({"fixture"}), 2
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://meter"
        ) as caller:
            assert (
                await caller.post("/v1/chat/completions", json=COMPLETION)
            ).status_code == 401
            for bad in (COMPLETION | {"stream": True}, COMPLETION | {"model": "other"}):
                assert (
                    await caller.post(
                        "/v1/chat/completions", headers=METER_AUTH, json=bad
                    )
                ).status_code == 422
            for _ in range(2):
                result = await caller.post(
                    "/v1/chat/completions", headers=METER_AUTH, json=COMPLETION
                )
                assert result.is_success
                assert (
                    result.json()["choices"][0]["message"]["content"]
                    == "private-fixture-reply"
                )
            assert (
                await caller.post(
                    "/v1/chat/completions", headers=METER_AUTH, json=COMPLETION
                )
            ).status_code == 429

    assert received == [COMPLETION, COMPLETION]
    assert summarize(ledger) == {
        "attempted_calls": 2,
        "reconciled_calls": 2,
        "provider_cost_microusd": 75,
    }
    for file in ledger.iterdir():
        data = file.read_text()
        assert "private-fixture" not in data
        assert "upstream-test" not in data
        assert "disposable-test" not in data
        assert stat.S_IMODE(file.stat().st_mode) == 0o600


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["timeout", "missing_cost", "malformed_cost"])
async def test_meter_retains_unresolved_paid_attempts_without_guessing(
    tmp_path, missing
):
    ledger = tmp_path / "pending"
    ledger.mkdir(mode=0o700)

    def response(request):
        if missing == "timeout":
            raise httpx.ReadTimeout("the result may have been charged", request=request)
        headers = {"x-litellm-call-id": "pending"}
        if missing == "malformed_cost":
            headers["x-litellm-response-cost"] = "NaN"
        return httpx.Response(429, headers=headers, json={"error": "retry later"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(response), base_url="https://fixture.test/v1/"
    ) as upstream:
        app = create_meter(
            upstream, ledger, "disposable-test", frozenset({"fixture"}), 1
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://meter"
        ) as caller:
            result = await caller.post(
                "/v1/chat/completions", headers=METER_AUTH, json=COMPLETION
            )
    assert result.status_code == (502 if missing == "timeout" else 429)
    assert summarize(ledger) == {
        "attempted_calls": 1,
        "reconciled_calls": 0,
        "provider_cost_microusd": None,
    }


def test_meter_summary_refuses_interrupted_and_duplicate_billable_receipts(
    tmp_path: Path,
):
    ledger = tmp_path / "duplicate"
    ledger.mkdir(mode=0o700)
    write_receipt(ledger / "a.intent.json", {"model": "fixture"})
    write_receipt(ledger / "b.intent.json", {"model": "fixture"})
    row = {"provider_call_id": "same", "provider_reported_cost_usd": "0.01"}
    write_receipt(ledger / "a.json", row)
    assert summarize(ledger) == {
        "attempted_calls": 2,
        "reconciled_calls": 1,
        "provider_cost_microusd": None,
    }
    write_receipt(ledger / "b.json", row)
    assert summarize(ledger) == {
        "attempted_calls": 2,
        "reconciled_calls": 1,
        "provider_cost_microusd": None,
    }
