"""OpenAI-compatible LLM client.

Works with any OpenAI-compatible API: OpenAI, Anthropic, OpenRouter,
Ollama, llama.cpp, vLLM, etc.
"""

import asyncio
import contextlib
import json
import logging
import math
import ssl
import time
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx

from common.stage_metrics import inc_counter, observe_elapsed

from .admission import AdmissionRejectedError, get_admission
from .cancel import JobCancelledError, raise_if_cancelled
from .exceptions import (
    ContextLimitError,
    OutputTruncatedError,
    ProviderFilteredOutputError,
    ProviderOutputError,
    ProviderRefusalError,
    RetryableRateLimitError,
)
from .settings import load_settings

logger = logging.getLogger(__name__)

_LLM_CALL_SECONDS = "groktocrawl_llm_call_seconds"
_LLM_CALL_SECONDS_HELP = "LLM call latency by research stage"
_LLM_CALLS_TOTAL = "groktocrawl_llm_calls_total"
_LLM_CALLS_TOTAL_HELP = "Total LLM calls by research stage and outcome"
_MAX_RETRY_AFTER_SECONDS = 60


def _is_context_limit_response(resp: httpx.Response) -> bool:
    """Recognize common OpenAI-compatible context-limit error envelopes."""
    try:
        payload = resp.json()
    except (ValueError, json.JSONDecodeError):
        return False
    return _is_context_limit_payload(payload)


def _is_context_limit_payload(payload: object) -> bool:
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return False
    identifiers = {
        str(value).casefold()
        for value in (error.get("code"), error.get("type"))
        if value
    }
    if identifiers & {
        "context_length_exceeded",
        "max_context_length_exceeded",
        "context_window_exceeded",
        "input_too_long",
    }:
        return True
    diagnostic = str(error.get("message") or "").casefold()
    return any(
        phrase in diagnostic
        for phrase in (
            "maximum context length",
            "context window",
            "input is too long",
            "too many tokens",
            "input token limit",
        )
    )


def _token_budget_params(
    *, health: bool = False, max_output_tokens: int | None = None
) -> dict[str, int]:
    """Return the configured budget under exactly the selected provider field."""
    settings = load_settings()
    if health:
        budget = settings.llm_health_token_budget
    else:
        budget_field = f"llm_{settings.llm_token_parameter}"
        budget = getattr(settings, budget_field)
        # The explicit budget for the selected field wins over the legacy X
        # alias. The alias follows the selected provider field and never adds
        # a second, unsupported token parameter to the same request.
        if (
            budget_field not in settings.model_fields_set
            and settings.llm_max_output_tokens is not None
        ):
            budget = settings.llm_max_output_tokens
        if max_output_tokens is not None:
            if type(max_output_tokens) is not int or max_output_tokens < 1:
                raise ValueError("max_output_tokens must be a positive integer")
            if max_output_tokens > budget:
                raise ValueError(
                    "max_output_tokens cannot exceed configured provider budget"
                )
            budget = max_output_tokens
    return {settings.llm_token_parameter: budget}


_SAFE_FINISH_REASONS = {
    "stop",
    "length",
    "content_filter",
    "tool_calls",
    "function_call",
}
_MAX_DIAGNOSTIC_TOKEN_COUNT = 10_000_000


def _safe_provider_diagnostics(
    *, finish_reason: object, refusal_present: bool, usage: object
) -> dict[str, Any]:
    """Keep provider failure telemetry bounded and free of prompt/output text."""
    diagnostics: dict[str, Any] = {
        "finish_reason": (
            finish_reason
            if isinstance(finish_reason, str) and finish_reason in _SAFE_FINISH_REASONS
            else "other"
        ),
        "refusal_present": bool(refusal_present),
    }
    if isinstance(usage, dict):
        for key in ("prompt_tokens", "completion_tokens"):
            value = usage.get(key)
            if (
                isinstance(value, int)
                and not isinstance(value, bool)
                and 0 <= value <= _MAX_DIAGNOSTIC_TOKEN_COUNT
            ):
                diagnostics[key] = value
    return diagnostics


