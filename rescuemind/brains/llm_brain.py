"""LLM brain that turns provider tool calls into strictly typed agent intent."""

from __future__ import annotations

import json
import re
from typing import Any

from ..errors import LLMError
from ..llm import LLMClient, LLMResponse
from ..models import BrainResponse, TokenUsage, ToolCall
from ..prompts import build_llm_messages
from ..tools import ToolRegistry
from .base import BaseBrain, BrainContext

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_NUDGE = (
    "You did not call any tool. Respond now with 1-3 tool calls using the "
    "provided functions. Do not answer with prose only."
)


def _usage_dict(first: TokenUsage | None, second: TokenUsage | None = None) -> dict[str, int]:
    total = TokenUsage()
    if first is not None:
        total.add(first)
    if second is not None:
        total.add(second)
    return total.to_dict()


class LLMBrain(BaseBrain):
    name = "llm"

    def __init__(self, client: LLMClient, *, max_calls: int = 3) -> None:
        self.client = client
        self.max_calls = max(1, min(6, max_calls))
        self.tools = ToolRegistry.specs()

    def decide(self, context: BrainContext) -> BrainResponse:
        messages = build_llm_messages(context)
        first = self.client.complete(messages, self.tools)
        calls = list(self._calls_from_response(first))[: self.max_calls]
        if calls:
            return BrainResponse(
                text=first.content.strip()[:1200],
                calls=tuple(calls),
                usage=_usage_dict(first.usage),
            )

        # Some OpenAI-compatible servers accept tools but return the action as
        # JSON in text.  Accept that shape before spending a retry.
        parsed = self._parse_content_actions(first.content)
        if parsed:
            return BrainResponse(
                text=first.content.strip()[:1200],
                calls=tuple(parsed[: self.max_calls]),
                usage=_usage_dict(first.usage),
            )

        nudge_messages = [
            *messages,
            {"role": "assistant", "content": first.content.strip() or "(no action)"},
            {"role": "user", "content": _NUDGE},
        ]
        second = self.client.complete(nudge_messages, self.tools)
        calls = list(self._calls_from_response(second))[: self.max_calls]
        if not calls:
            calls = self._parse_content_actions(second.content)[: self.max_calls]
        if not calls:
            raise LLMError("LLM returned no usable tool calls after one retry")
        return BrainResponse(
            text=second.content.strip()[:1200],
            calls=tuple(calls),
            usage=_usage_dict(first.usage, second.usage),
        )

    @staticmethod
    def _calls_from_response(response: LLMResponse) -> list[ToolCall]:
        calls: list[ToolCall] = []
        for raw in response.tool_calls:
            calls.append(
                ToolCall(
                    call_id="",
                    name=str(raw["name"]),
                    arguments=dict(raw["arguments"]),
                )
            )
        return calls

    @classmethod
    def _parse_content_actions(cls, content: str) -> list[ToolCall]:
        text = content.strip()
        if not text:
            return []
        candidates: list[str] = []
        for match in _FENCE_RE.finditer(text):
            candidates.append(match.group(1).strip())
        candidates.append(text)
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            candidates.append(text[start : end + 1])
        start, end = text.find("["), text.rfind("]")
        if start >= 0 and end > start:
            candidates.append(text[start : end + 1])
        for candidate in candidates:
            try:
                parsed = json.loads(candidate)
            except (json.JSONDecodeError, TypeError):
                continue
            calls = cls._calls_from_json(parsed)
            if calls:
                return calls
        return []

    @classmethod
    def _calls_from_json(cls, parsed: Any) -> list[ToolCall]:
        items: list[Any]
        if isinstance(parsed, list):
            items = parsed
        elif isinstance(parsed, dict):
            if isinstance(parsed.get("tool_calls"), list):
                items = parsed["tool_calls"]
            elif "name" in parsed or "tool" in parsed:
                items = [parsed]
            else:
                return []
        else:
            return []
        calls: list[ToolCall] = []
        for item in items[:6]:
            if not isinstance(item, dict):
                continue
            name = item.get("name", item.get("tool"))
            if not isinstance(name, str) or not name:
                continue
            raw_args = item.get("arguments", item.get("args", {}))
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    continue
            if not isinstance(raw_args, dict):
                continue
            calls.append(ToolCall(call_id="", name=name, arguments=dict(raw_args)))
        return calls
