"""Deterministic utility-based policy used offline and as an LLM fallback.

This is not a finite-state script: every turn it recomputes reachable survivors,
frontier information gain, risk, battery feasibility and wait conditions from
the current belief map, then selects the highest-value feasible action.
"""

from __future__ import annotations

from ..models import BrainResponse, ToolCall
from ..planning import (
    FrontierCandidate,
    frontier_candidates,
    plan_path,
    victim_candidates,
)
from .base import BaseBrain, BrainContext


class HeuristicBrain(BaseBrain):
    name = "heuristic"

    def decide(self, context: BrainContext) -> BrainResponse:
        scenario = context.scenario
        belief = context.belief
        base = scenario.base
        at_base = context.position == base
        risk_limit = scenario.risk_limit
        current_risk = context.current_risk

        if current_risk >= risk_limit:
            return self._response(
                "Current cell is at or above the risk limit; evacuate before anything else.",
                "evacuate",
                {"max_steps": 6},
                ["Evacuate to a cell whose observed risk is below the limit."],
            )

        if context.command_complete:
            if at_base:
                return self._response(
                    "All reported survivors are rescued and the robot is at base. Finish the mission.",
                    "finish_mission",
                    {
                        "summary": f"Rescued {belief.rescued_count} survivor(s) and returned to base."
                    },
                    ["All survivors rescued; mission complete at base."],
                )
            base_cell = belief.cell_at(base)
            if base_cell is None or base_cell.risk >= risk_limit:
                return self._response(
                    "All survivors are rescued, but the base cell is currently unsafe. "
                    "Wait at a safe cell for the hazard to decay before returning.",
                    "wait",
                    {"reason": "base cell is currently unsafe"},
                    ["Wait for the hazard at base to decay.", "Return to base and finish."],
                )
            return self._response(
                "All reported survivors are rescued. Return to base so the mission can be closed.",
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
            risk_limit=risk_limit,
            limit=12,
        )
        frontiers = self._feasible_frontiers(context)
        best_victim = next((item for item in victims if item.feasible_now), None)
        known_active = bool(victims)

        # At base: recharge first when the battery is in the safety reserve,
        # kits are exhausted, or no currently reachable survivor can be served.
        if at_base:
            needs_charge = (
                context.battery <= scenario.low_battery_threshold
                or context.kits == 0
                or (best_victim is None and context.battery < scenario.battery)
            )
            if needs_charge and (
                context.battery < scenario.battery or context.kits < scenario.rescue_kits
            ):
                return self._response(
                    f"At base with battery {context.battery} and {context.kits} kit(s). "
                    "Recharge/restock before the next rescue trip.",
                    "charge",
                    {},
                    ["Recharge and restock at base."],
                )
            if best_victim is None and frontiers:
                return self._frontier_response(context, frontiers[0])
            if best_victim is None and known_active:
                if self._waiting_too_long(context):
                    return self._response(
                        "Known survivors remain blocked by hazards and waiting has not helped; "
                        "request closure so the operator can review the failed mission.",
                        "finish_mission",
                        {
                            "summary": "Mission incomplete: remaining survivors are blocked by hazards."
                        },
                        ["Report mission as incomplete."],
                    )
                return self._response(
                    "Known survivors are currently blocked by observed hazards. Wait at base for "
                    "the hazards to decay, then re-evaluate.",
                    "wait",
                    {"reason": "waiting for observed hazards to decay"},
                    ["Wait for hazard decay.", "Reassess reachable survivors."],
                )
            if best_victim is None and not known_active and not frontiers:
                return self._response(
                    "No reachable survivor or frontier remains in the current belief state.",
                    "finish_mission",
                    {"summary": "Mission incomplete: no reachable work remains."},
                    ["Report mission as incomplete."],
                )

        # Outside base: safety reserves first.
        if not at_base:
            current_victim = next(
                (victim for victim in belief.active_victims() if victim.pos == context.position),
                None,
            )
            current_candidate = (
                next((item for item in victims if item.id == current_victim.id), None)
                if current_victim is not None
                else None
            )
            if (
                current_candidate is not None
                and current_candidate.feasible_now
                and context.kits > 0
            ):
                return self._response(
                    f"At {current_candidate.id} with enough battery for rescue plus return; "
                    "perform the rescue before withdrawing.",
                    "rescue_victim",
                    {},
                    [
                        f"Rescue {current_candidate.id} at {current_candidate.pos}.",
                        "Return to base and recharge.",
                    ],
                )
            if context.battery <= scenario.low_battery_threshold or context.kits == 0:
                return self._response(
                    f"Battery {context.battery} and {context.kits} kit(s) require a return to base.",
                    "navigate_to",
                    {"x": base[0], "y": base[1], "max_steps": 4},
                    ["Return to base to recharge/restock."],
                )
            if context.battery <= 1 and (best_victim is not None or known_active or frontiers):
                return self._response(
                    "Battery is effectively empty; stop moving and report for recovery.",
                    "wait",
                    {"reason": "battery exhausted outside base"},
                    ["Await recovery."],
                )

        if best_victim is not None:
            target = best_victim
            return self._response(
                f"Chose {target.id} (triage {target.triage}, {target.steps_to} step(s) away, "
                f"round trip needs {target.required_battery} battery).",
                "navigate_to",
                {
                    "x": target.x,
                    "y": target.y,
                    "max_steps": max(1, min(12, target.steps_to or 1)),
                },
                [
                    f"Reach {target.id} at {target.pos}.",
                    f"Rescue {target.id} (triage {target.triage}).",
                    "Continue with the next best survivor or return to base.",
                ],
            )

        # A known survivor is currently infeasible. If a full battery would make
        # it feasible, this is only an energy problem: return to recharge.
        # If it is structurally blocked (e.g. by a hazard), keep exploring
        # feasible frontiers instead of oscillating back to base without
        # revealing new map information.
        if not at_base and any(item.feasible_after_charge for item in victims):
            return self._response(
                "Known survivors are not reachable with the current battery; return to base.",
                "navigate_to",
                {"x": base[0], "y": base[1], "max_steps": 4},
                ["Return to base.", "Recharge and re-evaluate reachable survivors."],
            )
        if frontiers:
            return self._frontier_response(context, frontiers[0])

        if not at_base:
            return self._response(
                "No feasible survivor or frontier remains; return to base.",
                "navigate_to",
                {"x": base[0], "y": base[1], "max_steps": 4},
                ["Return to base."],
            )

        return self._response(
            "No feasible rescue or exploration action remains from this belief state.",
            "finish_mission",
            {"summary": "Mission incomplete: no feasible action remains."},
            ["Report mission as incomplete."],
        )

    def _feasible_frontiers(self, context: BrainContext) -> list[FrontierCandidate]:
        scenario = context.scenario
        belief = context.belief
        raw = frontier_candidates(
            belief,
            context.position,
            budget_steps=min(max(context.battery, 1), 80),
            risk_limit=scenario.risk_limit,
            limit=24,
        )
        feasible: list[FrontierCandidate] = []
        for candidate in raw:
            back = plan_path(
                belief,
                candidate.pos,
                scenario.base,
                risk_limit=scenario.risk_limit,
            )
            if back is None:
                continue
            if candidate.steps + back.steps + scenario.return_reserve <= context.battery:
                feasible.append(candidate)
        return feasible

    def _frontier_response(
        self, context: BrainContext, candidate: FrontierCandidate
    ) -> BrainResponse:
        return self._response(
            f"Exploration frontier ({candidate.x},{candidate.y}) has estimated information gain "
            f"{candidate.info_gain:.1f} for {candidate.steps} step(s).",
            "navigate_to",
            {
                "x": candidate.x,
                "y": candidate.y,
                "max_steps": max(1, min(10, candidate.steps or 1)),
            },
            [
                f"Move to frontier {candidate.pos} to reveal unknown cells.",
                "Reassess survivors, hazards and battery from the new observations.",
            ],
        )

    @staticmethod
    def _waiting_too_long(context: BrainContext) -> bool:
        waits = 0
        for result in reversed(context.recent_results):
            if result.get("name") != "wait":
                break
            waits += 1
        return waits >= 35

    @staticmethod
    def _response(
        rationale: str, tool: str, arguments: dict[str, object], plan: list[str]
    ) -> BrainResponse:
        return BrainResponse(
            text=rationale,
            calls=(ToolCall(call_id="", name=tool, arguments=dict(arguments)),),
            plan=tuple(plan),
        )
