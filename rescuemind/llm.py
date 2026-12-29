"""Dependency-free OpenAI-compatible chat-completions client."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .config import Settings
from .errors import ConfigError, LLMError
from .models import TokenUsage

_RETRYABLE = {408, 409, 425, 429}
_MAX_RESPONSE_BYTES = 4_000_000


@dataclass(frozen=True)
class LLMResponse:
    content: str
    tool_calls: tuple[dict[str, Any], ...]
    usage: TokenUsage
    finish_reason: str


def chat_completions_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def _as_int(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _content_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return ""


class LLMClient:
    """Small client with timeout, bounded retries and response validation."""

    def __init__(
        self,
        settings: Settings,
        *,
        opener: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        if not settings.llm_api_key or not settings.llm_model:
            raise ConfigError("LLM client requires both llm_api_key and llm_model")
        self.settings = settings
        self.endpoint = chat_completions_url(settings.llm_base_url)
        parsed = urlsplit(self.endpoint)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ConfigError("LLM endpoint must be an http(s) URL with a host")
        self._opener = opener or urllib.request.urlopen
        self._sleep = sleep_fn or time.sleep

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.settings.llm_model,
            "messages": messages,
            "temperature": self.settings.llm_temperature,
        }
        if tools is not None:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "rescuemind/0.2",
            "Authorization": f"Bearer {self.settings.llm_api_key}",
        }
        retries = 0
        last_error = "unknown provider error"
        attempts = self.settings.llm_max_retries + 1
        for attempt in range(attempts):
            request = urllib.request.Request(  # noqa: S310 - scheme validated in __init__
                self.endpoint, data=data, headers=headers, method="POST"
            )
            try:
                with self._opener(request, timeout=self.settings.llm_timeout_s) as response:
                    raw = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(raw) > _MAX_RESPONSE_BYTES:
                    raise LLMError("LLM provider response exceeded 4 MB")
                return self._parse(raw, retries=retries)
            except urllib.error.HTTPError as exc:
                detail = self._http_detail(exc)
                last_error = f"HTTP {exc.code}: {detail}"
                if not self._is_retryable(exc.code) or attempt >= attempts - 1:
                    raise LLMError(f"LLM provider error ({last_error})") from exc
                retries += 1
                self._sleep(self._retry_delay(exc, attempt))
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                last_error = f"{type(exc).__name__}: {reason}"
                if attempt >= attempts - 1:
                    raise LLMError(
                        f"LLM provider unreachable after {attempts} attempt(s): {last_error}"
                    ) from exc
                retries += 1
                self._sleep(min(8.0, 0.5 * (2**attempt)))
            except LLMError:
                raise
        raise LLMError(f"LLM provider failed: {last_error}")  # pragma: no cover

    @staticmethod
    def _is_retryable(status: int) -> bool:
        return status in _RETRYABLE or 500 <= status <= 599

    def _retry_delay(self, exc: urllib.error.HTTPError, attempt: int) -> float:
        raw = exc.headers.get("Retry-After") if exc.headers else None
        if raw and str(raw).strip().isdigit():
            return float(min(10, max(0, int(str(raw).strip()))))
        return min(8.0, 0.5 * (2**attempt))

    def _http_detail(self, exc: urllib.error.HTTPError) -> str:
        detail = ""
        try:
            body = exc.read(16_384)
            if isinstance(body, bytes):
                text = body.decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(text)
                    raw_error = parsed.get("error") if isinstance(parsed, dict) else None
                    if isinstance(raw_error, dict):
                        detail = str(raw_error.get("message", ""))
                    elif raw_error is not None:
                        detail = str(raw_error)
                    else:
                        detail = str(parsed.get("message", "")) if isinstance(parsed, dict) else ""
                except json.JSONDecodeError:
                    detail = text
        except Exception:  # pragma: no cover - error-body reading is best effort
            detail = str(getattr(exc, "reason", ""))
        finally:
            exc.close()
        detail = " ".join((detail or str(getattr(exc, "reason", "request failed"))).split())[:300]
        key = self.settings.llm_api_key or ""
        if key:
            detail = detail.replace(key, "[redacted]")
        return detail

    def _parse(self, raw: bytes, *, retries: int) -> LLMResponse:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LLMError("LLM provider returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise LLMError("LLM provider returned a non-object response")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            error = payload.get("error")
            detail = str(error.get("message") if isinstance(error, dict) else error or "no choices")
            raise LLMError(f"LLM provider returned no choices: {detail[:200]}")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            raise LLMError("LLM response choice has no message object")
        content = _content_text(message.get("content"))
        parsed_calls: list[dict[str, Any]] = []
        raw_calls = message.get("tool_calls")
        if isinstance(raw_calls, list):
            for index, raw_call in enumerate(raw_calls[:6]):
                if not isinstance(raw_call, dict):
                    raise LLMError("LLM returned a malformed tool call")
                function = raw_call.get("function")
                if not isinstance(function, dict):
                    raise LLMError("LLM tool call has no function object")
                name = function.get("name")
                if not isinstance(name, str) or not name:
                    raise LLMError("LLM tool call has no function name")
                arguments_raw = function.get("arguments", {})
                if isinstance(arguments_raw, str):
                    if not arguments_raw.strip():
                        arguments: Any = {}
                    else:
                        try:
                            arguments = json.loads(arguments_raw)
                        except json.JSONDecodeError as exc:
                            raise LLMError(
                                f"LLM returned invalid JSON arguments for tool {name!r}"
                            ) from exc
                elif isinstance(arguments_raw, dict):
                    arguments = arguments_raw
                else:
                    raise LLMError(f"LLM returned unsupported arguments for tool {name!r}")
                if not isinstance(arguments, dict):
                    raise LLMError(f"LLM arguments for tool {name!r} must be a JSON object")
                call_id = raw_call.get("id")
                parsed_calls.append(
                    {
                        "id": call_id if isinstance(call_id, str) else f"call_{index}",
                        "name": name,
                        "arguments": arguments,
                    }
                )
        usage_raw = payload.get("usage")
        usage = TokenUsage()
        if isinstance(usage_raw, dict):
            usage = TokenUsage(
                prompt_tokens=_as_int(usage_raw.get("prompt_tokens")),
                completion_tokens=_as_int(usage_raw.get("completion_tokens")),
                total_tokens=_as_int(usage_raw.get("total_tokens")),
                requests=1,
                retries=retries,
            )
            if usage.total_tokens == 0:
                usage.total_tokens = usage.prompt_tokens + usage.completion_tokens
        else:
            usage = TokenUsage(requests=1, retries=retries)
        finish_reason = choice.get("finish_reason")
        return LLMResponse(
            content=content,
            tool_calls=tuple(parsed_calls),
            usage=usage,
            finish_reason=str(finish_reason) if finish_reason is not None else "",
        )
