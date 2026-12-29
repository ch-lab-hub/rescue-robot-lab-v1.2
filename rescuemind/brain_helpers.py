"""Shared, JSON-safe summaries of the belief state for brains and prompts."""

from __future__ import annotations

from typing import Any

from .context import BrainContext
from .planning import frontier_candidates, victim_candidates


def compact_result(result: dict[str, Any], *, max_message: int = 500) -> dict[str, Any]:
    message = str(result.get("message", ""))
    if len(message) > max_message:
        message = message[: max_message - 3] + "..."
    data = result.get("data")
    compact_data: dict[str, Any] = {}
    if isinstance(data, dict):
        for key in (
            "position",
            "battery",
            "kits",
            "tick",
            "arrived",
            "steps_taken",
            "target",
            "stopped_reason",
            "safe",
            "victim_id",
            "rescued_count",
            "all_rescued",
            "plan",
        ):
            if key in data:
                compact_data[key] = data[key]
    return {
        "name": result.get("name"),
        "ok": result.get("ok"),
        "code": result.get("code"),
        "message": message,
        "data": compact_data,
    }


def compact_context(context: BrainContext) -> dict[str, Any]:
    scenario = context.scenario
    belief = context.belief
    victims = victim_candidates(
        belief,
        context.position,
        battery=context.battery,
        battery_capacity=scenario.battery,
        rescue_battery_cost=scenario.rescue_battery_cost,
        return_reserve=scenario.return_reserve,
        risk_limit=scenario.risk_limit,
        limit=10,
    )
    frontiers = frontier_candidates(
        belief,
        context.position,
        budget_steps=min(max(context.battery, 1), 80),
        risk_limit=scenario.risk_limit,
        limit=8,
    )
    known_victims = []
    for victim in victims:
        known_victims.append(
            {
                "id": victim.id,
                "x": victim.x,
                "y": victim.y,
                "triage": victim.triage,
                "age_ticks": victim.age_ticks,
                "steps_to": victim.steps_to,
                "return_steps": victim.return_steps,
                "required_battery": victim.required_battery,
                "feasible_now": victim.feasible_now,
                "feasible_after_charge": victim.feasible_after_charge,
                "risk": victim.risk,
                "utility": round(victim.utility, 3),
                "at_current_cell": victim.pos == context.position,
            }
        )
    return {
        "tick": context.tick,
        "steps_left": context.steps_left,
        "position": list(context.position),
        "base": list(scenario.base),
        "battery": context.battery,
        "battery_capacity": scenario.battery,
        "low_battery_threshold": scenario.low_battery_threshold,
        "kits": context.kits,
        "rescue_kit_capacity": scenario.rescue_kits,
        "current_risk": context.current_risk,
        "risk_limit": scenario.risk_limit,
        "evacuation_risk_threshold": scenario.evacuation_risk,
        "return_reserve": scenario.return_reserve,
        "rescue_battery_cost": scenario.rescue_battery_cost,
        "expected_victims": belief.expected_victims,
        "rescued_count": belief.rescued_count,
        "remaining_reported": belief.remaining_reported,
        "all_reported_rescued": context.command_complete,
        "comms_up": context.comms_up,
        "explored_percent": round(belief.explored_ratio() * 100.0, 1),
        "known_victims": known_victims,
        "frontier_candidates": [
            {
                "x": item.x,
                "y": item.y,
                "steps": item.steps,
                "info_gain": round(item.info_gain, 2),
                "utility": round(item.utility, 3),
            }
            for item in frontiers
        ],
        "current_plan": list(context.plan),
        "recent_tool_results": [
            compact_result(dict(result)) for result in context.recent_results[-4:]
        ],
        "memories": [dict(memory) for memory in context.memories[:3]],
    }
