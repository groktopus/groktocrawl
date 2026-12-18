"""Exercise the scheduled gate with typed provider responses and no network."""

import json

import httpx
import pytest

from scripts import check_jev_compatibility as gate

CANDIDATE = "jev-999.0.0"


@pytest.fixture(autouse=True)
def public_hosts(monkeypatch):
    monkeypatch.setattr("agent.research.jev_filter.is_private_host", lambda url: False)


def provider(*, target=CANDIDATE, failure=None):
    sent = []

    def respond(request):
        payload = json.loads(request.content)
        requested = payload["model"]
        sent.append(requested)
        model = target if requested == gate.ALIAS else requested
        state = payload["state"]
        positive = state["passage"] in {case[1] for case in gate.CASES if case[2]}
        score = 0.95 if positive else 0.02
        if requested == CANDIDATE:
            if failure == "drop" and positive:
                score = 0.02
            if failure == "noise" and not positive:
                score = 0.95
            if failure == "wrong-model":
                model = gate.PINNED_JEV_MODEL
            if failure == "invalid-score":
                score = True
            if failure == "http":
                return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "model": model,
                "answers": {"material_contribution": {"type": "noul", "noul": score}},
            },
        )

    return httpx.MockTransport(respond), sent


async def test_tests_exact_candidate_only_after_resolving_alias():
    transport, sent = provider()
    assert await gate.check("fixture-only", transport) == CANDIDATE
    assert sent == [gate.ALIAS, *([gate.PINNED_JEV_MODEL, CANDIDATE] * len(gate.CASES))]


@pytest.mark.parametrize("target", [gate.PINNED_JEV_MODEL, "jev-0.9.0"])
async def test_same_or_older_alias_does_not_propose(target):
    transport, sent = provider(target=target)
    assert await gate.check("fixture-only", transport) is None
    assert sent == [gate.ALIAS]


@pytest.mark.parametrize(
    "failure", ["drop", "noise", "wrong-model", "invalid-score", "http"]
)
async def test_candidate_regression_or_invalid_response_blocks_proposal(failure):
    transport, _ = provider(failure=failure)
    with pytest.raises(RuntimeError, match=r"(regression|probe failed)"):
        await gate.check("fixture-only", transport)


async def test_non_version_alias_response_blocks_proposal():
    transport, _ = provider(target="jev-latest")
    with pytest.raises(RuntimeError, match="probe failed"):
        await gate.check("fixture-only", transport)
