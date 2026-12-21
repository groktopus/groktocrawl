"""Bounded OpenAI-compatible transport for experimental model review."""

import hashlib
import json

import httpx

from .model_failure import ModelOutputLimitError
from .model_review import ModelReply, ModelReviewAdapter, ReviewRequest


class ReviewTransport:
    """Server-configured endpoint/key; no redirects, retries or logged response bodies."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        api_key: str,
        token_parameter: str = "max_tokens",
        token_budget: int | None = None,
        timeout: float = 90,
    ) -> None:
        url = httpx.URL(base_url)
        if (
            url.scheme not in {"https", "http"}
            or not url.host
            or url.username
            or url.password
            or url.fragment
        ):
            raise ValueError("invalid configured model endpoint")
        self._url = str(url.copy_with(path=url.path.rstrip("/") + "/chat/completions"))
        self._client = client
        self._key = api_key
        if token_parameter not in {"max_tokens", "max_completion_tokens"}:
            raise ValueError("invalid configured token budget parameter")
        if token_budget is not None and (
            type(token_budget) is not int or token_budget <= 0
        ):
            raise ValueError("invalid configured token budget")
        self._token_parameter = token_parameter
        self._token_budget = token_budget
        self._timeout = timeout

    async def __call__(self, request: ReviewRequest) -> ModelReply:
        payload = {
            "model": request.requested_model,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.payload.decode("utf-8")},
            ],
            "stream": False,
            self._token_parameter: min(request.max_output_tokens, self._token_budget)
            if self._token_budget is not None
            else request.max_output_tokens,
            "response_format": (
                {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "experimental_research_response",
                        "strict": True,
                        "schema": request.response_schema,
                    },
                }
                if request.response_schema is not None
                else {"type": "json_object"}
            ),
        }
        try:
            async with self._client.stream(
                "POST",
                self._url,
                json=payload,
                headers={"Authorization": "Bearer " + self._key} if self._key else None,
                follow_redirects=False,
                timeout=self._timeout,
            ) as response:
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > 65_536:
                        raise ValueError("model envelope too large")
                    body.extend(chunk)
            result = json.loads(body)
            choice = result["choices"][0]
            if choice["finish_reason"] == "length":
                usage = result.get("usage")
                usage = usage if isinstance(usage, dict) else {}
                raise ModelOutputLimitError(
                    http_status=response.status_code,
                    input_tokens=usage.get("prompt_tokens"),
                    output_tokens=usage.get("completion_tokens"),
                )
            message = choice["message"]
            if (
                choice["finish_reason"] != "stop"
                or message.get("refusal")
                or message.get("tool_calls")
            ):
                raise ValueError("model completion is not a final judgment")
            content, model = message["content"], result["model"]
            if not isinstance(content, str) or not isinstance(model, str) or not model:
                raise ValueError("model response missing content or identity")
            raw_digest = hashlib.sha256(content.encode()).hexdigest()
            # Some compatible gateways return one JSON code fence despite
            # json_object. Unwrap only that exact whole-response envelope; never
            # extract a favorable fragment or repair JSON/semantic fields.
            normalized = content.strip()
            if normalized.startswith("```json\n") and normalized.endswith("\n```"):
                content = normalized[len("```json\n") : -len("\n```")]
            usage = result.get("usage") or {}
            return ModelReply(
                content.encode(),
                model,
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
                raw_digest,
            )
        except ModelOutputLimitError:
            raise
        except Exception:
            raise ValueError("model transport failed") from None


def configured_model_review(
    client: httpx.AsyncClient, *, base_url: str, api_key: str, model: str = "local"
) -> ModelReviewAdapter:
    """Wire the experimental reviewer to the owner's LiteLLM alias.

    The server passes its configured endpoint/key; model selection is independent
    of the inherited production LLM_MODEL. No fallback to another alias occurs.
    """
    return ModelReviewAdapter(
        provider="configured-litellm",
        model=model,
        complete=ReviewTransport(client, base_url=base_url, api_key=api_key),
    )
