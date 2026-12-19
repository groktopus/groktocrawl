"""Known and ambiguous outcomes from the no-retry adapter wire calls."""

import json

import httpx
import pytest
from agent.exceptions import UpstreamError
from agent.llm import LLMClient, RecordedLLMOptions
from agent.scraper_client import ScraperClient
from agent.searxng_client import SearXNGClient

pytestmark = pytest.mark.asyncio


async def _replace_transport(client, handler):
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_recorded_model_uses_the_admitted_token_parameter_and_thinking_modes(
    monkeypatch,
):
    monkeypatch.setenv("LLM_TOKEN_PARAMETER", "max_tokens")
    client = LLMClient(
        "http://fixture.test/v1",
        "",
        "admitted-model",
        recorded=RecordedLLMOptions({"max_completion_tokens": 77}, 30, True, True),
    )
    observed = []

    def respond(request):
        body = json.loads(request.content)
        observed.append(body)
        if body.get("stream"):
            return httpx.Response(
                200,
                text='data: {"choices":[{"delta":{"content":"accepted [1]"}}]}\n\ndata: [DONE]\n\n',
                headers={"Content-Type": "text/event-stream"},
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": "recorded context note"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    await _replace_transport(client, respond)
    try:
        events = [
            event
            async for event in client.generate_stream("evidence", "question", "context")
        ]
        completed = await client.generate_with_provenance(
            "evidence", "question", "context"
        )
    finally:
        await client.close()
    assert events[-1] == {"type": "done", "full_content": "accepted [1]"}
    assert completed.content == "recorded context note"
    assert len(observed) == 2
    for body in observed:
        assert body["model"] == "admitted-model"
        assert body["max_completion_tokens"] == 77
        assert "max_tokens" not in body
        assert body["enable_thinking"] is True
        assert body["chat_template_kwargs"] == {"enable_thinking": False}


async def test_confirmed_search_failure_is_distinct_from_transport_loss():
    client = SearXNGClient("http://fixture.test")
    await _replace_transport(client, lambda _request: httpx.Response(503))
    try:
        with pytest.raises(UpstreamError):
            await client.search("query", require_receipt=True)
    finally:
        await client.close()


@pytest.mark.parametrize(
    "adapter", ["search", "capture", "model-stream", "model-complete"]
)
async def test_confirming_adapters_propagate_transport_loss(adapter):
    def drop(request):
        raise httpx.ReadTimeout("fixture acknowledgement missing", request=request)

    if adapter == "search":
        client = SearXNGClient("http://fixture.test")
    elif adapter == "capture":
        client = ScraperClient("http://fixture.test")
    else:
        client = LLMClient(
            "http://fixture.test",
            "",
            "admitted-model",
            recorded=RecordedLLMOptions({"max_tokens": 77}, 30, False, False),
        )
    await _replace_transport(client, drop)
    try:
        with pytest.raises(httpx.ReadTimeout):
            if adapter == "search":
                await client.search("query", require_receipt=True)
            elif adapter == "capture":
                await client.scrape("https://fixture.test/", require_receipt=True)
            elif adapter == "model-stream":
                async for _event in client.generate_stream("evidence", "question"):
                    pytest.fail("lost acknowledgement must not become a model event")
            else:
                await client.generate_with_provenance("evidence", "question")
    finally:
        await client.close()