def _completion_content(result: object) -> str:
    """Extract only a complete, non-refusal provider completion."""
    if not isinstance(result, dict):
        raise ProviderOutputError(detail="LLM provider returned an invalid response")
    try:
        choice = result["choices"][0]
        message = choice["message"]
        finish_reason = choice.get("finish_reason")
        refusal_present = bool(message.get("refusal"))
        diagnostics = _safe_provider_diagnostics(
            finish_reason=finish_reason,
            refusal_present=refusal_present,
            usage=result.get("usage"),
        )
        if refusal_present:
            raise ProviderRefusalError(details=diagnostics)
        if finish_reason == "length":
            raise OutputTruncatedError(details=diagnostics)
        if finish_reason == "content_filter":
            raise ProviderFilteredOutputError(details=diagnostics)
        if finish_reason != "stop":
            raise ProviderOutputError(
                detail="LLM provider returned an incomplete response",
                details=diagnostics,
            )
        content = message.get("content")
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ProviderOutputError(
            detail="LLM provider returned an invalid response"
        ) from exc
    if not isinstance(content, str) or not content.strip():
        raise ProviderOutputError(detail="LLM provider returned an invalid response")
    return content


def _parse_retry_after(value: str | None) -> float | None:
    """Parse and bound numeric upstream Retry-After metadata."""
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return max(1.0, min(seconds, _MAX_RETRY_AFTER_SECONDS))


class LLMReadiness(StrEnum):
    """A bounded probe outcome, not a guarantee about the next generation."""

    READY = "ready"
    TIMED_OUT = "timed_out"
    UNAVAILABLE = "unavailable"
    RATE_LIMITED = "rate_limited"
    REJECTED = "rejected"


@dataclass(frozen=True)
class LLMCompletion:
    """A completion and the identity reported by its provider."""

    content: str
    resolved_model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class ProviderCall:
    stage: str
    requested_model: str
    resolved_model: str | None
    input_tokens: int | None
    output_tokens: int | None
    outcome: str
    elapsed_ms: int


_provider_calls: ContextVar[list[ProviderCall] | None] = ContextVar(
    "research_provider_calls", default=None
)


@contextmanager
def collect_provider_calls() -> Iterator[list[ProviderCall]]:
    """Collect transport receipts without copying prompts or model responses."""
    calls: list[ProviderCall] = []
    token = _provider_calls.set(calls)
    try:
        yield calls
    finally:
        _provider_calls.reset(token)


@dataclass(frozen=True)
class RecordedLLMOptions:
    """Admission-pinned parameters for one exact provider dispatch."""

    token_params: dict[str, int]
    timeout: float
    enable_thinking: bool
    disable_template_thinking: bool


