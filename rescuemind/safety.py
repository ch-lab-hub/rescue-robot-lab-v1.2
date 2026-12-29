"""Hard safety governor.

No prompt, model or heuristic can bypass these checks.  The governor is
deterministic and works only from the observation-derived belief map plus
physical simulator limits.
"""

from __future__ import annotations

from dataclasses import dataclass

from .belief import BeliefMap
from .control import ControlChannel
from .models import Coord, Scenario, ToolCall
from .planning import plan_path, plan_to_safety
from .sim.world import GridWorld

_DIRECTIONS: dict[str, Coord] = {
    "north": (0, -1),
    "south": (0, 1),
    "east": (1, 0),
    "west": (-1, 0),
}


@dataclass(frozen=True)
class SafetyDecision:
    allowed: bool
    code: str
    reason: str
    hints: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "allowed": self.allowed,
            "code": self.code,
            "reason": self.reason,
            "hints": list(self.hints),
        }


def _allow() -> SafetyDecision:
    return SafetyDecision(True, "allowed", "action satisfies safety invariants")


def _deny(code: str, reason: str, *hints: str) -> SafetyDecision:
    return SafetyDecision(False, code, reason, hints)


class SafetyGovernor:
    """Deterministic veto layer for every tool request."""

    def __init__(
        self,
        scenario: Scenario,
        control: ControlChannel | None = None,
    ) -> None:
        self.scenario = scenario
        self.control = control or ControlChannel()

    def authorize(self, call: ToolCall, world: GridWorld, belief: BeliefMap) -> SafetyDecision:
        denial = self._global_denial(world)
        if denial is not None:
            return denial
        name = call.name
        args = call.arguments
        if name == "move":
            return self._authorize_move(args, world, belief)
        if name == "navigate_to":
            return self._authorize_navigate(args, world, belief)
        if name == "rescue_victim":
            return self._authorize_rescue(world, belief)
        if name == "charge":
            return self._authorize_charge(world, belief)
        if name == "evacuate":
            return self._authorize_evacuate(args, world, belief)
        if name == "wait":
            return self._authorize_wait(world, belief)
        if name == "finish_mission":
            if not world.all_rescued:
                return _deny(
                    "goal_not_met",
                    "not all reported survivors have been rescued",
                    "continue searching or rescuing before finishing",
                )
            if world.pos != self.scenario.base:
                return _deny(
                    "not_at_base",
                    "return to base before finishing the mission",
                    f"navigate_to({self.scenario.base[0]}, {self.scenario.base[1]})",
                )
            current_risk = belief.risk_at(world.pos) or 0
            if current_risk >= self.scenario.risk_limit:
                return _deny(
                    "unsafe_to_finish",
                    f"current cell risk {current_risk} is too high to finish safely",
                    "evacuate() and return to base once the hazard has decayed",
                )
            return _allow()
        if name in {"remember", "query_memory", "update_plan"}:
            return _allow()
        return _deny("unknown_tool", f"unknown tool {name!r}")

    def authorize_continuation(
        self, dest: Coord, world: GridWorld, belief: BeliefMap
    ) -> SafetyDecision:
        """Authorise one step of an already-approved multi-step route.

        The low-battery "do not start a new trip" rule is not re-applied here,
        otherwise a valid route could be stranded one cell short of its target.
        Battery reserve, terrain, risk and operator controls are still enforced.
        """

        denial = self._global_denial(world)
        if denial is not None:
            return denial
        return self._authorize_single_step(dest, world, belief, enforce_low_battery=False)

    def _global_denial(self, world: GridWorld) -> SafetyDecision | None:
        if world.terminal:
            return _deny("mission_terminal", f"mission is already {world.status.value}")
        if self.control.estop:
            return _deny("operator_estop", "emergency stop is latched")
        if self.control.stop_requested:
            return _deny("operator_stop", "operator requested a controlled stop")
        if self.control.paused:
            return _deny(
                "operator_paused",
                f"mission is paused ({self.control.pause_reason or 'operator'})",
                "wait for resume before issuing actions",
            )
        return None

    # -------------------------------------------------------------- movement
    def _destination_for_move(self, args: dict[str, object], world: GridWorld) -> Coord | None:
        direction = str(args.get("direction", ""))
        delta = _DIRECTIONS.get(direction)
        if delta is None:
            return None
        return (world.pos[0] + delta[0], world.pos[1] + delta[1])

    def _authorize_move(
        self,
        args: dict[str, object],
        world: GridWorld,
        belief: BeliefMap,
    ) -> SafetyDecision:
        dest = self._destination_for_move(args, world)
        if dest is None:
            return _deny("invalid_direction", "direction must be north, south, east or west")
        return self._authorize_single_step(dest, world, belief)

    def _authorize_single_step(
        self,
        dest: Coord,
        world: GridWorld,
        belief: BeliefMap,
        *,
        enforce_low_battery: bool = True,
    ) -> SafetyDecision:
        if not belief.safe_passable(dest):
            cell = belief.cell_at(dest)
            current_cell = belief.cell_at(world.pos)
            current_risk = current_cell.risk if current_cell is not None else 0
            if cell is None or cell.terrain.value != "floor":
                return _deny(
                    "unknown_or_blocked", f"destination {dest} is not a known safe floor cell"
                )
            if current_risk < self.scenario.risk_limit or cell.risk >= current_risk:
                return _deny(
                    "unsafe_destination",
                    f"destination {dest} has known risk {cell.risk} (limit {self.scenario.risk_limit})",
                    "use evacuate() if the current cell became dangerous",
                )
        current_risk = belief.risk_at(world.pos) or 0
        dest_risk = belief.risk_at(dest) or 0
        escaping = current_risk >= self.scenario.risk_limit and dest_risk < current_risk
        if world.battery < 1:
            return _deny("battery_depleted", "no battery remains for another step")
        if dest == self.scenario.base:
            return _allow()
        return_plan = plan_path(belief, dest, self.scenario.base)
        low = world.battery <= self.scenario.low_battery_threshold
        returning_home = False
        if low and return_plan is not None:
            current_home = plan_path(belief, world.pos, self.scenario.base)
            returning_home = (
                current_home is not None
                and 1 + return_plan.steps <= current_home.steps
                and dest_risk <= current_risk
            )
        if enforce_low_battery and low and not escaping and not returning_home:
            return _deny(
                "low_battery_return",
                f"battery {world.battery} is at or below the reserve threshold; return to base",
                f"navigate_to({self.scenario.base[0]}, {self.scenario.base[1]})",
            )
        if return_plan is None:
            if escaping:
                return _allow()
            return _deny(
                "no_safe_return",
                "no risk-aware return route to base is known from that cell",
                "observe a safe route before advancing",
            )
        needed = 1 + return_plan.steps + (0 if returning_home else self.scenario.return_reserve)
        if world.battery < needed and not escaping:
            return _deny(
                "battery_reserve",
                f"move would leave insufficient battery for return ({needed} needed, {world.battery} left)",
                f"return to base ({self.scenario.base[0]}, {self.scenario.base[1]}) or recharge",
            )
        return _allow()

    def _authorize_navigate(
        self,
        args: dict[str, object],
        world: GridWorld,
        belief: BeliefMap,
    ) -> SafetyDecision:
        raw_x, raw_y = args.get("x"), args.get("y")
        if (
            isinstance(raw_x, bool)
            or not isinstance(raw_x, int)
            or isinstance(raw_y, bool)
            or not isinstance(raw_y, int)
        ):
            return _deny("invalid_arguments", "x and y must be integers")
        target = (raw_x, raw_y)  # validated by ToolRegistry
        if not belief.in_bounds(target):
            return _deny("out_of_bounds", f"target {target} is outside the map")
        cell = belief.cell_at(target)
        if cell is None or cell.terrain.value != "floor":
            return _deny("unknown_or_blocked", f"target {target} is not known to be floor")
        current_cell = belief.cell_at(world.pos)
        current_risk = current_cell.risk if current_cell is not None else 0
        if cell.risk >= self.scenario.risk_limit and not (
            current_risk >= self.scenario.risk_limit and cell.risk < current_risk
        ):
            return _deny(
                "unsafe_target",
                f"target {target} has known risk {cell.risk} (limit {self.scenario.risk_limit})",
                "evacuate or choose a safer destination",
            )
        path = plan_path(belief, world.pos, target)
        if path is None:
            if current_risk >= self.scenario.risk_limit:
                return _deny(
                    "in_danger",
                    "current cell is hazardous; use evacuate() for an escape route",
                    "evacuate()",
                )
            return _deny("no_safe_path", f"no known risk-aware route to {target}")
        low_escape = current_risk >= self.scenario.risk_limit and cell.risk < current_risk
        if (
            world.battery <= self.scenario.low_battery_threshold
            and target != self.scenario.base
            and not low_escape
        ):
            return _deny(
                "low_battery_return",
                "battery reserve reached; only returning to base is allowed",
                f"navigate_to({self.scenario.base[0]}, {self.scenario.base[1]})",
            )
        if world.battery < 1:
            return _deny("battery_depleted", "no battery remains")
        if target == self.scenario.base:
            if world.battery < path.steps:
                return _deny(
                    "battery_insufficient",
                    f"need {path.steps} battery to reach base but only {world.battery} remains",
                )
            return _allow()
        return_plan = plan_path(belief, target, self.scenario.base)
        if return_plan is None:
            if current_risk >= self.scenario.risk_limit and cell.risk < current_risk:
                return _allow()
            return _deny(
                "no_safe_return",
                "no known risk-aware return route from that target",
            )
        needed = path.steps + return_plan.steps + self.scenario.return_reserve
        if world.battery < needed and not (
            current_risk >= self.scenario.risk_limit and cell.risk < current_risk
        ):
            return _deny(
                "battery_reserve",
                f"trip plus return needs {needed} battery, only {world.battery} available",
                f"navigate_to({self.scenario.base[0]}, {self.scenario.base[1]}) or charge",
            )
        return _allow()

    # -------------------------------------------------------------- missions
    def _authorize_rescue(self, world: GridWorld, belief: BeliefMap) -> SafetyDecision:
        if world.active_victim_at(world.pos) is None:
            return _deny("no_victim_here", "no survivor is at the current position")
        if world.kits <= 0:
            return _deny(
                "no_rescue_kits", "rescue kit inventory is empty", "return to base to restock"
            )
        current_risk = belief.risk_at(world.pos) or 0
        if current_risk >= self.scenario.risk_limit:
            return _deny(
                "unsafe_rescue",
                f"current cell risk {current_risk} is above the rescue limit",
                "evacuate first",
            )
        cost = self.scenario.rescue_battery_cost
        if world.battery < cost:
            return _deny("battery_depleted", "insufficient battery for rescue procedure")
        return_plan = plan_path(belief, world.pos, self.scenario.base)
        if return_plan is None:
            return _deny("no_safe_return", "no risk-aware route back to base is known")
        needed = cost + return_plan.steps + self.scenario.return_reserve
        if world.battery < needed:
            return _deny(
                "battery_reserve",
                f"rescue plus return needs {needed} battery, only {world.battery} available",
                f"navigate_to({self.scenario.base[0]}, {self.scenario.base[1]}) or charge",
            )
        return _allow()

    def _authorize_charge(self, world: GridWorld, belief: BeliefMap) -> SafetyDecision:
        if world.pos != self.scenario.base:
            return _deny("not_at_base", "charging is only possible at the base")
        if world.battery >= self.scenario.battery and world.kits >= world.max_kits:
            return _deny("already_full", "battery and rescue kits are already full")
        current_risk = belief.risk_at(world.pos) or 0
        if current_risk >= self.scenario.risk_limit:
            return _deny(
                "unsafe_base", f"base cell risk {current_risk} is too high for charging", "evacuate"
            )
        return _allow()

    def _authorize_evacuate(
        self,
        args: dict[str, object],
        world: GridWorld,
        belief: BeliefMap,
    ) -> SafetyDecision:
        current_risk = belief.risk_at(world.pos) or 0
        if current_risk < self.scenario.risk_limit:
            return _deny("not_in_danger", "current cell is already below the risk limit")
        if world.battery < 1:
            return _deny("battery_depleted", "no battery remains to evacuate")
        if plan_to_safety(belief, world.pos, max_steps=64) is None:
            return _deny(
                "no_safe_cell", "no known route to a lower-risk cell within the step budget"
            )
        return _allow()

    def _authorize_wait(self, world: GridWorld, belief: BeliefMap) -> SafetyDecision:
        current_risk = belief.risk_at(world.pos) or 0
        if current_risk >= self.scenario.risk_limit:
            return _deny(
                "unsafe_to_wait",
                "current cell is dangerous; evacuate instead of waiting",
                "evacuate()",
            )
        if world.steps_left < 1:
            return _deny("step_budget_exhausted", "no ticks remain")
        return _allow()
