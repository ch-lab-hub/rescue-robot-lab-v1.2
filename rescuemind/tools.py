"""Typed tool contracts and the single execution gateway to the simulator."""

from __future__ import annotations

import copy
from typing import Any

from .belief import BeliefMap
from .control import ControlChannel
from .errors import ToolError
from .memory import MemoryStore
from .models import Coord, ToolCall, ToolOutcome, ToolResult
from .planning import plan_path, plan_to_safety
from .safety import SafetyGovernor
from .sim.world import GridWorld

_DIRECTION_DELTAS: dict[str, Coord] = {
    "north": (0, -1),
    "south": (0, 1),
    "east": (1, 0),
    "west": (-1, 0),
}


def _function(
    name: str, description: str, properties: dict[str, Any], required: list[str]
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


TOOL_SPECS: list[dict[str, Any]] = [
    _function(
        "navigate_to",
        "Plan and follow a risk-aware route to a known floor cell. Executes up to "
        "max_steps ticks, replans nothing by itself, and stops early if the route "
        "is blocked, becomes unsafe, or the target is reached. Use evacuate() "
        "instead if your current cell is hazardous.",
        {
            "x": {"type": "integer", "description": "Target x coordinate."},
            "y": {"type": "integer", "description": "Target y coordinate."},
            "max_steps": {
                "type": "integer",
                "minimum": 1,
                "maximum": 30,
                "description": "Maximum ticks to spend in this call (default 8).",
            },
        },
        ["x", "y"],
    ),
    _function(
        "move",
        "Move exactly one cell in a cardinal direction. Prefer navigate_to for "
        "travel; move is useful for fine control when adjacent to a target.",
        {
            "direction": {
                "type": "string",
                "enum": ["north", "south", "east", "west"],
                "description": "Cardinal direction (north decreases y).",
            }
        },
        ["direction"],
    ),
    _function(
        "rescue_victim",
        "Run the three-step rescue procedure (life detection, supply drop, beacon) "
        "for the survivor at the current cell. Requires a rescue kit, safe current "
        "cell and enough battery for the procedure plus the return to base.",
        {},
        [],
    ),
    _function(
        "charge",
        "Dock at base, recharge the battery and restock rescue kits. Only valid at "
        "the base when the battery or kit inventory is not full.",
        {},
        [],
    ),
    _function(
        "evacuate",
        "When the current cell is above the risk limit, plan a route to the nearest "
        "known safe cell and move up to max_steps along it. Emergency use only.",
        {
            "max_steps": {
                "type": "integer",
                "minimum": 1,
                "maximum": 12,
                "description": "Maximum ticks to spend escaping (default 4).",
            }
        },
        [],
    ),
    _function(
        "wait",
        "Hold position for one tick so a hazard can decay. Never wait while the "
        "current cell is above the risk limit; evacuate instead.",
        {
            "reason": {
                "type": "string",
                "maxLength": 200,
                "description": "Short reason for waiting.",
            }
        },
        [],
    ),
    _function(
        "update_plan",
        "Record or revise a short plan (1-6 steps) for the operator and future "
        "turns. This does not move the robot.",
        {
            "steps": {
                "type": "array",
                "items": {"type": "string", "maxLength": 160},
                "minItems": 1,
                "maxItems": 6,
                "description": "Ordered concise plan steps.",
            }
        },
        ["steps"],
    ),
    _function(
        "remember",
        "Store a concise mission note in durable episodic memory for later turns "
        "or missions. Do not store secrets or speculative facts as observations.",
        {
            "note": {
                "type": "string",
                "minLength": 1,
                "maxLength": 600,
                "description": "Evidence-based note to remember.",
            },
            "importance": {
                "type": "number",
                "minimum": 0,
                "maximum": 1,
                "description": "Importance from 0 to 1 (default 0.6).",
            },
        },
        ["note"],
    ),
    _function(
        "query_memory",
        "Search durable memory for relevant reflections, prior notes or validated "
        "lessons. Use before deciding a non-trivial strategy or after a surprise.",
        {
            "query": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": "Keywords describing what to recall.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 5,
                "description": "Maximum results (default 3).",
            },
        },
        ["query"],
    ),
    _function(
        "finish_mission",
        "Finish successfully only after every reported survivor has been rescued. "
        "The safety governor rejects premature completion.",
        {
            "summary": {
                "type": "string",
                "maxLength": 500,
                "description": "Brief outcome summary for the operator.",
            }
        },
        [],
    ),
]