class LLMClient:
    """Client for any OpenAI-compatible LLM API."""

    def __init__(
        self,
        base_url: str = "https://api.openai.com/v1",
        api_key: str = "",
        model: str = "",
        admission=None,
        recorded: RecordedLLMOptions | None = None,
        *,
        recorded_tls_context: ssl.SSLContext | None = None,
    ):
        if not model:
            raise ValueError(
                "model is required — set LLM_MODEL env var or pass model= explicitly"
            )
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.context_fallback_calls = 0
        self.output_truncation_retries = 0
        self._admission = admission if admission is not None else get_admission()
        self._recorded = recorded
        self._client = (
            httpx.AsyncClient(
                timeout=recorded.timeout,
                trust_env=False,
                verify=recorded_tls_context or True,
            )
            if recorded
            else httpx.AsyncClient(timeout=load_settings().llm_call_timeout)
        )

    def _completion_url(self) -> str:
        """Append the endpoint while preserving optional fixture query params."""
        url = httpx.URL(self.base_url)
        path = url.path.rstrip("/") + "/chat/completions"
        return str(url.copy_with(path=path))

    async def generate_stream(
        self,
        system_prompt: str,
        user_prompt: str,
        context: str | None = None,
        schema: dict | None = None,
        stage: str = "other",
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Generate a streaming response from the LLM (SSE).

        When ``schema`` is provided, delegates to :meth:`generate` for a
        non-streaming call (structured output requires the full JSON to be
        valid before it can be returned).  Yields only a ``"done"`` event
        (or ``"error"``).

        When ``schema`` is ``None``, streams tokens as usual.

        Yields dicts with keys:
          - {"type": "token", "content": str} — a single token
          - {"type": "done", "full_content": str} — final complete text
          - {"type": "error", "content": str} — error message

        Args:
            system_prompt: System-level instructions.
            user_prompt: The user's task/question.
            context: Optional scraped context to include.
            schema: Optional JSON Schema for structured output.  When
                provided, the entire generation is performed non-streaming
                and returned as a single ``"done"`` event.
            stage: Bounded stage identifier for latency telemetry.
        """
        # Schema mode: delegate to generate() non-streaming
        if schema:
            try:
                content = await self.generate(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    context=context,
                    schema=schema,
                    stage=stage,
                )
            except RetryableRateLimitError as exc:
                yield {
                    "type": "error",
                    "classification": "retryable",
                    "retry_after_seconds": exc.retry_after_seconds,
                    "content": exc.detail,
                }
            except ProviderOutputError as exc:
                error_event: dict[str, Any] = {
                    "type": "error",
                    "classification": "non_retryable",
                    "content": exc.detail,
                    "error_code": exc.error_code,
                }
                if exc.details:
                    error_event["details"] = exc.details
                yield error_event
            else:
                yield {"type": "done", "full_content": content}
            return

        raise_if_cancelled()
        llm_weight = self._admission.weight_for("llm")
        try:
            await self._admission.acquire("llm", weight=llm_weight)
        except AdmissionRejectedError as exc:
            yield {"type": "error", "content": f"Error: LLM admission rejected: {exc}"}
            return

        messages = [{"role": "system", "content": system_prompt}]

        if context:
            messages.append(
                {
                    "role": "user",
                    "content": "Here is the information I gathered:\n\n"
                    f"{context}\n\nBased on this, {user_prompt}",
                }
            )
        else:
            messages.append({"role": "user", "content": user_prompt})

        body: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.3,
            "stream": True,
        }
        body.update(
            self._recorded.token_params if self._recorded else _token_budget_params()
        )

        # Only enable thinking/reasoning for providers that support it
        # (Anthropic/DeepSeek). Default is off; omit the param otherwise.
        _llm_settings = load_settings()
        if (
            self._recorded.enable_thinking
            if self._recorded
            else _llm_settings.llm_enable_thinking
        ):
            body["enable_thinking"] = True

        # Disable template-level reasoning for llama.cpp Qwen-family models
        # that ignore enable_thinking:false on the top-level body.
        if (
            self._recorded.disable_template_thinking
            if self._recorded
            else _llm_settings.llm_llama_cpp_disable_thinking
        ):
            body["chat_template_kwargs"] = {"enable_thinking": False}

        headers = {
            "Content-Type": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        full_content = ""
        saw_done = False
        saw_length_stop = False
        saw_refusal = False
        finish_reason: object = None
        provider_usage: object = None
        outcome = "success"
        started = time.monotonic()
        try:
            async with (
                contextlib.nullcontext(self._client)
                if self._recorded
                else httpx.AsyncClient(timeout=load_settings().llm_call_timeout)
            ) as client:
                async with client.stream(
                    "POST",
                    self._completion_url(),
                    headers=headers,
                    json=body,
                ) as resp:
                    if resp.status_code != 200:
                        outcome = "error"
                        error_text = await resp.aread()
                        if self._recorded:
                            logger.error("LLM API error %d", resp.status_code)
                        else:
                            logger.error(
                                "LLM API error %d: %s",
                                resp.status_code,
                                error_text[:500],
                            )
                        if resp.status_code == 429:
                            outcome = "rate_limited"
                            yield {
                                "type": "error",
                                "classification": "retryable",
                                "retry_after_seconds": _parse_retry_after(
                                    resp.headers.get("Retry-After")
                                ),
                                "content": "LLM provider rate limit exceeded",
                            }
                            return
                        if _is_context_limit_response(resp):
                            outcome = "context_limit"
                            yield {
                                "type": "error",
                                "classification": "non_retryable",
                                "error_code": ContextLimitError.error_code,
                                "content": ContextLimitError.detail,
                            }
                            return
                        outcome = "provider_error"
                        yield {
                            "type": "error",
                            "classification": "non_retryable",
                            "content": f"LLM provider returned HTTP {resp.status_code}",
                        }
                        return

                    async for line in resp.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        data_str = line[6:].strip()
                        if data_str == "[DONE]":
                            saw_done = True
                            break
                        try:
                            chunk = json.loads(data_str)
                            if not isinstance(chunk, dict):
                                raise ValueError("SSE payload is not an object")
                            if _is_context_limit_payload(chunk):
                                outcome = "context_limit"
                                yield {
                                    "type": "error",
                                    "classification": "non_retryable",
                                    "error_code": ContextLimitError.error_code,
                                    "content": ContextLimitError.detail,
                                }
                                return
                            error = chunk.get("error")
                            if isinstance(error, dict) and (
                                error.get("code") in (429, "429", "rate_limit_exceeded")
                                or error.get("type") == "rate_limit_error"
                            ):
                                outcome = "rate_limited"
                                yield {
                                    "type": "error",
                                    "classification": "retryable",
                                    "retry_after_seconds": _parse_retry_after(
                                        resp.headers.get("Retry-After")
                                    ),
                                    "content": "LLM provider rate limit exceeded",
                                }
                                return
                            if error is not None:
                                outcome = "provider_error"
                                yield {
                                    "type": "error",
                                    "classification": "non_retryable",
                                    "content": "LLM provider reported a streaming error",
                                }
                                return
                            if isinstance(chunk.get("usage"), dict):
                                provider_usage = chunk["usage"]
                            choices = chunk.get("choices", [{}])
                            if not choices:
                                continue
                            choice = choices[0]
                            finish_reason = choice.get("finish_reason")
                            if finish_reason == "length":
                                saw_length_stop = True
                            delta = choice.get("delta", {})
                            message = choice.get("message", {})
                            saw_refusal = saw_refusal or bool(
                                delta.get("refusal") or message.get("refusal")
                            )
                            token = delta.get("content", "")
                            if token:
                                full_content += token
                                yield {"type": "token", "content": token}
                        except (
                            json.JSONDecodeError,
                            ValueError,
                            TypeError,
                            KeyError,
                            AttributeError,
                        ):
                            outcome = "malformed"
                            yield {
                                "type": "error",
                                "classification": "malformed",
                                "content": "LLM provider returned malformed SSE",
                            }
                            return

            diagnostics = _safe_provider_diagnostics(
                finish_reason=finish_reason,
                refusal_present=saw_refusal,
                usage=provider_usage,
            )
            if saw_refusal:
                outcome = "refusal"
                yield {
                    "type": "error",
                    "classification": "non_retryable",
                    "error_code": ProviderRefusalError.error_code,
                    "details": diagnostics,
                    "content": ProviderRefusalError.detail,
                }
                return
            if finish_reason == "content_filter":
                outcome = "filtered"
                yield {
                    "type": "error",
                    "classification": "non_retryable",
                    "error_code": ProviderFilteredOutputError.error_code,
                    "details": diagnostics,
                    "content": ProviderFilteredOutputError.detail,
                }
                return
            if not saw_done and not saw_length_stop:
                outcome = "truncated"
                yield {
                    "type": "error",
                    "classification": "truncated",
                    "error_code": "LLM_STREAM_INCOMPLETE",
                    "details": diagnostics,
                    "content": "LLM provider stream ended before [DONE]",
                }
                return
            if saw_length_stop:
                outcome = "truncated"
                yield {
                    "type": "error",
                    "classification": "truncated",
                    "error_code": OutputTruncatedError.error_code,
                    "details": diagnostics,
                    "content": OutputTruncatedError.detail,
                }
                return
            yield {"type": "done", "full_content": full_content}

        except asyncio.CancelledError:
            # CancelledError is a BaseException, so the generic handler above
            # never sees it. Record the outcome before unwinding so a
            # client-cancelled SSE generation is not counted as "success".
            outcome = "cancelled"
            raise
        except JobCancelledError:
            raise
        except RetryableRateLimitError:
            outcome = "rate_limited"
            raise
        except Exception as e:
            outcome = "error"
            if self._recorded:
                raise
            # str(e) can be empty (e.g. httpx read timeouts); always log the
            # exception type name so failures stay diagnosable.
            logger.error("LLM stream call failed (%s): %s", type(e).__name__, e)
            yield {
                "type": "error",
                "classification": "non_retryable",
                "content": "LLM provider stream failed",
            }
        finally:
            observe_elapsed(
                _LLM_CALL_SECONDS, _LLM_CALL_SECONDS_HELP, {"stage": stage}, started
            )
            inc_counter(
                _LLM_CALLS_TOTAL,
                _LLM_CALLS_TOTAL_HELP,
                {"stage": stage, "outcome": outcome},
            )
            self._admission.release("llm", weight=llm_weight)

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        context: str | None = None,
        schema: dict | None = None,
        stage: str = "other",
        max_output_tokens: int | None = None,
    ) -> str:
        """Generate a response from the LLM.

        Args:
            system_prompt: System-level instructions.
            user_prompt: The user's task/question.
            context: Optional scraped context to include.
            schema: Optional JSON Schema for structured output.
            stage: Bounded stage identifier for latency telemetry.
            max_output_tokens: Optional per-call output ceiling, never above the
                configured provider output budget. This does not change the
                input/context budget.

        Returns:
            The LLM's response text.
        """
        result = await self.generate_with_provenance(
            system_prompt,
            user_prompt,
            context,
            schema,
            stage,
            legacy_error_details=True,
            max_output_tokens=max_output_tokens,
        )
        return result.content

    async def generate_with_provenance(
        self,
        system_prompt: str,
        user_prompt: str,
        context: str | None = None,
        schema: dict | None = None,
        stage: str = "other",
        *,
        legacy_error_details: bool = False,
        max_output_tokens: int | None = None,
        strict_schema_name: str | None = None,
    ) -> LLMCompletion:
        """Return provider provenance with sanitized failures by default."""
        if strict_schema_name is not None and not (schema and any(schema)):
            raise ValueError("A strict response format requires a schema")
        token_params = (
            self._recorded.token_params
            if self._recorded
            else _token_budget_params(max_output_tokens=max_output_tokens)
        )
        raise_if_cancelled()
        llm_weight = self._admission.weight_for("llm")
        try:
            await self._admission.acquire("llm", weight=llm_weight)
        except AdmissionRejectedError as exc:
            if legacy_error_details:
                return LLMCompletion(f"Error: LLM admission rejected: {exc}")
            raise ProviderOutputError(detail="LLM admission rejected") from exc

        started = time.monotonic()
        outcome = "success"
        messages = [{"role": "system", "content": system_prompt}]

        if context:
            messages.append(
                {
                    "role": "user",
                    "content": f"Here is the information I gathered:\n\n{context}\n\nBased on this, {user_prompt}",
                }
            )
        else:
            messages.append({"role": "user", "content": user_prompt})

        body: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.3,
        }
        body.update(token_params)

        # Only enable thinking/reasoning for providers that support it
        # (Anthropic/DeepSeek). Default is off; omit the param otherwise.
        _llm_settings = load_settings()
        if (
            self._recorded.enable_thinking
            if self._recorded
            else _llm_settings.llm_enable_thinking
        ):
            body["enable_thinking"] = True

        # Disable template-level reasoning for llama.cpp Qwen-family models
        # that ignore enable_thinking:false on the top-level body.
        if (
            self._recorded.disable_template_thinking
            if self._recorded
            else _llm_settings.llm_llama_cpp_disable_thinking
        ):
            body["chat_template_kwargs"] = {"enable_thinking": False}

        # Keep JSON object mode on general routes. A route qualified for
        # strict output can explicitly select the provider schema contract.
        if schema and any(schema):
            if strict_schema_name is None:
                body["response_format"] = {"type": "json_object"}
            else:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": strict_schema_name,
                        "strict": True,
                        "schema": schema,
                    },
                }
            # Also inject the schema into the system prompt.
            messages[0]["content"] += (
                f"\n\nYou MUST respond with valid JSON matching this schema:\n"
                f"{json.dumps(schema, indent=2)}"
            )

        headers = {
            "Content-Type": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        resolved_model: str | None = None
        input_tokens: int | None = None
        output_tokens: int | None = None
        cancelled = False
        try:
            resp = await self._client.post(
                self._completion_url(),
                headers=headers,
                json=body,
            )
            if resp.status_code != 200:
                outcome = "error"
                if legacy_error_details:
                    logger.error(
                        "LLM API error %d: %s", resp.status_code, resp.text[:500]
                    )
                else:
                    logger.error("LLM API error %d", resp.status_code)
                if resp.status_code == 429:
                    raise RetryableRateLimitError(
                        detail="LLM provider rate limit exceeded",
                        retry_after_seconds=_parse_retry_after(
                            resp.headers.get("Retry-After")
                        ),
                    )
                if _is_context_limit_response(resp):
                    outcome = "context_limit"
                    raise ContextLimitError()
                raise ProviderOutputError(
                    detail=f"LLM provider returned HTTP {resp.status_code}"
                )

            try:
                result = resp.json()
            except (ValueError, json.JSONDecodeError) as exc:
                raise ProviderOutputError(
                    detail="LLM provider returned malformed JSON"
                ) from exc
            model = result.get("model") if isinstance(result, dict) else None
            resolved_model = (
                model
                if isinstance(model, str) and model.strip() and len(model) <= 200
                else None
            )
            diagnostics = _safe_provider_diagnostics(
                finish_reason=None,
                refusal_present=False,
                usage=result.get("usage") if isinstance(result, dict) else None,
            )
            input_tokens = diagnostics.get("prompt_tokens")
            output_tokens = diagnostics.get("completion_tokens")
            content = _completion_content(result)
            return LLMCompletion(content, resolved_model, input_tokens, output_tokens)

        except (JobCancelledError, asyncio.CancelledError):
            cancelled = True
            raise
        except RetryableRateLimitError:
            outcome = "rate_limited"
            raise
        except ProviderOutputError as exc:
            if isinstance(exc, ContextLimitError):
                outcome = "context_limit"
            elif isinstance(exc, OutputTruncatedError):
                outcome = "output_truncated"
            elif isinstance(exc, ProviderRefusalError):
                outcome = "refusal"
            elif isinstance(exc, ProviderFilteredOutputError):
                outcome = "filtered"
            else:
                outcome = "provider_error"
            raise
        except httpx.HTTPError as exc:
            outcome = "provider_error"
            if self._recorded:
                raise
            logger.error("LLM transport failed: %s", type(exc).__name__)
            raise ProviderOutputError(detail="LLM provider transport failed") from exc
        except Exception as e:
            outcome = "error"
            # str(e) can be empty (e.g. httpx read timeouts); always log the
            # exception type name so failures stay diagnosable.
            if legacy_error_details:
                logger.error("LLM call failed (%s): %s", type(e).__name__, e)
                return LLMCompletion(f"Error: LLM call failed: {e}")
            if self._recorded:
                raise
            logger.error("LLM call failed (%s)", type(e).__name__)
            raise ProviderOutputError(detail="LLM call failed") from e
        finally:
            if (calls := _provider_calls.get()) is not None:
                calls.append(
                    ProviderCall(
                        stage,
                        self.model,
                        resolved_model,
                        input_tokens,
                        output_tokens,
                        "cancelled" if cancelled else outcome,
                        int((time.monotonic() - started) * 1_000),
                    )
                )
            observe_elapsed(
                _LLM_CALL_SECONDS, _LLM_CALL_SECONDS_HELP, {"stage": stage}, started
            )
            inc_counter(
                _LLM_CALLS_TOTAL,
                _LLM_CALLS_TOTAL_HELP,
                {"stage": stage, "outcome": outcome},
            )
            self._admission.release("llm", weight=llm_weight)

    async def probe_readiness(self) -> LLMReadiness:
        """Probe once for at most five seconds; timeout leaves readiness unknown.

        Cancellation propagates. A probe never retries or logs provider bodies,
        credentials, or endpoint details. Actual generation retains its own
        admission, timeout, and publication checks.
        """
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": "ping"}],
            "stream": False,
        }
        body.update(_token_budget_params(health=True))
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            async with asyncio.timeout(5):
                async with httpx.AsyncClient(timeout=5) as client:
                    resp = await client.post(
                        self._completion_url(), headers=headers, json=body
                    )
            if resp.status_code == 200:
                outcome = LLMReadiness.READY
            elif resp.status_code == 429:
                outcome = LLMReadiness.RATE_LIMITED
            elif resp.status_code >= 500:
                outcome = LLMReadiness.UNAVAILABLE
            else:
                outcome = LLMReadiness.REJECTED
        except httpx.ConnectTimeout:
            outcome = LLMReadiness.UNAVAILABLE
        except (TimeoutError, httpx.TimeoutException):
            outcome = LLMReadiness.TIMED_OUT
        except Exception:
            outcome = LLMReadiness.UNAVAILABLE
        logger.info("LLM readiness probe outcome=%s", outcome.value)
        return outcome

    async def check_health(self) -> bool:
        """Preserve the conservative boolean probe for existing consumers."""
        return await self.probe_readiness() == LLMReadiness.READY

    async def close(self) -> None:
        await self._client.aclose()
