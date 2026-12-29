"""Mission kernel: observe -> deliberate -> authorize -> execute -> reflect."""

from __future__ import annotations

import contextlib
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .belief import BeliefMap
from .brain_helpers import compact_context, compact_result
from .brains import BrainContext, BrainRouter
from .config import Settings
from .control import ControlChannel
from .errors import LLMError, RescueMindError, ToolError
from .memory import Checkpoint, MemoryStore
from .models import (
    MissionStatus,
    RunMetrics,
    Scenario,
    TokenUsage,
    ToolCall,
    ToolOutcome,
    ToolResult,
    new_id,
)
from .reflection import generate_reflection, heuristic_reflection
from .safety import SafetyGovernor
from .sim.world import GridWorld
from .tools import ToolExecutor, ToolRegistry
from .tracing import TraceRecorder

_UI_EVENT_TYPES = frozenset(
    {
        "mission_started",
        "mission_resumed",
        "brain_decision",
        "brain_error",
        "tool_result",
        "tool_rejected",
        "safety_decision",
        "world_event",
        "reflection",
        "memory_error",
        "mission_finished",
    }
)


class MissionRunner:
    """Runs one mission, or resumes one from a durable checkpoint."""

    def __init__(
        self,
        *,
        scenario: Scenario,
        settings: Settings,
        memory: MemoryStore | None = None,
        trace_path: str | Path | None = None,
        control: ControlChannel | None = None,
        brain_router: BrainRouter | None = None,
        llm_client: Any | None = None,
        mission_id: str | None = None,
        checkpoint: Checkpoint | None = None,
        observer: Callable[[dict[str, Any]], None] | None = None,
        step_delay_s: float = 0.0,
    ) -> None:
        self.scenario = scenario
        self.settings = settings
        self.control = control or ControlChannel()
        self.observer = observer
        self.step_delay_s = max(0.0, min(5.0, float(step_delay_s)))
        self._trace_path = trace_path
        self.router = brain_router or BrainRouter(scenario, settings, client=llm_client)
        self.memory = memory if memory is not None else MemoryStore(settings.memory_path)
        self._owns_memory = memory is None
        self.mission_id = (
            checkpoint.mission_id if checkpoint is not None else (mission_id or new_id("msn"))
        )
        self.run_id = new_id("run")
        self.trace: TraceRecorder | None = None
        self._resumed = checkpoint is not None
        self._run_started_monotonic = time.monotonic()
        self._ui_events: deque[dict[str, Any]] = deque(maxlen=180)
        self._recent_results: list[dict[str, Any]] = []
        self._safety_denials = 0
        self._tool_errors = 0
        self._invalid_tool_calls = 0
        self._fallbacks = 0
        self._llm_usage = TokenUsage()
        self._last_thought = ""
        self._last_brain_used = self.router.primary_name
        self._last_fallback_reason: str | None = None
        self._reflection = ""
        self._final_metrics: RunMetrics | None = None
        self._current_route: list[list[int]] = []
        self._paused_notified = False
        self._finalized = False
        self.invalidated = False
        try:
            if checkpoint is not None:
                self._init_from_checkpoint(checkpoint)
            else:
                self._init_new()
            self.trace = TraceRecorder(trace_path, mission_id=self.mission_id, run_id=self.run_id)
            self._announce_start(checkpoint)
            self._notify()
        except Exception:
            if self.trace is not None:
                self.trace.close()
            if self._owns_memory:
                self.memory.close()
            raise

    # ------------------------------------------------------------- lifecycle
    def _init_new(self) -> None:
        self.world = GridWorld(self.scenario)
        self.belief = self._new_belief()
        observation = self.world.observe()
        self.belief.update(observation)
        self.decisions = 0
        self._last_progress_tick = 0
        self._setup_runtime()

    def _init_from_checkpoint(self, checkpoint: Checkpoint) -> None:
        state = checkpoint.state
        if state.get("version") != 1:
            raise RescueMindError("unsupported checkpoint version")
        if state.get("scenario_name") != self.scenario.name:
            raise RescueMindError(
                f"checkpoint belongs to scenario {state.get('scenario_name')!r}, not {self.scenario.name!r}"
            )
        stored_scenario = state.get("scenario")
        if isinstance(stored_scenario, dict) and stored_scenario != self.scenario.to_dict():
            raise RescueMindError(
                "checkpoint scenario definition does not match the loaded scenario"
            )
        try:
            self.world = GridWorld.from_state(self.scenario, state["world"])
            self.belief = BeliefMap.from_state(
                {
                    "width": self.scenario.width,
                    "height": self.scenario.height,
                    "base": list(self.scenario.base),
                    "expected_victims": self.scenario.expected_victims,
                    "sensor_radius": self.scenario.sensor_radius,
                    "risk_limit": self.scenario.risk_limit,
                },
                state["belief"],
            )
            self.decisions = int(state.get("decisions", 0))
            self._last_progress_tick = int(state.get("last_progress_tick", 0))
            self._recent_results = list(state.get("recent_results", []))[-8:]
            self._safety_denials = int(state.get("safety_denials", 0))
            self._tool_errors = int(state.get("tool_errors", 0))
            self._invalid_tool_calls = int(state.get("invalid_tool_calls", 0))
            self._fallbacks = int(state.get("fallbacks", 0))
            self._last_thought = str(state.get("last_thought", ""))
            self._last_brain_used = str(state.get("last_brain_used", self.router.primary_name))
            self._last_fallback_reason = state.get("last_fallback_reason")
            usage = state.get("llm_usage", {})
            if isinstance(usage, dict):
                self._llm_usage = TokenUsage(
                    prompt_tokens=int(usage.get("prompt_tokens", 0)),
                    completion_tokens=int(usage.get("completion_tokens", 0)),
                    total_tokens=int(usage.get("total_tokens", 0)),
                    requests=int(usage.get("requests", 0)),
                    retries=int(usage.get("retries", 0)),
                )
            self._setup_runtime()
            self.executor.plan = [str(step) for step in state.get("plan", [])][:6]
            self._current_route = [
                [int(point[0]), int(point[1])]
                for point in state.get("current_route", [])
                if isinstance(point, (list, tuple)) and len(point) == 2
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise RescueMindError(f"invalid checkpoint data: {exc}") from exc
        if self.world.terminal:
            raise RescueMindError("checkpoint belongs to an already finished mission")

    def _new_belief(self) -> BeliefMap:
        return BeliefMap(
            width=self.scenario.width,
            height=self.scenario.height,
            base=self.scenario.base,
            expected_victims=self.scenario.expected_victims,
            sensor_radius=self.scenario.sensor_radius,
            risk_limit=self.scenario.risk_limit,
        )

    def _setup_runtime(self) -> None:
        self.governor = SafetyGovernor(self.scenario, self.control)
        self.executor = ToolExecutor(
            world=self.world,
            belief=self.belief,
            memory=self.memory,
            mission_id=self.mission_id,
            run_id=self.run_id,
            governor=self.governor,
            control=self.control,
        )

    def _announce_start(self, checkpoint: Checkpoint | None) -> None:
        self.memory.upsert_mission(
            mission_id=self.mission_id,
            run_id=self.run_id,
            scenario=self.scenario.name,
            brain=self.router.primary_name,
            goal=self.scenario.goal,
            status="running",
        )
        if checkpoint is None:
            self._trace(
                "mission_started",
                0,
                {
                    "scenario": self.scenario.name,
                    "title": self.scenario.title,
                    "difficulty": self.scenario.difficulty,
                    "goal": self.scenario.goal,
                    "brain": self.router.primary_name,
                    "requested_brain": self.router.requested_name,
                    "seed": self.scenario.seed,
                    "expected_victims": self.scenario.expected_victims,
                },
            )
        else:
            self._trace(
                "mission_resumed",
                self.world.tick,
                {
                    "scenario": self.scenario.name,
                    "brain": self.router.primary_name,
                    "requested_brain": self.router.requested_name,
                    "checkpoint_run_id": checkpoint.run_id,
                    "checkpoint_updated_at": checkpoint.updated_at,
                    "expected_victims": self.scenario.expected_victims,
                },
            )
        self._log_pending_world_events()
        if self.settings.log_observations:
            self._emit_observation_log()
        self._trace(
            "checkpoint",
            self.world.tick,
            {
                "tick": self.world.tick,
                "decision": self.decisions,
                "phase": "resumed" if checkpoint else "initial",
            },
        )

    def close(self) -> None:
        if self.trace is not None:
            self.trace.close()
        if self._owns_memory:
            self.memory.close()

    # ------------------------------------------------------------------ trace
    def _trace(self, event_type: str, tick: int, data: dict[str, Any]) -> dict[str, Any]:
        assert self.trace is not None
        record = self.trace.emit(event_type, tick, data)
        include = event_type in _UI_EVENT_TYPES
        if event_type == "safety_decision" and data.get("allowed") is True:
            include = False
        if include:
            self._ui_events.append(self._ui_public_record(record))
        return record

    def _safe_trace(self, event_type: str, tick: int, data: dict[str, Any]) -> None:
        with contextlib.suppress(Exception):
            if self.trace is not None:
                self._trace(event_type, tick, data)

    @staticmethod
    def _ui_public_record(record: dict[str, Any]) -> dict[str, Any]:
        event_type = record["type"]
        data = record["data"]
        selected: dict[str, Any] = {}
        if event_type == "brain_decision":
            selected = {
                "decision": data.get("decision"),
                "brain": data.get("brain"),
                "requested_brain": data.get("requested_brain"),
                "fallback_reason": data.get("fallback_reason"),
                "thought": data.get("thought", ""),
                "plan": data.get("plan", []),
                "calls": [
                    {"call_id": call.get("call_id"), "name": call.get("name")}
                    for call in data.get("calls", [])
                    if isinstance(call, dict)
                ],
            }
        elif event_type == "tool_result":
            raw_data = data.get("data") if isinstance(data.get("data"), dict) else {}
            selected = {
                "call_id": data.get("call_id"),
                "name": data.get("name"),
                "ok": data.get("ok"),
                "outcome": data.get("outcome"),
                "code": data.get("code"),
                "message": data.get("message"),
                "data": {
                    key: raw_data[key]
                    for key in (
                        "position",
                        "battery",
                        "kits",
                        "steps_taken",
                        "arrived",
                        "target",
                        "current_risk",
                        "safety_denials",
                    )
                    if key in raw_data
                },
            }
        elif event_type in {"tool_rejected", "safety_decision", "brain_error", "memory_error"}:
            selected = {
                key: data[key]
                for key in ("call_id", "name", "allowed", "code", "message", "reason", "hints")
                if key in data
            }
        elif event_type == "world_event":
            selected = {"kind": data.get("kind"), "data": data.get("data", {})}
        elif event_type in {"mission_started", "mission_resumed"}:
            selected = {
                key: data[key]
                for key in (
                    "scenario",
                    "title",
                    "goal",
                    "brain",
                    "requested_brain",
                    "expected_victims",
                )
                if key in data
            }
        elif event_type == "reflection":
            selected = {"text": data.get("text"), "source": data.get("source")}
        elif event_type == "mission_finished":
            selected = {
                "status": data.get("status"),
                "reason": data.get("reason"),
                "metrics": data.get("metrics", {}),
            }
        return {
            "seq": record["seq"],
            "t_ms": record["t_ms"],
            "tick": record["tick"],
            "type": event_type,
            "data": selected,
        }

    def _log_pending_world_events(self) -> None:
        for event in self.world.drain_events():
            self._trace("world_event", self.world.tick, {"kind": event.kind, "data": event.data})

    def _emit_observation_log(self) -> None:
        self._trace(
            "observation",
            self.world.tick,
            {
                "tick": self.world.tick,
                "position": [self.world.pos[0], self.world.pos[1]],
                "battery": self.world.battery,
                "kits": self.world.kits,
                "known_cells": len(self.belief.cells),
                "explored_percent": round(self.belief.explored_ratio() * 100.0, 2),
                "command_complete": self.world.all_rescued,
                "comms_up": self.world.comms_up,
            },
        )

    # ------------------------------------------------------------- observation
    def _observe(self) -> Any:
        observation = self.world.observe()
        self.belief.update(observation)
        self._log_pending_world_events()
        if self.settings.log_observations:
            self._emit_observation_log()
        return observation

    def _build_context(self, observation: Any) -> BrainContext:
        memories: list[dict[str, Any]] = []
        try:
            query = f"{self.scenario.name} {self.scenario.difficulty} rescue hazard battery"
            memories = [hit.to_dict() for hit in self.memory.search(query, limit=3)]
        except Exception:
            memories = []
        display_thoughts = tuple(dict(item) for item in self._recent_results[-6:])
        return BrainContext(
            scenario=self.scenario,
            belief=self.belief,
            tick=self.world.tick,
            steps_left=self.world.steps_left,
            battery=self.world.battery,
            kits=self.world.kits,
            position=self.world.pos,
            current_risk=self.world.risk_at(self.world.pos),
            command_complete=bool(observation.command_complete),
            comms_up=bool(observation.comms_up),
            plan=tuple(self.executor.plan),
            recent_results=display_thoughts,
            memories=tuple(memories),
        )

    # ------------------------------------------------------------------- run
    def run(self) -> RunMetrics:
        error: BaseException | None = None
        try:
            self._loop()
        except KeyboardInterrupt as exc:
            error = exc
            if not self.world.terminal:
                self.world.abort("operator_interrupt")
        except LLMError as exc:
            error = exc
            self._safe_trace(
                "brain_error", self.world.tick, {"message": f"llm_error: {exc}", "fatal": True}
            )
            if not self.world.terminal:
                self.world.abort("brain_error")
        except Exception as exc:
            error = exc
            self._safe_trace(
                "brain_error",
                self.world.tick,
                {"message": f"internal_error: {type(exc).__name__}: {exc}", "fatal": True},
            )
            if not self.world.terminal:
                self.world.abort("internal_error")
        finally:
            self._finalize()
        if error is not None:
            raise error
        assert self._final_metrics is not None
        return self._final_metrics

    def _loop(self) -> None:
        while True:
            if self.control.estop:
                if not self.world.terminal:
                    self.world.abort(self.control.stop_reason or "operator_estop")
                break
            if self.control.stop_requested:
                if not self.world.terminal:
                    self.world.abort(self.control.stop_reason or "operator_stop")
                break
            if self.control.paused:
                if not self._paused_notified:
                    self._paused_notified = True
                    self._notify()
                time.sleep(0.05)
                continue
            self._paused_notified = False
            if self.world.terminal:
                break
            if self.world.tick >= self.scenario.max_steps:
                self.world.abort("step_budget_exhausted")
                break
            if self.decisions >= self.settings.max_decisions:
                self.world.abort("decision_budget_exhausted")
                break
            if self.world.tick - self._last_progress_tick >= self.settings.stall_ticks:
                self.world.abort("no_progress")
                break

            observation = self._observe()
            context = self._build_context(observation)
            routed = self.router.decide(context)
            self.decisions += 1
            self._last_brain_used = routed.brain_used
            self._last_fallback_reason = routed.fallback_reason
            if routed.fallback_reason:
                self._fallbacks += 1
            if routed.llm_usage is not None:
                self._llm_usage.add(routed.llm_usage)

            calls = list(routed.response.calls[:6])
            call_ids = [f"c{self.decisions:03d}-{index}" for index in range(len(calls))]
            if routed.response.plan:
                self.executor.plan = list(routed.response.plan)[:6]
            thought = routed.response.text.strip()
            persisted_thought = thought if self.settings.trace_reasoning else ""
            self._last_thought = persisted_thought
            planned = [
                {
                    "call_id": call_id,
                    "name": call.name,
                    "arguments": dict(call.arguments),
                }
                for call_id, call in zip(call_ids, calls, strict=True)
            ]
            self._trace(
                "brain_decision",
                self.world.tick,
                {
                    "decision": self.decisions,
                    "brain": routed.brain_used,
                    "requested_brain": self.router.requested_name,
                    "fallback_reason": routed.fallback_reason,
                    "thought": persisted_thought[:1200],
                    "plan": list(self.executor.plan),
                    "calls": planned,
                    "llm_usage": routed.llm_usage.to_dict()
                    if routed.llm_usage is not None
                    else None,
                    "context": compact_context(context),
                },
            )
            if not calls:
                self._trace(
                    "brain_error",
                    self.world.tick,
                    {"message": "brain returned no tool calls", "fatal": True},
                )
                self.world.abort("brain_no_action")
                break

            self._execute_calls(calls, planned)
            if self.world.terminal:
                break
            self._save_checkpoint()
            self._notify()
            self._delay()

    def _delay(self) -> None:
        if self.step_delay_s <= 0:
            return
        end = time.monotonic() + self.step_delay_s
        while time.monotonic() < end and not self.control.should_stop() and not self.control.paused:
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))

    def _execute_calls(
        self,
        calls: list[Any],
        planned: list[dict[str, Any]],
    ) -> None:
        assert len(calls) == len(planned)
        pending: dict[str, str] = {
            str(item["call_id"]): str(call.name) for call, item in zip(calls, planned, strict=True)
        }
        try:
            self._execute_calls_inner(calls, planned, pending)
        except Exception:
            for pending_id, pending_name in list(pending.items()):
                self._safe_trace(
                    "tool_rejected",
                    self.world.tick,
                    {
                        "call_id": pending_id,
                        "name": pending_name,
                        "code": "internal_error",
                        "message": "not executed because of an internal error",
                    },
                )
            raise

    def _execute_calls_inner(
        self,
        calls: list[Any],
        planned: list[dict[str, Any]],
        pending: dict[str, str],
    ) -> None:
        skip_reason = ""
        skip_code = ""
        for _index, (raw, plan_item) in enumerate(zip(calls, planned, strict=True)):
            call_id = str(plan_item["call_id"])
            if skip_reason:
                self._reject_call(call_id, raw.name, skip_code, skip_reason)
                pending.pop(call_id, None)
                continue
            if self.control.estop or self.control.stop_requested:
                skip_code = "operator_estop" if self.control.estop else "operator_stop"
                skip_reason = "not executed because the operator stopped the mission"
                self._reject_call(call_id, raw.name, skip_code, skip_reason)
                pending.pop(call_id, None)
                continue
            if self.control.paused:
                skip_code = "operator_paused"
                skip_reason = "not executed because the mission is paused"
                self._reject_call(call_id, raw.name, skip_code, skip_reason)
                pending.pop(call_id, None)
                continue
            if self.world.terminal or self.world.tick >= self.scenario.max_steps:
                skip_code = "mission_terminal" if self.world.terminal else "step_budget_exhausted"
                skip_reason = "not executed because the mission is no longer runnable"
                self._reject_call(call_id, raw.name, skip_code, skip_reason)
                pending.pop(call_id, None)
                continue
            try:
                normalized = ToolRegistry.normalize(raw.name, raw.arguments)
            except ToolError as exc:
                self._invalid_tool_calls += 1
                self._tool_errors += 1
                self._reject_call(call_id, raw.name, exc.code, exc.message)
                pending.pop(call_id, None)
                skip_code = "not_executed"
                skip_reason = f"skipped after invalid call {call_id}: {exc.code}"
                continue
            call = ToolCall(call_id=call_id, name=raw.name, arguments=normalized)
            tick = self.world.tick
            self._trace(
                "tool_request",
                tick,
                {"call_id": call_id, "name": call.name, "arguments": normalized},
            )
            decision = self.governor.authorize(call, self.world, self.belief)
            self._trace(
                "safety_decision",
                tick,
                {
                    "call_id": call_id,
                    "name": call.name,
                    "allowed": decision.allowed,
                    "code": decision.code,
                    "reason": decision.reason,
                    "hints": list(decision.hints),
                },
            )
            if not decision.allowed:
                self._safety_denials += 1
                data = {"safety_denied": True, "hints": list(decision.hints)}
                result = ToolResult(
                    call_id=call_id,
                    name=call.name,
                    ok=False,
                    code=decision.code,
                    message=decision.reason,
                    data=data,
                    tick=tick,
                    outcome=ToolOutcome.DENIED,
                )
                self._trace(
                    "tool_result",
                    tick,
                    {
                        "call_id": call_id,
                        "name": call.name,
                        "ok": False,
                        "outcome": result.outcome.value,
                        "code": result.code,
                        "message": result.message,
                        "data": data,
                    },
                )
                self._push_recent(result.to_dict())
                pending.pop(call_id, None)
                skip_code = "skipped_after_denial"
                skip_reason = f"skipped because {call_id} was denied: {decision.code}"
                continue

            before = self._progress_fingerprint()
            try:
                result = self.executor.execute(call)
            except Exception as exc:
                pending.pop(call_id, None)
                self._trace(
                    "tool_result",
                    tick,
                    {
                        "call_id": call_id,
                        "name": call.name,
                        "ok": False,
                        "outcome": ToolOutcome.ERROR.value,
                        "code": "internal_error",
                        "message": "tool execution raised an internal error",
                        "data": {"internal_error": f"{type(exc).__name__}: {str(exc)[:300]}"},
                    },
                )
                raise
            result_tick = self.world.tick
            result_data = dict(result.data)
            self._trace(
                "tool_result",
                result_tick,
                {
                    "call_id": call_id,
                    "name": call.name,
                    "ok": result.ok,
                    "outcome": result.outcome.value,
                    "code": result.code,
                    "message": result.message,
                    "data": result_data,
                },
            )
            world_events = result_data.get("world_events", [])
            if isinstance(world_events, list):
                for event in world_events:
                    if isinstance(event, dict):
                        self._trace(
                            "world_event",
                            result_tick,
                            {"kind": event.get("kind", "unknown"), "data": event.get("data", {})},
                        )
            inner_denials = int(result_data.get("safety_denials", 0) or 0)
            self._safety_denials += inner_denials
            if not result.ok:
                if not (result.outcome is ToolOutcome.DENIED and inner_denials > 0):
                    self._tool_errors += 1
            elif result.outcome is ToolOutcome.ERROR:
                self._tool_errors += 1
            self._push_recent(result.to_dict())
            pending.pop(call_id, None)
            if call.name in {"navigate_to", "evacuate"} and isinstance(
                result_data.get("planned_path"), list
            ):
                self._current_route = [
                    [int(point[0]), int(point[1])]
                    for point in result_data["planned_path"]
                    if isinstance(point, (list, tuple)) and len(point) == 2
                ]
            elif call.name in {"move", "rescue_victim", "charge", "finish_mission", "wait"}:
                self._current_route = []
            if self._progressed(before):
                self._last_progress_tick = max(self._last_progress_tick, result_tick)

            if result.name == "finish_mission" and result.ok:
                skip_code = "mission_terminal"
                skip_reason = f"skipped after {call_id} finished the mission"
                continue
            if result.outcome in {ToolOutcome.DENIED, ToolOutcome.ERROR} or not result.ok:
                skip_code = "not_executed"
                skip_reason = f"skipped after {call_id} failed with {result.code}"
                continue
            if call.name in {"navigate_to", "evacuate"}:
                completed = bool(result_data.get("arrived", result_data.get("safe", False)))
                already_there = result.code == "already_there"
                if not completed and not already_there:
                    skip_code = "not_executed"
                    skip_reason = f"skipped because {call_id} stopped before reaching its target"
                    continue

    def _reject_call(self, call_id: str, name: str, code: str, message: str) -> None:
        self._trace(
            "tool_rejected",
            self.world.tick,
            {"call_id": call_id, "name": name, "code": code, "message": message},
        )
        self._push_recent(
            {
                "name": name,
                "ok": False,
                "code": code,
                "message": message,
                "data": {},
            }
        )

    def _push_recent(self, result: dict[str, Any]) -> None:
        self._recent_results.append(compact_result(result))
        self._recent_results = self._recent_results[-8:]

    def _progress_fingerprint(self) -> tuple[int, int, int, int]:
        return (
            len(self.belief.cells),
            self.belief.rescued_count,
            self.world.battery,
            self.world.kits,
        )

    def _progressed(self, before: tuple[int, int, int, int]) -> bool:
        cells, rescued, battery, kits = before
        return (
            len(self.belief.cells) > cells
            or self.belief.rescued_count > rescued
            or self.world.battery > battery
            or self.world.kits > kits
        )

    # ------------------------------------------------------------ checkpointing
    def checkpoint_state(self) -> dict[str, Any]:
        return {
            "version": 1,
            "scenario_name": self.scenario.name,
            "scenario": self.scenario.to_dict(),
            "world": self.world.to_state(),
            "belief": self.belief.to_state(),
            "decisions": self.decisions,
            "last_progress_tick": self._last_progress_tick,
            "recent_results": list(self._recent_results[-8:]),
            "plan": list(self.executor.plan),
            "llm_usage": self._llm_usage.to_dict(),
            "safety_denials": self._safety_denials,
            "tool_errors": self._tool_errors,
            "invalid_tool_calls": self._invalid_tool_calls,
            "fallbacks": self._fallbacks,
            "last_thought": self._last_thought,
            "last_brain_used": self._last_brain_used,
            "last_fallback_reason": self._last_fallback_reason,
            "previous_run_id": self.run_id,
            "current_route": list(self._current_route),
        }

    def _save_checkpoint(self) -> None:
        try:
            self.memory.save_checkpoint(
                mission_id=self.mission_id,
                run_id=self.run_id,
                state=self.checkpoint_state(),
            )
            self._trace(
                "checkpoint",
                self.world.tick,
                {"tick": self.world.tick, "decision": self.decisions, "phase": "decision"},
            )
        except Exception as exc:  # pragma: no cover - storage failure boundary
            self._trace(
                "memory_error",
                self.world.tick,
                {"message": f"checkpoint failed: {type(exc).__name__}: {exc}"},
            )

    # --------------------------------------------------------------- metrics
    def _build_metrics(self) -> RunMetrics:
        total_priority = sum(victim.triage for victim in self.world.victims.values())
        rescued_priority = sum(
            victim.triage for victim in self.world.victims.values() if victim.rescued
        )
        expected = len(self.world.victims)
        rescued = self.world.rescued_count
        return RunMetrics(
            mission_id=self.mission_id,
            run_id=self.run_id,
            scenario=self.scenario.name,
            brain_requested=self.settings.brain.value,
            brain_resolved=self.router.primary_name,
            status=self.world.status.value,
            finish_reason=self.world.finish_reason or "unknown",
            ticks=self.world.tick,
            decisions=self.decisions,
            expected_victims=expected,
            rescued=rescued,
            rescue_rate=round(rescued / expected, 4) if expected else 0.0,
            priority_score=rescued_priority,
            priority_rescue_rate=round(rescued_priority / total_priority, 4)
            if total_priority
            else 0.0,
            path_steps=self.world.path_steps,
            battery_used=self.world.energy_spent,
            recharges=self.world.recharges,
            hazard_exposures=self.world.hazard_exposures,
            safety_denials=self._safety_denials,
            tool_errors=self._tool_errors,
            fallbacks=self._fallbacks,
            llm_calls=self._llm_usage.requests,
            elapsed_ms=int((time.monotonic() - self._run_started_monotonic) * 1000),
            tokens=self._llm_usage.to_dict(),
        )

    def _finalize(self) -> None:
        if self._finalized:
            return
        if not self.world.terminal:
            if self.control.estop:
                reason = self.control.stop_reason or "operator_estop"
            elif self.control.stop_requested:
                reason = self.control.stop_reason or "operator_stop"
            elif self.world.tick >= self.scenario.max_steps:
                reason = "step_budget_exhausted"
            elif self.decisions >= self.settings.max_decisions:
                reason = "decision_budget_exhausted"
            elif self.world.tick - self._last_progress_tick >= self.settings.stall_ticks:
                reason = "no_progress"
            else:
                reason = "interrupted"
            self.world.abort(reason)
        self._log_pending_world_events()
        metrics = self._build_metrics()
        reflection = heuristic_reflection(self.scenario.name, metrics)
        if self.settings.reflect_with_llm and self.router.primary_name == "llm":
            try:
                reflection = generate_reflection(
                    self.scenario.name,
                    metrics,
                    client=self.router.llm_client,
                    use_llm=True,
                    comms_up=self.world.comms_up,
                )
            except Exception:
                reflection = heuristic_reflection(self.scenario.name, metrics)
        if reflection.usage is not None:
            self._llm_usage.add(reflection.usage)
            metrics = self._build_metrics()
        self._reflection = reflection.text
        self._final_metrics = metrics
        try:
            self.memory.add_reflection(
                mission_id=self.mission_id,
                text=reflection.text,
                tags=list(reflection.tags),
                source=reflection.source,
            )
        except Exception as exc:  # pragma: no cover - storage failure boundary
            self._safe_trace(
                "memory_error",
                self.world.tick,
                {"message": f"reflection storage failed: {type(exc).__name__}: {exc}"},
            )
        self._safe_trace(
            "reflection",
            self.world.tick,
            {
                "text": reflection.text,
                "tags": list(reflection.tags),
                "source": reflection.source,
            },
        )
        summary = (
            f"{metrics.rescued}/{metrics.expected_victims} survivors rescued; "
            f"status={metrics.status}; reason={metrics.finish_reason}; "
            f"ticks={metrics.ticks}; decisions={metrics.decisions}"
        )
        try:
            self.memory.finish_mission(
                mission_id=self.mission_id,
                status=metrics.status,
                metrics=metrics.to_dict(),
                summary=summary,
            )
            if metrics.status == MissionStatus.COMPLETED.value:
                self.memory.delete_checkpoint(self.mission_id)
        except Exception as exc:  # pragma: no cover - storage failure boundary
            self._safe_trace(
                "memory_error",
                self.world.tick,
                {"message": f"mission finalization storage failed: {type(exc).__name__}: {exc}"},
            )
        try:
            self._trace(
                "mission_finished",
                self.world.tick,
                {
                    "status": metrics.status,
                    "reason": metrics.finish_reason,
                    "metrics": metrics.to_dict(),
                },
            )
        finally:
            if self.trace is not None:
                self.trace.close()
        self._finalized = True
        self._notify(final=True)

    # --------------------------------------------------------------- observer
    def _notify(self, *, final: bool = False) -> None:
        if self.observer is None:
            return
        # A dashboard must never be able to stop the robot control loop.
        with contextlib.suppress(Exception):
            self.observer(self.snapshot(final=final))

    def snapshot(self, *, final: bool = False) -> dict[str, Any]:
        width, height = self.belief.width, self.belief.height
        terrain = [[-1 for _ in range(width)] for _ in range(height)]
        belief_risk = [[-1 for _ in range(width)] for _ in range(height)]
        for (x, y), cell in self.belief.cells.items():
            terrain[y][x] = 1 if cell.terrain.value == "wall" else 0
            belief_risk[y][x] = cell.risk
        known_victims = [
            {
                "id": victim.id,
                "x": victim.x,
                "y": victim.y,
                "triage": victim.triage,
                "status": victim.status,
                "first_seen_tick": victim.first_seen_tick,
                "last_seen_tick": victim.last_seen_tick,
            }
            for victim in self.belief.victims.values()
        ]
        known_hazards = [
            {
                "id": known.sighting.id,
                "type": known.sighting.kind.value,
                "x": known.sighting.x,
                "y": known.sighting.y,
                "radius": known.sighting.radius,
                "intensity": known.sighting.intensity,
                "last_seen_tick": known.last_seen_tick,
                "stale_ticks": max(0, self.belief.tick - known.last_seen_tick),
            }
            for known in self.belief.hazards.values()
        ]
        elapsed = (
            self._final_metrics.elapsed_ms
            if self._final_metrics is not None
            else int((time.monotonic() - self._run_started_monotonic) * 1000)
        )
        return {
            "mission_id": self.mission_id,
            "run_id": self.run_id,
            "scenario": {
                "name": self.scenario.name,
                "title": self.scenario.title,
                "description": self.scenario.description,
                "difficulty": self.scenario.difficulty,
                "goal": self.scenario.goal,
                "expected_victims": self.scenario.expected_victims,
            },
            "brain": {
                "requested": self.settings.brain.value,
                "resolved": self.router.primary_name,
                "last_used": self._last_brain_used,
                "fallback_reason": self._last_fallback_reason,
                "model": self.settings.llm_model if self.settings.llm_configured else None,
            },
            "status": self.world.status.value,
            "tick": self.world.tick,
            "max_steps": self.scenario.max_steps,
            "steps_left": self.world.steps_left,
            "decisions": self.decisions,
            "max_decisions": self.settings.max_decisions,
            "resumed": self._resumed,
            "elapsed_ms": elapsed,
            "risk_limit": self.scenario.risk_limit,
            "evacuation_risk": self.scenario.evacuation_risk,
            "world": self.world.snapshot(),
            "belief": {
                "terrain": terrain,
                "risk": belief_risk,
                "known_victims": known_victims,
                "hazards": known_hazards,
                "frontiers": [list(point) for point in self.belief.frontiers()],
                "explored_percent": round(self.belief.explored_ratio() * 100.0, 1),
                "command_complete": self.world.all_rescued,
            },
            "plan": list(self.executor.plan),
            "route": list(self._current_route),
            "thought": self._last_thought,
            "events": list(self._ui_events),
            "reflection": self._reflection,
            "metrics": self._final_metrics.to_dict() if self._final_metrics is not None else None,
            "control": self.control.snapshot(),
            "tokens": self._llm_usage.to_dict(),
            "fallback_count": self._fallbacks,
            "safety_denials": self._safety_denials,
            "tool_errors": self._tool_errors,
        }