_TOOL_NAMES = frozenset(spec["function"]["name"] for spec in TOOL_SPECS)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _expect_keys(args: dict[str, Any], required: set[str], optional: set[str]) -> None:
    missing = required - set(args)
    extra = set(args) - required - optional
    if missing:
        raise ToolError("invalid_arguments", f"missing required argument(s): {sorted(missing)}")
    if extra:
        raise ToolError("invalid_arguments", f"unexpected argument(s): {sorted(extra)}")


def _expect_str(value: Any, name: str, *, min_len: int = 1, max_len: int = 500) -> str:
    if not isinstance(value, str):
        raise ToolError("invalid_arguments", f"{name} must be a string")
    cleaned = value.strip()
    if len(cleaned) < min_len:
        raise ToolError("invalid_arguments", f"{name} must not be empty")
    if len(cleaned) > max_len:
        raise ToolError("invalid_arguments", f"{name} exceeds {max_len} characters")
    return cleaned


class ToolRegistry:
    """Whitelist plus argument normalisation used before safety review."""

    @staticmethod
    def names() -> frozenset[str]:
        return _TOOL_NAMES

    @staticmethod
    def specs() -> list[dict[str, Any]]:
        return copy.deepcopy(TOOL_SPECS)

    @staticmethod
    def normalize(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in _TOOL_NAMES:
            raise ToolError("unknown_tool", f"tool {name!r} is not on the allow-list")
        if not isinstance(arguments, dict):
            raise ToolError("invalid_arguments", "tool arguments must be an object")
        args = dict(arguments)
        if name == "navigate_to":
            _expect_keys(args, {"x", "y"}, {"max_steps"})
            if not _is_int(args["x"]) or not _is_int(args["y"]):
                raise ToolError("invalid_arguments", "x and y must be integers")
            max_steps = args.get("max_steps", 8)
            if not _is_int(max_steps) or not 1 <= max_steps <= 30:
                raise ToolError("invalid_arguments", "max_steps must be an integer from 1 to 30")
            return {"x": args["x"], "y": args["y"], "max_steps": max_steps}
        if name == "move":
            _expect_keys(args, {"direction"}, set())
            direction = args["direction"]
            if not isinstance(direction, str) or direction not in _DIRECTION_DELTAS:
                raise ToolError("invalid_arguments", "direction must be north, south, east or west")
            return {"direction": direction}
        if name == "evacuate":
            _expect_keys(args, set(), {"max_steps"})
            max_steps = args.get("max_steps", 4)
            if not _is_int(max_steps) or not 1 <= max_steps <= 12:
                raise ToolError("invalid_arguments", "max_steps must be an integer from 1 to 12")
            return {"max_steps": max_steps}
        if name == "wait":
            _expect_keys(args, set(), {"reason"})
            reason = args.get("reason", "")
            if not isinstance(reason, str) or len(reason) > 200:
                raise ToolError("invalid_arguments", "reason must be a string up to 200 characters")
            return {"reason": reason.strip()}
        if name == "update_plan":
            _expect_keys(args, {"steps"}, set())
            steps = args["steps"]
            if not isinstance(steps, list) or not 1 <= len(steps) <= 6:
                raise ToolError("invalid_arguments", "steps must be a list of 1 to 6 strings")
            cleaned = [_expect_str(step, "plan step", max_len=160) for step in steps]
            return {"steps": cleaned}
        if name == "remember":
            _expect_keys(args, {"note"}, {"importance"})
            note = _expect_str(args["note"], "note", max_len=600)
            importance = args.get("importance", 0.6)
            if not _is_number(importance) or not 0.0 <= float(importance) <= 1.0:
                raise ToolError("invalid_arguments", "importance must be between 0 and 1")
            return {"note": note, "importance": float(importance)}
        if name == "query_memory":
            _expect_keys(args, {"query"}, {"limit"})
            query = _expect_str(args["query"], "query", max_len=200)
            limit = args.get("limit", 3)
            if not _is_int(limit) or not 1 <= limit <= 5:
                raise ToolError("invalid_arguments", "limit must be an integer from 1 to 5")
            return {"query": query, "limit": limit}
        if name == "finish_mission":
            _expect_keys(args, set(), {"summary"})
            summary = args.get("summary", "")
            if not isinstance(summary, str) or len(summary) > 500:
                raise ToolError(
                    "invalid_arguments", "summary must be a string up to 500 characters"
                )
            return {"summary": summary.strip()}
        _expect_keys(args, set(), set())
        return {}


class ToolExecutor:
    """Executes already-authorised tool calls against a single world instance."""

    def __init__(
        self,
        *,
        world: GridWorld,
        belief: BeliefMap,
        memory: MemoryStore,
        mission_id: str,
        run_id: str,
        governor: SafetyGovernor,
        control: ControlChannel,
    ) -> None:
        self.world = world
        self.belief = belief
        self.memory = memory
        self.mission_id = mission_id
        self.run_id = run_id
        self.governor = governor
        self.control = control
        self.plan: list[str] = []

    # ------------------------------------------------------------- execution
    def execute(self, call: ToolCall) -> ToolResult:
        start_tick = self.world.tick
        try:
            args = ToolRegistry.normalize(call.name, call.arguments)
            handler = getattr(self, f"_tool_{call.name}")
            result = handler(call, args)
            result.tick = self.world.tick
            self._refresh_if_needed(start_tick, result)
            return result
        except ToolError as exc:
            self._refresh_if_needed(start_tick, None)
            result = ToolResult(
                call_id=call.call_id,
                name=call.name,
                ok=False,
                code=exc.code,
                message=exc.message,
                tick=self.world.tick,
                outcome=ToolOutcome.NOOP
                if exc.code in {"already_there", "already_full"}
                else ToolOutcome.ERROR,
            )
            self._attach_runtime_data(result)
            return result

    def _refresh_if_needed(self, start_tick: int, result: ToolResult | None) -> None:
        if self.world.tick != start_tick or result is None:
            observation = self.world.observe()
            self.belief.update(observation)
        if result is not None:
            self._attach_runtime_data(result)

    def _attach_runtime_data(self, result: ToolResult) -> None:
        events = [{"kind": event.kind, "data": event.data} for event in self.world.drain_events()]
        if events:
            existing = result.data.get("world_events")
            if isinstance(existing, list):
                result.data["world_events"] = existing + events
            else:
                result.data["world_events"] = events
        result.data.update(
            {
                "tick": self.world.tick,
                "steps_left": self.world.steps_left,
                "position": list(self.world.pos),
                "battery": self.world.battery,
                "kits": self.world.kits,
                "command_complete": self.world.all_rescued,
                "comms_up": self.world.comms_up,
                "mission_status": self.world.status.value,
                "current_risk": self.world.risk_at(self.world.pos),
            }
        )

    def _success(
        self,
        call: ToolCall,
        message: str,
        data: dict[str, Any] | None = None,
        *,
        code: str = "ok",
        outcome: ToolOutcome = ToolOutcome.OK,
    ) -> ToolResult:
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            ok=True,
            code=code,
            message=message,
            data=dict(data or {}),
            tick=self.world.tick,
            outcome=outcome,
        )

    # ---------------------------------------------------------------- tools
    def _tool_move(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        delta = _DIRECTION_DELTAS[args["direction"]]
        dest = (self.world.pos[0] + delta[0], self.world.pos[1] + delta[1])
        self.world.move(dest)
        return self._success(
            call,
            f"moved {args['direction']} to {dest}",
            {"from": list(call_destination_origin(self.world.pos, delta)), "to": list(dest)},
        )

    def _tool_navigate_to(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        target = (args["x"], args["y"])
        if not self.belief.in_bounds(target):
            raise ToolError("out_of_bounds", f"target {target} is outside the map")
        if not self.belief.is_known_floor(target):
            raise ToolError("unknown_target", f"target {target} is not a known floor cell")
        if target == self.world.pos:
            return self._success(
                call,
                "already at the requested target",
                {"arrived": True, "steps_taken": 0, "target": list(target), "planned_path": []},
                code="already_there",
                outcome=ToolOutcome.NOOP,
            )
        plan = plan_path(self.belief, self.world.pos, target)
        if plan is None:
            hint = (
                " Use evacuate() if the current cell is hazardous."
                if self.world.risk_at(self.world.pos) >= self.governor.scenario.risk_limit
                else ""
            )
            raise ToolError(
                "path_not_found", f"no known risk-aware route to {target}.{hint}".rstrip()
            )
        planned = list(plan.path)
        return_steps: int | None
        if target == self.world.base:
            return_steps = 0
        else:
            return_plan = plan_path(self.belief, target, self.world.base)
            return_steps = return_plan.steps if return_plan is not None else None
        reserve = 0 if target == self.world.base else self.governor.scenario.return_reserve
        required = len(planned) + return_steps + reserve if return_steps is not None else None
        path_risk = max(
            (self.belief.risk_at(point) or 0 for point in planned),
            default=0,
        )
        certificate = {
            "kind": "navigate",
            "target": list(target),
            "planned_steps": len(planned),
            "max_known_risk_on_path": path_risk,
            "risk_limit": self.governor.scenario.risk_limit,
            "battery_available": self.world.battery,
            "return_steps_from_target": return_steps,
            "return_reserve": reserve,
            "battery_required": required,
            "battery_margin": (self.world.battery - required) if required is not None else None,
        }
        limit = args["max_steps"]
        steps_taken = 0
        inner_denials: list[dict[str, Any]] = []
        stopped_reason = ""
        for step in planned[:limit]:
            current = self.world.pos
            delta = (step[0] - current[0], step[1] - current[1])
            direction = next(
                (key for key, value in _DIRECTION_DELTAS.items() if value == delta), None
            )
            if direction is None:
                stopped_reason = "route_changed"
                break
            decision = self.governor.authorize_continuation(
                step,
                self.world,
                self.belief,
            )
            if not decision.allowed:
                inner_denials.append(decision.to_dict())
                stopped_reason = f"safety:{decision.code}"
                break
            try:
                self.world.move(step)
            except ToolError as exc:
                stopped_reason = exc.code
                break
            steps_taken += 1
            self.belief.update(self.world.observe())
            if self.world.pos == target:
                break
        arrived = self.world.pos == target
        data = {
            "target": list(target),
            "arrived": arrived,
            "steps_taken": steps_taken,
            "planned_steps": len(planned),
            "planned_path": [list(point) for point in planned],
            "stopped_reason": stopped_reason,
            "safety_denials": len(inner_denials),
            "inner_safety": inner_denials,
            "safety_certificate": certificate,
        }
        if steps_taken == 0 and inner_denials:
            return ToolResult(
                call_id=call.call_id,
                name=call.name,
                ok=False,
                code=str(inner_denials[0]["code"]),
                message=f"route was vetoed by the safety governor: {inner_denials[0]['reason']}",
                data=data,
                tick=self.world.tick,
                outcome=ToolOutcome.DENIED,
            )
        if steps_taken == 0 and stopped_reason:
            raise ToolError(stopped_reason, f"could not start route to {target}: {stopped_reason}")
        if arrived:
            message = f"arrived at {target} after {steps_taken} step(s)"
            outcome = ToolOutcome.OK
            code = "ok"
        else:
            tail = f" ({stopped_reason})" if stopped_reason else ""
            message = (
                f"moved {steps_taken} of {len(planned)} planned step(s) toward {target}; "
                f"now at {self.world.pos}{tail}"
            )
            if inner_denials:
                outcome = ToolOutcome.NOOP
                code = "safety_stop"
            else:
                outcome = ToolOutcome.NOOP if not stopped_reason else ToolOutcome.ERROR
                code = stopped_reason or "partial"
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            ok=True,
            code=code,
            message=message,
            data=data,
            tick=self.world.tick,
            outcome=outcome,
        )

    def _tool_rescue_victim(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        victim = self.world.active_victim_at(self.world.pos)
        if victim is None:
            raise ToolError("no_victim_here", "no unrescued survivor is at the current cell")
        rescued = self.world.rescue_current()
        self.belief.mark_rescued(rescued.id)
        scenario = self.governor.scenario
        return_plan = plan_path(self.belief, self.world.pos, scenario.base)
        return_steps = return_plan.steps if return_plan is not None else None
        required = (
            scenario.rescue_battery_cost + return_steps + scenario.return_reserve
            if return_steps is not None
            else None
        )
        certificate = {
            "kind": "rescue",
            "victim_id": rescued.id,
            "cell_risk": self.belief.risk_at(self.world.pos),
            "risk_limit": scenario.risk_limit,
            "battery_available_before": self.world.battery + scenario.rescue_battery_cost,
            "battery_required": required,
            "return_steps_from_target": return_steps,
            "return_reserve": scenario.return_reserve,
            "battery_margin": (
                self.world.battery - return_steps - scenario.return_reserve
                if return_steps is not None
                else None
            ),
        }
        return self._success(
            call,
            f"rescued {rescued.id} at {(rescued.x, rescued.y)}; {self.world.kits} kit(s) remain",
            {
                "victim_id": rescued.id,
                "triage": rescued.triage,
                "rescued_count": self.world.rescued_count,
                "all_rescued": self.world.all_rescued,
                "safety_certificate": certificate,
            },
        )

    def _tool_charge(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        self.world.charge()
        return self._success(
            call,
            f"recharged to {self.world.battery} and restocked {self.world.kits} rescue kit(s)",
            {"battery": self.world.battery, "kits": self.world.kits},
        )

    def _tool_evacuate(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        risk = self.belief.risk_at(self.world.pos) or 0
        if risk < self.governor.scenario.risk_limit:
            raise ToolError("not_in_danger", "current cell is already below the risk limit")
        plan = plan_to_safety(self.belief, self.world.pos, max_steps=64)
        if plan is None:
            raise ToolError("no_safe_cell", "no known route to a lower-risk cell was found")
        planned = list(plan.path)
        steps_taken = 0
        stopped_reason = ""
        for step in planned[: args["max_steps"]]:
            try:
                self.world.move(step)
            except ToolError as exc:
                stopped_reason = exc.code
                break
            steps_taken += 1
            self.belief.update(self.world.observe())
            if (self.belief.risk_at(self.world.pos) or 0) < self.governor.scenario.risk_limit:
                break
        safe = (self.belief.risk_at(self.world.pos) or 0) < self.governor.scenario.risk_limit
        data = {
            "steps_taken": steps_taken,
            "planned_steps": len(planned),
            "safe": safe,
            "current_risk": self.belief.risk_at(self.world.pos),
            "planned_path": [list(point) for point in planned],
            "stopped_reason": stopped_reason,
        }
        if steps_taken == 0 and stopped_reason:
            raise ToolError(stopped_reason, f"evacuation could not start: {stopped_reason}")
        if safe:
            return self._success(call, f"evacuated {steps_taken} step(s) to a safer cell", data)
        return self._success(
            call,
            f"moved {steps_taken} step(s) toward safety; current risk is {data['current_risk']}",
            data,
            code="partial",
            outcome=ToolOutcome.NOOP,
        )

    def _tool_wait(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        self.world.wait()
        reason = args.get("reason") or "no reason supplied"
        return self._success(call, f"waited one tick ({reason})", {})

    def _tool_update_plan(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        self.plan = list(args["steps"])
        return self._success(call, "plan recorded", {"plan": self.plan}, outcome=ToolOutcome.NOOP)

    def _tool_remember(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        try:
            episode_id = self.memory.add_episode(
                mission_id=self.mission_id,
                run_id=self.run_id,
                kind="agent_note",
                text=args["note"],
                tick=self.world.tick,
                importance=args["importance"],
                tags=("agent_note", "llm"),
            )
        except Exception as exc:  # pragma: no cover - defensive boundary
            raise ToolError("memory_error", f"could not store memory: {exc}") from exc
        return self._success(
            call,
            "note stored in durable memory",
            {"episode_id": episode_id},
            outcome=ToolOutcome.NOOP,
        )

    def _tool_query_memory(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        try:
            hits = self.memory.search(args["query"], limit=args["limit"], mission_id=None)
        except Exception as exc:  # pragma: no cover - defensive boundary
            raise ToolError("memory_error", f"could not search memory: {exc}") from exc
        return self._success(
            call,
            f"found {len(hits)} memory item(s)",
            {"results": [hit.to_dict() for hit in hits]},
            outcome=ToolOutcome.NOOP,
        )

    def _tool_finish_mission(self, call: ToolCall, args: dict[str, Any]) -> ToolResult:
        self.world.finish_mission()
        summary = args.get("summary") or "all reported survivors rescued"
        return self._success(
            call,
            f"mission completed: {summary}",
            {"summary": summary, "status": self.world.status.value},
        )


def call_destination_origin(destination: Coord, delta: Coord) -> Coord:
    """Recover the origin cell after a move (used only for result metadata)."""

    return (destination[0] - delta[0], destination[1] - delta[1])
