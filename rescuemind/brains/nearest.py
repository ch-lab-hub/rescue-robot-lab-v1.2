"""Nearest-neighbour ablation baseline used only for benchmarks."""

from __future__ import annotations

from ..models import BrainResponse, ToolCall
from ..planning import frontier_candidates, plan_path, victim_candidates
from .base import BaseBrain, BrainContext


class NearestNeighborBrain(BaseBrain):
    """A competent but greedy policy: nearest survivor, nearest frontier.

    It obeys the same safety governor and tool layer as every other brain.  The
    comparison therefore measures decision quality, not a difference in
    permissions.
    """

    name = "greedy"

    def decide(self, context: BrainContext) -> BrainResponse:
        scenario = context.scenario
        belief = context.belief
        base = scenario.base
        at_base = context.position == base
        if context.current_risk >= scenario.risk_limit:
            return self._act(
                "Current cell is hazardous; evacuate.",
                "evacuate",
                {"max_steps": 6},
                ["Evacuate to safety."],
            )
        if context.command_complete:
            if at_base:
                return self._act(
                    "All survivors rescued at base; finish.",
                    "finish_mission",
                    {"summary": f"Rescued {belief.rescued_count} survivor(s)."},
                    ["Finish mission."],
                )
            return self._act(
                "All survivors rescued; return to base.",
                "navigate_to",
                {"x": base[0], "y": base[1], "max_steps": 4},
                ["Return to base.", "Finish mission."],
            )
        victims = victim_candidates(
            belief,
            context.position,
            battery=context.battery,
            battery_capacity=scenario.battery,
            rescue_battery_cost=scenario.rescue_battery_cost,
            return_reserve=scenario.return_reserve,
            risk_limit=scenario.risk_limit,
            limit=20,
        )
        feasible = [item for item in victims if item.feasible_now]
        feasible.sort(
            key=lambda item: (
                item.steps_to if item.steps_to is not None else 10**6,
                -item.triage,
                item.id,
            )
        )
        nearest_victim = feasible[0] if feasible else None
        frontiers = self._feasible_frontiers(context)
        frontiers.sort(key=lambda item: (item.steps, item.utility, item.y, item.x))
        nearest_frontier = frontiers[0] if frontiers else None

        if at_base:
            need_charge = (
                context.battery <= scenario.low_battery_threshold
                or context.kits == 0
                or (nearest_victim is None and context.battery < scenario.battery)
            )
            if need_charge and (
                context.battery < scenario.battery or context.kits < scenario.rescue_kits
            ):
                return self._act(
                    "Recharge and restock at base.",
                    "charge",
                    {},
                    ["Recharge and restock at base."],
                )
            if nearest_victim is not None:
                return self._navigate_to_victim(context, nearest_victim.id)
            if nearest_frontier is not None:
                return self._navigate_to_frontier(
                    nearest_frontier.x, nearest_frontier.y, nearest_frontier.steps
                )
            if victims and not self._waited_35(context):
                return self._act(
                    "Known survivors are hazard-blocked; wait for decay.",
                    "wait",
                    {"reason": "nearest-neighbour baseline waiting for hazard decay"},
                    ["Wait for hazards to decay."],
                )
            return self._act(
                "No reachable work remains.",
                "finish_mission",
                {"summary": "No reachable work remains."},
                ["Report mission as incomplete."],
            )

        if context.battery <= scenario.low_battery_threshold or context.kits == 0:
            return self._act(
                "Return to base for battery/kits.",
                "navigate_to",
                {"x": base[0], "y": base[1], "max_steps": 4},
                ["Return to base."],
            )
        current_victim = next(
            (item for item in victims if item.pos == context.position and item.feasible_now),
            None,
        )
        if current_victim is not None:
            return self._act(
                f"At {current_victim.id}; rescue now.",
                "rescue_victim",
                {},
                [f"Rescue {current_victim.id}."],
            )
        if nearest_victim is not None:
            return self._navigate_to_victim(context, nearest_victim.id)
        if victims:
            return self._act(
                "Known survivors are not feasible with current battery; return to base.",
                "navigate_to",
                {"x": base[0], "y": base[1], "max_steps": 4},
                ["Return to base."],
            )
        if nearest_frontier is not None:
            return self._navigate_to_frontier(
                nearest_frontier.x, nearest_frontier.y, nearest_frontier.steps
            )
        return self._act(
            "No feasible frontier remains; return to base.",
            "navigate_to",
            {"x": base[0], "y": base[1], "max_steps": 4},
            ["Return to base."],
        )

    def _navigate_to_victim(self, context: BrainContext, victim_id: str) -> BrainResponse:
        item = next(item for item in self._victims(context) if item.id == victim_id)
        return self._act(
            f"Move to nearest feasible survivor {item.id} ({item.steps_to} step(s)).",
            "navigate_to",
            {
                "x": item.x,
                "y": item.y,
                "max_steps": max(1, min(12, item.steps_to or 1)),
            },
            [f"Reach {item.id}.", f"Rescue {item.id}."],
        )

    def _victims(self, context: BrainContext) -> list:
        scenario = context.scenario
        return victim_candidates(
            context.belief,
            context.position,
            battery=context.battery,
            battery_capacity=scenario.battery,
            rescue_battery_cost=scenario.rescue_battery_cost,
            return_reserve=scenario.return_reserve,
            risk_limit=scenario.risk_limit,
            limit=20,
        )

    def _feasible_frontiers(self, context: BrainContext) -> list:
        scenario = context.scenario
        belief = context.belief
        result = []
        for candidate in frontier_candidates(
            belief,
            context.position,
            budget_steps=min(max(context.battery, 1), 80),
            risk_limit=scenario.risk_limit,
            limit=24,
        ):
            back = plan_path(belief, candidate.pos, scenario.base, risk_limit=scenario.risk_limit)
            if back is None:
                continue
            if candidate.steps + back.steps + scenario.return_reserve <= context.battery:
                result.append(candidate)
        return result

    def _navigate_to_frontier(self, x: int, y: int, steps: int) -> BrainResponse:
        return self._act(
            f"Explore nearest frontier ({x},{y}) ({steps} step(s)).",
            "navigate_to",
            {"x": x, "y": y, "max_steps": max(1, min(10, steps or 1))},
            ["Explore the nearest frontier."],
        )

    @staticmethod
    def _waited_35(context: BrainContext) -> bool:
        waits = 0
        for result in reversed(context.recent_results):
            if result.get("name") != "wait":
                break
            waits += 1
        return waits >= 35

    @staticmethod
    def _act(
        rationale: str, name: str, arguments: dict[str, object], plan: list[str]
    ) -> BrainResponse:
        return BrainResponse(
            text=rationale,
            calls=(ToolCall(call_id="", name=name, arguments=dict(arguments)),),
            plan=tuple(plan),
        )
