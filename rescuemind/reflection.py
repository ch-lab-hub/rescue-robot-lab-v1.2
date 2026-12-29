"""Deterministic after-action review, optionally enriched by the LLM."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .errors import LLMError
from .llm import LLMClient
from .models import RunMetrics, TokenUsage
from .prompts import build_reflection_messages

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class ReflectionResult:
    text: str
    tags: tuple[str, ...]
    source: str
    usage: TokenUsage | None = None


def heuristic_reflection(scenario_name: str, metrics: RunMetrics) -> ReflectionResult:
    base_tags = [scenario_name, metrics.finish_reason or metrics.status]
    if metrics.hazard_exposures == 0 and metrics.safety_denials == 0:
        base_tags.append("clean_safety")
    else:
        base_tags.append("safety_learning")
    if metrics.rescued == metrics.expected_victims:
        base_tags.append("all_rescued")
    if metrics.recharges:
        base_tags.append("recharge_required")
    if metrics.fallbacks:
        base_tags.append("degraded_mode")
    outcome = (
        f"Completed {metrics.rescued}/{metrics.expected_victims} rescues in "
        f"{metrics.ticks} ticks ({metrics.decisions} decisions, {metrics.recharges} recharge(s), "
        f"{metrics.hazard_exposures} hazard exposure(s), {metrics.safety_denials} safety denial(s))."
        if metrics.status == "completed"
        else (
            f"Ended {metrics.status} ({metrics.finish_reason}) after "
            f"{metrics.rescued}/{metrics.expected_victims} rescues in {metrics.ticks} ticks "
            f"and {metrics.decisions} decisions ({metrics.hazard_exposures} hazard exposure(s), "
            f"{metrics.safety_denials} safety denial(s))."
        )
    )
    lessons = {
        "all_survivors_rescued": (
            "Lesson: the risk-aware round-trip reserve and triage ordering were sufficient; "
            "reuse them while still re-observing stale risk before entering previously hazardous cells."
        ),
        "decision_budget_exhausted": (
            "Lesson: use fewer, larger navigation calls and avoid repeating denied calls; "
            "prioritise currently feasible survivors over speculative exploration."
        ),
        "step_budget_exhausted": (
            "Lesson: schedule longer routes with recharge stops and rescue the highest-value "
            "reachable survivors before the tick budget expires."
        ),
        "no_progress": (
            "Lesson: do not wait indefinitely on a blocking hazard; if no actionable work remains, "
            "return to base and escalate to the operator."
        ),
        "operator_estop": "Lesson: operator intervention overrides autonomy; review why the plan diverged from operator expectations.",
        "operator_interrupt": "Lesson: the run was interrupted; resume from checkpoint only after checking current hazard state.",
        "internal_error": "Lesson: an internal error ended the run; inspect the trace before redeploying.",
        "brain_error": "Lesson: a brain failure ended the run; verify provider health and fallback coverage.",
        "brain_no_action": "Lesson: the brain returned no action; enforce non-empty tool calls and fallback.",
    }
    lesson = lessons.get(
        metrics.finish_reason,
        "Lesson: inspect the trace and compare the chosen targets with reachable survivors and remaining battery.",
    )
    safety_note = ""
    if metrics.hazard_exposures:
        safety_note = " Review the hazard-expansion timing before choosing cells near active fires."
    if metrics.tool_errors:
        safety_note += (
            f" {metrics.tool_errors} tool error(s) suggest a precondition or schema mismatch."
        )
    return ReflectionResult(
        text=f"{outcome}{safety_note} {lesson}".strip(),
        tags=tuple(base_tags[:6]),
        source="heuristic",
    )


def generate_reflection(
    scenario_name: str,
    metrics: RunMetrics,
    *,
    client: LLMClient | None = None,
    use_llm: bool = False,
    comms_up: bool = True,
) -> ReflectionResult:
    fallback = heuristic_reflection(scenario_name, metrics)
    if not use_llm or client is None or not comms_up:
        return fallback
    try:
        response = client.complete(build_reflection_messages(scenario_name, metrics.to_dict()))
    except LLMError:
        return fallback
    text = response.content.strip()
    parsed: dict[str, Any] | None = None
    candidates = [match.group(1).strip() for match in _FENCE_RE.finditer(text)] + [text]
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(value, dict):
            parsed = value
            break
    if parsed is not None:
        lesson = parsed.get("lesson")
        raw_tags = parsed.get("tags", [])
        tags = (
            [str(tag).strip().lower()[:32] for tag in raw_tags if str(tag).strip()][:5]
            if isinstance(raw_tags, list)
            else []
        )
        if isinstance(lesson, str) and lesson.strip():
            return ReflectionResult(
                text=lesson.strip()[:800],
                tags=tuple(dict.fromkeys([*tags, scenario_name, metrics.finish_reason]))[:8],
                source="llm",
                usage=response.usage,
            )
    if text:
        return ReflectionResult(
            text=" ".join(text.split())[:800],
            tags=(scenario_name, metrics.finish_reason, "llm_reflection"),
            source="llm",
            usage=response.usage,
        )
    return fallback
