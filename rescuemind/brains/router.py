"""Primary/fallback brain router with explicit degradation reasons."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..config import Settings
from ..errors import LLMError
from ..llm import LLMClient
from ..models import BrainResponse, Scenario, TokenUsage
from .base import BaseBrain, BrainContext
from .heuristic import HeuristicBrain
from .llm_brain import LLMBrain


@dataclass(frozen=True)
class RoutedDecision:
    response: BrainResponse
    brain_used: str
    fallback_reason: str | None = None
    llm_usage: TokenUsage | None = None


class BrainRouter:
    """Use the configured LLM when possible; degrade to the local policy."""

    def __init__(
        self,
        scenario: Scenario,
        settings: Settings,
        *,
        client: Any | None = None,
        override: BaseBrain | None = None,
    ) -> None:
        self.scenario = scenario
        self.settings = settings
        self._primary: BaseBrain
        self._fallback: BaseBrain | None
        self.llm_client: Any | None = None
        if override is not None:
            self.requested_name = "benchmark"
            self.primary_name = override.name
            self._primary = override
            self._fallback = None
            self.llm_client = None
            return
        resolved = settings.resolved_brain()
        self.requested_name = settings.brain.value
        self.primary_name = resolved.value
        if resolved.value == "llm":
            self._primary = LLMBrain(client if client is not None else LLMClient(settings))
            self.llm_client = self._primary.client
            self._fallback = HeuristicBrain()
        else:
            self._primary = HeuristicBrain()
            self.llm_client = None
            self._fallback = None

    def decide(self, context: BrainContext) -> RoutedDecision:
        if self.primary_name == "llm" and not context.comms_up:
            if self._fallback is None:  # pragma: no cover - invariant
                raise LLMError("uplink is down and no fallback brain is configured")
            return RoutedDecision(
                response=self._fallback.decide(context),
                brain_used="heuristic",
                fallback_reason="uplink_down",
            )
        try:
            response = self._primary.decide(context)
            return RoutedDecision(
                response=response,
                brain_used=self.primary_name,
                llm_usage=_usage_from_response(response) if self.primary_name == "llm" else None,
            )
        except LLMError as exc:
            if self._fallback is None:
                raise
            return RoutedDecision(
                response=self._fallback.decide(context),
                brain_used="heuristic",
                fallback_reason=f"llm_error: {str(exc)[:240]}",
            )


def _usage_from_response(response: BrainResponse) -> TokenUsage:
    usage = response.usage
    return TokenUsage(
        prompt_tokens=int(usage.get("prompt_tokens", 0)),
        completion_tokens=int(usage.get("completion_tokens", 0)),
        total_tokens=int(usage.get("total_tokens", 0)),
        requests=int(usage.get("requests", 0)),
        retries=int(usage.get("retries", 0)),
    )
