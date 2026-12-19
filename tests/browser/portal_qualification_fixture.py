"""Replay frozen answer-eval data at the provider boundary for paired measurements."""

import json
from collections import Counter
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request, Response

from evals.answer_evals import routing

MODEL = "acceptance-local-model"


def require_loopback_store(redis_url: str, postgres_dsn: str) -> None:
    """The probe runs the normal startup migrations on a disposable database."""
    allowed = {"localhost", "127.0.0.1", "::1"}
    valkey = urlsplit(redis_url)
    postgres = urlsplit(postgres_dsn)
    if (
        valkey.scheme != "redis"
        or valkey.hostname not in allowed
        or postgres.scheme not in {"postgresql", "postgres"}
        or postgres.hostname not in allowed
        or postgres.path != "/portal_fixture"
    ):
        raise ValueError(
            "qualification requires loopback stores and portal_fixture PostgreSQL"
        )


def _source_claim(case: dict, supplied: list[dict]) -> dict:
    contradiction = case["expected"]["abstain_qualifier"] == "contradictory"
    needles = (
        ("Pro: $10", "Pro: $99")
        if contradiction
        else (case["expected"]["citations"][0]["evidence_span"],)
    )
    evidence = [
        next(
            {
                "source_index": index,
                "start_line": row["line"],
                "end_line": row["line"],
            }
            for index, source in enumerate(supplied, 1)
            for row in source["lines"]
            if needle in row["text"]
        )
        for needle in needles
    ]
    positions = list(range(1, len(evidence) + 1))
    text = (
        "The evidence is contradictory. The Pro plan costs $10 in one captured source "
        "and $99 in the other. I cannot give a confident price."
        if contradiction
        else case["expected"]["required_claims"][0] + " per month."
    )
    scope = {
        "qualifiers": ["Limited to the captured fixtures"],
        "temporal_scope": "historical",
    }
    claims = [
        {
            "text": text,
            **scope,
            "supported_by": positions,
            "contradicted_by": [],
        }
    ]
    conflicts = []
    if contradiction:
        # The evidence-backed observation of a disagreement is publishable.
        # Neither proposed price is established across the captured sources.
        claims.extend(
            {
                "text": f"The captured prices agree that the Pro plan costs ${price}.",
                **scope,
                "supported_by": [support],
                "contradicted_by": [conflict],
            }
            for price, support, conflict in ((10, 1, 2), (99, 2, 1))
        )
        conflicts.append(
            {
                "claim_indices": [2, 3],
                "evidence_indices": positions,
                "reason": "The pinned sources give two different prices.",
            }
        )
    return {
        "schema_version": "research-construction/4",
        "evidence": evidence,
        "claims": claims,
        "answer_claim_index": 1,
        "answer_status": "unresolved" if contradiction else "answered",
        "conflicts": conflicts,
    }


def _review_outcome(check: dict) -> str:
    contested = check.get("subject_id") in {"claim-2", "claim-3"}
    if check["check_type"] == "assessment":
        return "contested" if contested else "supported"
    if check["check_type"] == "semantic_support" and contested:
        return "fail"
    return "pass"


def _native_reply(prompt: str, case: dict) -> dict | None:
    try:
        request = json.loads(prompt)
    except json.JSONDecodeError:
        return None
    if not isinstance(request, dict):
        return None
    if request.get("planning"):
        objective = case["query"]
        return {
            "reasoning": "Use the same fixture evidence across profiles",
            "research_strategy": "deep",
            "focused_queries": [
                objective,
                objective + " supporting sources",
                objective + " conflicting sources",
            ],
        }
    if {"objective", "sources", "schema"} <= request.keys():
        return _source_claim(case, request["sources"])
    if "checks" in request:
        return {
            "schema_version": "model-review-batch/1",
            "decisions": [
                {
                    "check_index": check["check_index"],
                    "outcome": _review_outcome(check),
                    "reason": "Deterministic fixture review of the declared source spans.",
                }
                for check in request["checks"]
            ],
        }
    if {"input_digest", "check_type"} <= request.keys():
        return {
            "schema_version": "model-review-decision/1",
            "input_digest": request["input_digest"],
            "outcome": _review_outcome(request),
            "reason": "Deterministic fixture review of the declared source spans.",
        }
    return None


class PairedProviderTwin:
    """One loopback listener. A selected case resets its counters and twins."""

    def __init__(self):
        self.app = FastAPI()
        self.app.get("/search")(self.search)
        self.app.post("/scrape")(self.scrape)
        self.app.post("/chat/completions")(self.complete)
        self.calls: Counter[str] = Counter()

    def select(self, case: dict) -> None:
        self.case = case
        self.runtime = routing.build_runtime(case, uuid4().hex)
        if self.runtime.llm_scenario in {"contradictory-evidence", "grounded-answer"}:
            self.runtime.llm_scenario = "portal-" + self.runtime.llm_scenario
        self.calls.clear()

    @staticmethod
    async def _route(app, method: str, path: str, **kwargs) -> Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture.invalid"
        ) as client:
            response = await client.request(method, path, **kwargs)
        return Response(
            content=response.content,
            status_code=response.status_code,
            media_type=response.headers.get("content-type", "application/json"),
        )

    async def search(self, request: Request) -> Response:
        self.calls["search"] += 1
        params = dict(request.query_params)
        params["scenario"] = self.runtime.search_scenario
        return await self._route(
            self.runtime.search_app, "GET", "/search", params=params
        )

    async def scrape(self, request: Request) -> Response:
        body = await request.json()
        self.calls["browser_scrape" if body.get("force_browser") else "scrape"] += 1
        return await self._route(self.runtime.scraper_app, "POST", "/scrape", json=body)

    async def complete(self, request: Request) -> Response:
        body = await request.json()
        prompt = body["messages"][-1]["content"]
        self.calls["model_readiness" if prompt == "ping" else "model"] += 1
        native = _native_reply(prompt, self.case)
        if native is not None:
            return Response(
                json.dumps(
                    {
                        "model": MODEL,
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"content": json.dumps(native)},
                            }
                        ],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                    }
                ),
                media_type="application/json",
            )
        return await self._route(
            self.runtime.llm_app,
            "POST",
            f"/v1/scenarios/{self.runtime.llm_scenario}/chat/completions",
            json=body,
            params={"run_id": self.runtime.run_id},
        )
