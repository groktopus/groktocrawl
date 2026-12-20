"""Server-owned, single-dispatch adapters for the durable Ask worker."""

from __future__ import annotations

import hashlib
import json
from contextlib import aclosing
from typing import Any

from common.portal_transport import portal_trust

from ..exceptions import ProviderOutputError, RetryableRateLimitError, UpstreamError
from ..llm import LLMClient, RecordedLLMOptions
from ..scraper_client import ScraperClient
from ..searxng_client import SearXNGClient
from ..settings import load_settings
from .durable_research import DurableRun, OutcomeUnknownError
from .quick_ask import QuickAskAdapters, QuickAskRecorder, run_quick_ask
from .source_scope import SourceScope


def endpoint_identity(app: Any) -> str:
    """Pin server-owned provider locations without retaining transport URLs."""

    values = [
        getattr(app.state, "searxng_url", None) or app.state.searxng_client.base_url,
        app.state.scraper_url,
        app.state.llm_base_url,
    ]
    return hashlib.sha256(
        json.dumps(values, separators=(",", ":")).encode()
    ).hexdigest()


def ask_transport_settings() -> dict[str, Any]:
    settings = load_settings()
    return {
        "timeout": settings.llm_call_timeout,
        "enable_thinking": settings.llm_enable_thinking,
        "disable_template_thinking": settings.llm_llama_cpp_disable_thinking,
    }


def verify_portal_endpoints(admitted: DurableRun, app: Any) -> None:
    if admitted.payload.get("portal_endpoints") != endpoint_identity(app):
        raise ValueError("admitted portal research endpoints have changed")


async def execute_ask(
    admitted: DurableRun,
    app: Any,
    recorder: QuickAskRecorder,
    progress,
    *,
    sources_ready=None,
) -> dict[str, Any]:
    verify_portal_endpoints(admitted, app)
    payload = admitted.payload
    searxng = SearXNGClient(
        getattr(app.state, "searxng_url", None) or app.state.searxng_client.base_url,
        max_searches=1,
        tls_context=portal_trust(trust_env=True),
    )
    scraper = ScraperClient(
        app.state.scraper_url, tls_context=portal_trust(trust_env=True)
    )
    llm = LLMClient(
        base_url=app.state.llm_base_url,
        api_key=app.state.llm_api_key,
        model=payload["model"],
        recorded_tls_context=portal_trust(trust_env=False),
        recorded=RecordedLLMOptions(
            token_params=payload["token_params"], **payload["ask_transport"]
        ),
    )

    async def search(query: str, limit: int) -> dict:
        try:
            rows, _health = await searxng.search(
                query, limit=limit, raise_on_rate_limit=True, require_receipt=True
            )
        except RetryableRateLimitError as exc:
            return {
                "error_code": "RATE_LIMITED",
                "retry_after_seconds": exc.retry_after_seconds,
            }
        except UpstreamError:
            return {"error_code": "SEARCH_PROVIDER_UNAVAILABLE"}
        return {"rows": rows}

    async def acquire(url: str, force_browser: bool) -> dict:
        # Enforce the existing tier timeouts without classifying a missing
        # acknowledgement as a known failed result.
        import asyncio

        async with asyncio.timeout(45 if force_browser else 20):
            return await scraper.scrape(
                url,
                force_browser=force_browser,
                lightweight_only=not force_browser,
                include_error_details=False,
                require_receipt=True,
            )

    async def complete(
        model: str,
        system_prompt: str,
        user_prompt: str,
        context: str | None,
        stream: bool,
    ) -> dict:
        if model != llm.model:
            raise ValueError("Ask dispatcher received an unadmitted model")
        if not stream:
            try:
                reply = await llm.generate_with_provenance(
                    system_prompt, user_prompt, context, stage="answer"
                )
            except RetryableRateLimitError as exc:
                return {
                    "error": {
                        "error_code": exc.error_code,
                        "classification": "retryable",
                        "content": exc.detail,
                        "retry_after_seconds": exc.retry_after_seconds,
                    }
                }
            except ProviderOutputError as exc:
                return {
                    "error": {
                        "error_code": exc.error_code,
                        "classification": "non_retryable",
                        "content": exc.detail,
                    }
                }
            return {"content": reply.content}
        pieces = []
        received = None
        async with aclosing(
            llm.generate_stream(system_prompt, user_prompt, context, stage="answer")
        ) as events:
            async for event in events:
                if event["type"] == "error":
                    if (
                        event.get("classification") == "malformed"
                        or event.get("error_code") == "LLM_STREAM_INCOMPLETE"
                    ):
                        raise OutcomeUnknownError("Ask provider stream was incomplete")
                    return {
                        "error": {
                            **{
                                key: event[key]
                                for key in (
                                    "error_code",
                                    "classification",
                                    "retry_after_seconds",
                                )
                                if key in event
                            },
                            "content": "Answer provider did not return usable content",
                        }
                    }
                if event["type"] == "token":
                    pieces.append(event["content"])
                if event["type"] == "done":
                    received = event["full_content"]
        if not isinstance(received, str) or received != "".join(pieces):
            raise OutcomeUnknownError("Ask provider stream was incomplete")
        return {"content": received}

    try:
        return await run_quick_ask(
            payload["objective"],
            model=payload["model"],
            policy_version=payload["policy_version"],
            source_scope=SourceScope.model_validate(payload.get("source_scope") or {}),
            recorder=recorder,
            adapters=QuickAskAdapters(search, acquire, complete),
            progress=progress,
            sources_ready=sources_ready,
        )
    finally:
        await llm.close()
        await scraper.close()
        await searxng.close()
