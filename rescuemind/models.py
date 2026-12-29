"""Core data contracts shared by the simulator, planner, tools and brains."""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from .errors import ScenarioError

Coord = tuple[int, int]

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")


def utc_now() -> str:
    """Return an RFC 3339 UTC timestamp with millisecond precision."""

    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


class MissionStatus(StrEnum):
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    ABORTED = "aborted"
    FAILED = "failed"


TERMINAL_STATUSES = frozenset(
    {MissionStatus.COMPLETED, MissionStatus.ABORTED, MissionStatus.FAILED}
)


class BrainKind(StrEnum):
    AUTO = "auto"
    HEURISTIC = "heuristic"
    LLM = "llm"


class HazardKind(StrEnum):
    FIRE = "fire"
    COLLAPSE = "collapse"
    AFTERSHOCK = "aftershock"


class Terrain(StrEnum):
    UNKNOWN = "unknown"
    FLOOR = "floor"
    WALL = "wall"


class ToolOutcome(StrEnum):
    OK = "ok"
    DENIED = "denied"
    ERROR = "error"
    NOOP = "noop"


def _require_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ScenarioError(f"{label} must be an object")
    return value


def _as_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ScenarioError(f"{label} must be an integer")
    return value


def _as_str(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ScenarioError(f"{label} must be a string")
    if not allow_empty and not value.strip():
        raise ScenarioError(f"{label} must not be empty")
    return value


def _coord(value: Any, label: str) -> Coord:
    if isinstance(value, dict):
        value = [value.get("x"), value.get("y")]
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ScenarioError(f"{label} must be [x, y]")
    return (_as_int(value[0], f"{label}.x"), _as_int(value[1], f"{label}.y"))


@dataclass(frozen=True)
class VictimSpec:
    id: str
    x: int
    y: int
    triage: int = 3
    note: str = ""

    def __post_init__(self) -> None:
        if not _ID_RE.fullmatch(self.id):
            raise ScenarioError(f"victim id {self.id!r} is not a safe identifier")
        if not 1 <= self.triage <= 5:
            raise ScenarioError("victim triage must be between 1 and 5")

    @property
    def pos(self) -> Coord:
        return (self.x, self.y)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "x": self.x,
            "y": self.y,
            "triage": self.triage,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw: Any, label: str) -> VictimSpec:
        data = _require_mapping(raw, label)
        return cls(
            id=_as_str(data.get("id"), f"{label}.id"),
            x=_as_int(data.get("x"), f"{label}.x"),
            y=_as_int(data.get("y"), f"{label}.y"),
            triage=_as_int(data.get("triage", 3), f"{label}.triage"),
            note=_as_str(data.get("note", ""), f"{label}.note", allow_empty=True),
        )


@dataclass(frozen=True)
class HazardSpec:
    kind: HazardKind
    x: int
    y: int
    radius: int
    intensity: int = 80
    decay_per_tick: int = 2
    growth_period: int = 0
    max_radius: int = 0

    def __post_init__(self) -> None:
        if not 1 <= self.radius <= 12:
            raise ScenarioError("hazard radius must be between 1 and 12")
        if not 1 <= self.intensity <= 100:
            raise ScenarioError("hazard intensity must be between 1 and 100")
        if not 0 <= self.decay_per_tick <= 100:
            raise ScenarioError("hazard decay must be between 0 and 100")
        if not 0 <= self.growth_period <= 1000:
            raise ScenarioError("hazard growth period must be between 0 and 1000")
        if not 0 <= self.max_radius <= 12:
            raise ScenarioError("hazard max radius must be between 0 and 12")

    @property
    def pos(self) -> Coord:
        return (self.x, self.y)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "x": self.x,
            "y": self.y,
            "radius": self.radius,
            "intensity": self.intensity,
            "decay_per_tick": self.decay_per_tick,
            "growth_period": self.growth_period,
            "max_radius": self.max_radius,
        }

    @classmethod
    def from_dict(cls, raw: Any, label: str) -> HazardSpec:
        data = _require_mapping(raw, label)
        try:
            kind = HazardKind(_as_str(data.get("kind"), f"{label}.kind"))
        except ValueError as exc:
            raise ScenarioError(f"{label}.kind is not a known hazard") from exc
        return cls(
            kind=kind,
            x=_as_int(data.get("x"), f"{label}.x"),
            y=_as_int(data.get("y"), f"{label}.y"),
            radius=_as_int(data.get("radius", 2), f"{label}.radius"),
            intensity=_as_int(data.get("intensity", 80), f"{label}.intensity"),
            decay_per_tick=_as_int(data.get("decay_per_tick", 2), f"{label}.decay_per_tick"),
            growth_period=_as_int(data.get("growth_period", 0), f"{label}.growth_period"),
            max_radius=_as_int(data.get("max_radius", 0), f"{label}.max_radius"),
        )


@dataclass(frozen=True)
class EventSpec:
    at_tick: int
    kind: str
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.at_tick < 0:
            raise ScenarioError("event at_tick must be >= 0")
        if self.kind not in {"comms_outage", "hazard", "rubble"}:
            raise ScenarioError(f"unknown scheduled event kind: {self.kind!r}")

    def to_dict(self) -> dict[str, Any]:
        return {"at_tick": self.at_tick, "kind": self.kind, "params": dict(self.params)}

    @classmethod
    def from_dict(cls, raw: Any, label: str) -> EventSpec:
        data = _require_mapping(raw, label)
        params = data.get("params", {})
        if not isinstance(params, dict):
            raise ScenarioError(f"{label}.params must be an object")
        return cls(
            at_tick=_as_int(data.get("at_tick"), f"{label}.at_tick"),
            kind=_as_str(data.get("kind"), f"{label}.kind"),
            params=dict(params),
        )


@dataclass
class Scenario:
    name: str
    title: str
    description: str
    difficulty: str
    width: int
    height: int
    agent_start: Coord
    base: Coord
    obstacles: tuple[Coord, ...]
    victims: tuple[VictimSpec, ...]
    hazards: tuple[HazardSpec, ...] = ()
    events: tuple[EventSpec, ...] = ()
    goal: str = "Locate and rescue every reported survivor, then return safely."
    battery: int = 100
    rescue_kits: int = 3
    max_steps: int = 500
    sensor_radius: int = 3
    low_battery_threshold: int = 25
    risk_limit: int = 40
    evacuation_risk: int = 70
    return_reserve: int = 3
    rescue_battery_cost: int = 3
    charge_ticks: int = 5
    seed: int = 0

    @property
    def expected_victims(self) -> int:
        return len(self.victims)

    def pos(self, raw: Any, label: str) -> Coord:
        return _coord(raw, label)

    def validate(self) -> None:
        if not _ID_RE.fullmatch(self.name):
            raise ScenarioError("scenario name must be a safe identifier")
        if not 5 <= self.width <= 64 or not 5 <= self.height <= 64:
            raise ScenarioError("scenario dimensions must be between 5 and 64")
        if self.width * self.height > 4096:
            raise ScenarioError("scenario grid is too large (max 4096 cells)")
        if not self.title.strip() or not self.description.strip():
            raise ScenarioError("title and description are required")
        if self.difficulty not in {"training", "standard", "hard"}:
            raise ScenarioError("difficulty must be training, standard or hard")
        for label, point in (("agent_start", self.agent_start), ("base", self.base)):
            self._check_pos(point, label)
        if self.agent_start != self.base:
            raise ScenarioError("this simulator requires the robot to start at the base")
        if not self.victims:
            raise ScenarioError("a rescue scenario needs at least one victim")
        if len(self.victims) > 64:
            raise ScenarioError("too many victims (max 64)")
        if not 2 <= self.sensor_radius <= 8:
            raise ScenarioError("sensor_radius must be between 2 and 8")
        if not 0 < self.battery <= 1000:
            raise ScenarioError("battery must be between 1 and 1000")
        if not 1 <= self.rescue_kits <= 32:
            raise ScenarioError("rescue_kits must be between 1 and 32")
        if not 1 <= self.max_steps <= 100_000:
            raise ScenarioError("max_steps must be between 1 and 100000")
        if not 0 <= self.low_battery_threshold < self.battery:
            raise ScenarioError("low_battery_threshold must be below battery capacity")
        if not 1 <= self.risk_limit <= 100 or not 1 <= self.evacuation_risk <= 100:
            raise ScenarioError("risk thresholds must be between 1 and 100")
        if self.risk_limit > self.evacuation_risk:
            raise ScenarioError("risk_limit must not exceed evacuation_risk")
        if not 0 <= self.return_reserve <= 50:
            raise ScenarioError("return_reserve must be between 0 and 50")
        if not 0 <= self.rescue_battery_cost <= 50:
            raise ScenarioError("rescue_battery_cost must be between 0 and 50")
        if not 0 <= self.charge_ticks <= 100:
            raise ScenarioError("charge_ticks must be between 0 and 100")

        obstacles = list(self.obstacles)
        if len(set(obstacles)) != len(obstacles):
            raise ScenarioError("duplicate obstacle coordinates")
        for idx, point in enumerate(obstacles):
            self._check_pos(point, f"obstacles[{idx}]")
        obstacle_set = set(obstacles)
        if self.agent_start in obstacle_set or self.base in obstacle_set:
            raise ScenarioError("base and agent_start must not be obstacles")
        self._check_obstacles_do_not_cover_victims(obstacle_set)

        victim_ids: set[str] = set()
        victim_positions: set[Coord] = set()
        for idx, victim in enumerate(self.victims):
            self._check_pos(victim.pos, f"victims[{idx}]")
            if victim.id in victim_ids:
                raise ScenarioError(f"duplicate victim id: {victim.id!r}")
            if victim.pos in victim_positions:
                raise ScenarioError(f"duplicate victim position: {victim.pos}")
            if victim.pos in obstacle_set:
                raise ScenarioError(f"victim {victim.id!r} is inside an obstacle")
            if victim.pos == self.base:
                raise ScenarioError("a victim cannot occupy the base")
            victim_ids.add(victim.id)
            victim_positions.add(victim.pos)

        for idx, hazard in enumerate(self.hazards):
            self._check_pos(hazard.pos, f"hazards[{idx}]")
            if hazard.pos == self.base:
                raise ScenarioError("a hazard cannot start on the base")
        for idx, event in enumerate(self.events):
            if event.at_tick > self.max_steps:
                raise ScenarioError(f"events[{idx}].at_tick exceeds max_steps")
            if event.kind == "hazard":
                try:
                    kind = HazardKind(str(event.params.get("kind", "")))
                except ValueError as exc:
                    raise ScenarioError(f"events[{idx}].params.kind is not a known hazard") from exc
                center = _coord(event.params.get("center"), f"events[{idx}].params.center")
                self._check_pos(center, f"events[{idx}].params.center")
                if kind is HazardKind.COLLAPSE:
                    raise ScenarioError("use a 'rubble' event to modify walls, not a hazard event")
            elif event.kind == "rubble":
                cells = event.params.get("cells", [])
                if not isinstance(cells, list) or not cells:
                    raise ScenarioError(f"events[{idx}].params.cells must be a non-empty list")
                for cell_idx, cell in enumerate(cells):
                    point = _coord(cell, f"events[{idx}].params.cells[{cell_idx}]")
                    self._check_pos(point, f"events[{idx}].params.cells[{cell_idx}]")
                    if point == self.base or point in victim_positions or point == self.agent_start:
                        raise ScenarioError("rubble must not cover the base, start or a victim")

        if self.risk_at(self.base) >= self.risk_limit:
            raise ScenarioError("base is unsafe at mission start")
        self._check_static_reachability(obstacle_set)
        scheduled_blocked = set(obstacle_set)
        for event in self.events:
            if event.kind == "rubble":
                scheduled_blocked.update(
                    _coord(cell, "rubble cell") for cell in event.params["cells"]
                )
        self._check_static_reachability(scheduled_blocked, after_rubble=True)

    def _check_pos(self, point: Coord, label: str) -> None:
        if not (0 <= point[0] < self.width and 0 <= point[1] < self.height):
            raise ScenarioError(f"{label}={point} is outside the {self.width}x{self.height} grid")

    def _check_obstacles_do_not_cover_victims(self, obstacle_set: set[Coord]) -> None:
        for victim in self.victims:
            if victim.pos in obstacle_set:
                raise ScenarioError(f"victim {victim.id!r} is inside an obstacle")

    def risk_at(self, point: Coord) -> int:
        """Compute ground-truth hazard risk for a point at scenario start."""

        total = 0.0
        for hazard in self.hazards:
            dist = abs(point[0] - hazard.x) + abs(point[1] - hazard.y)
            if dist <= hazard.radius:
                total += max(
                    0.0,
                    hazard.intensity - (hazard.intensity * dist) / (hazard.radius + 1),
                )
        return max(0, min(100, round(total)))

    def _check_static_reachability(
        self, obstacle_set: set[Coord], *, after_rubble: bool = False
    ) -> None:
        start = self.agent_start
        queue = [start]
        seen = {start}
        while queue:
            x, y = queue.pop()
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nxt = (x + dx, y + dy)
                if (
                    0 <= nxt[0] < self.width
                    and 0 <= nxt[1] < self.height
                    and nxt not in obstacle_set
                    and nxt not in seen
                ):
                    seen.add(nxt)
                    queue.append(nxt)
        unreachable = [v.id for v in self.victims if v.pos not in seen]
        if unreachable:
            when = "after scheduled rubble" if after_rubble else "from base"
            raise ScenarioError(
                f"scenario is unsatisfiable: victims unreachable {when}: " + ", ".join(unreachable)
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "difficulty": self.difficulty,
            "width": self.width,
            "height": self.height,
            "agent_start": list(self.agent_start),
            "base": list(self.base),
            "obstacles": [list(p) for p in self.obstacles],
            "victims": [v.to_dict() for v in self.victims],
            "hazards": [h.to_dict() for h in self.hazards],
            "events": [e.to_dict() for e in self.events],
            "goal": self.goal,
            "battery": self.battery,
            "rescue_kits": self.rescue_kits,
            "max_steps": self.max_steps,
            "sensor_radius": self.sensor_radius,
            "low_battery_threshold": self.low_battery_threshold,
            "risk_limit": self.risk_limit,
            "evacuation_risk": self.evacuation_risk,
            "return_reserve": self.return_reserve,
            "rescue_battery_cost": self.rescue_battery_cost,
            "charge_ticks": self.charge_ticks,
            "seed": self.seed,
        }

    def briefing(self) -> dict[str, Any]:
        """Information legitimately available to the agent before it observes."""

        return {
            "scenario": self.name,
            "title": self.title,
            "goal": self.goal,
            "expected_victims": self.expected_victims,
            "grid_size": [self.width, self.height],
            "base": list(self.base),
            "battery_capacity": self.battery,
            "starting_rescue_kits": self.rescue_kits,
            "sensor_radius": self.sensor_radius,
            "step_budget": self.max_steps,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> Scenario:
        data = _require_mapping(raw, "scenario")
        try:
            obstacles_raw = data.get("obstacles", [])
            if not isinstance(obstacles_raw, list):
                raise ScenarioError("obstacles must be a list")
            obstacles = tuple(
                _coord(item, f"obstacles[{i}]") for i, item in enumerate(obstacles_raw)
            )
            victims_raw = data.get("victims", [])
            hazards_raw = data.get("hazards", [])
            events_raw = data.get("events", [])
            if not isinstance(victims_raw, list) or not isinstance(hazards_raw, list):
                raise ScenarioError("victims and hazards must be lists")
            if not isinstance(events_raw, list):
                raise ScenarioError("events must be a list")
            scenario = cls(
                name=_as_str(data.get("name"), "name"),
                title=_as_str(data.get("title"), "title"),
                description=_as_str(data.get("description"), "description"),
                difficulty=_as_str(data.get("difficulty", "standard"), "difficulty"),
                width=_as_int(data.get("width"), "width"),
                height=_as_int(data.get("height"), "height"),
                agent_start=_coord(data.get("agent_start", [0, 0]), "agent_start"),
                base=_coord(data.get("base", [0, 0]), "base"),
                obstacles=obstacles,
                victims=tuple(
                    VictimSpec.from_dict(v, f"victims[{i}]") for i, v in enumerate(victims_raw)
                ),
                hazards=tuple(
                    HazardSpec.from_dict(h, f"hazards[{i}]") for i, h in enumerate(hazards_raw)
                ),
                events=tuple(
                    EventSpec.from_dict(e, f"events[{i}]") for i, e in enumerate(events_raw)
                ),
                goal=_as_str(data.get("goal", "Rescue all survivors."), "goal"),
                battery=_as_int(data.get("battery", 100), "battery"),
                rescue_kits=_as_int(data.get("rescue_kits", 3), "rescue_kits"),
                max_steps=_as_int(data.get("max_steps", 500), "max_steps"),
                sensor_radius=_as_int(data.get("sensor_radius", 3), "sensor_radius"),
                low_battery_threshold=_as_int(
                    data.get("low_battery_threshold", 25), "low_battery_threshold"
                ),
                risk_limit=_as_int(data.get("risk_limit", 40), "risk_limit"),
                evacuation_risk=_as_int(data.get("evacuation_risk", 70), "evacuation_risk"),
                return_reserve=_as_int(data.get("return_reserve", 3), "return_reserve"),
                rescue_battery_cost=_as_int(
                    data.get("rescue_battery_cost", 3), "rescue_battery_cost"
                ),
                charge_ticks=_as_int(data.get("charge_ticks", 5), "charge_ticks"),
                seed=_as_int(data.get("seed", 0), "seed"),
            )
        except ValueError as exc:
            raise ScenarioError(f"scenario contains an invalid enum value: {exc}") from exc
        scenario.validate()
        return scenario


@dataclass(frozen=True)
class CellObservation:
    x: int
    y: int
    terrain: Terrain
    risk: int
    victim_id: str | None = None
    triage: int | None = None

    @property
    def pos(self) -> Coord:
        return (self.x, self.y)


@dataclass(frozen=True)
class HazardSighting:
    id: str
    kind: HazardKind
    x: int
    y: int
    radius: int
    intensity: int
    decay_per_tick: int


@dataclass(frozen=True)
class Observation:
    """Observation metadata uses a monotonic clock (same timebase as ``time.monotonic``).

    ``expires_at`` is an inclusive-expiry deadline on that same monotonic clock
    (an observation is expired when ``now >= expires_at``). ``expires_at=None`` is
    reserved for internal non-realtime simulator observations that do not age in
    wall/monotonic time; real-time adapters must supply an explicit deadline.
    """

    tick: int
    position: Coord
    battery: int
    kits: int
    steps_left: int
    cells: tuple[CellObservation, ...]
    hazards: tuple[HazardSighting, ...]
    comms_up: bool
    command_complete: bool
    mission_status: MissionStatus = MissionStatus.RUNNING
    timestamp: float = field(default_factory=time.monotonic)
    source: str = "grid_sim"
    confidence: float = 1.0
    expires_at: float | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.timestamp):
            raise ValueError("observation timestamp must be finite")
        if not self.source or not self.source.strip():
            raise ValueError("observation source must be non-empty")
        if not math.isfinite(self.confidence) or not 0.0 <= self.confidence <= 1.0:
            raise ValueError("observation confidence must be within [0.0, 1.0]")
        if self.expires_at is not None and not math.isfinite(self.expires_at):
            raise ValueError("observation expires_at must be finite or None")

    def is_expired(self, now: float | None = None) -> bool:
        """Return True when the observation has reached its monotonic expiry."""

        if self.expires_at is None:
            return False
        current = time.monotonic() if now is None else now
        return current >= self.expires_at

    def cell(self, pos: Coord) -> CellObservation | None:
        for item in self.cells:
            if item.pos == pos:
                return item
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tick": self.tick,
            "position": [self.position[0], self.position[1]],
            "battery": self.battery,
            "kits": self.kits,
            "steps_left": self.steps_left,
            "cells": [
                {
                    "x": cell.x,
                    "y": cell.y,
                    "terrain": cell.terrain.value,
                    "risk": cell.risk,
                    "victim_id": cell.victim_id,
                    "triage": cell.triage,
                }
                for cell in self.cells
            ],
            "hazards": [
                {
                    "id": hazard.id,
                    "kind": hazard.kind.value,
                    "x": hazard.x,
                    "y": hazard.y,
                    "radius": hazard.radius,
                    "intensity": hazard.intensity,
                    "decay_per_tick": hazard.decay_per_tick,
                }
                for hazard in self.hazards
            ],
            "comms_up": self.comms_up,
            "command_complete": self.command_complete,
            "mission_status": self.mission_status.value,
            "timestamp": self.timestamp,
            "source": self.source,
            "confidence": self.confidence,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"call_id": self.call_id, "name": self.name, "arguments": dict(self.arguments)}


@dataclass
class ToolResult:
    call_id: str
    name: str
    ok: bool
    code: str
    message: str
    data: dict[str, Any] = field(default_factory=dict)
    tick: int = 0
    outcome: ToolOutcome = ToolOutcome.OK

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "name": self.name,
            "ok": self.ok,
            "outcome": self.outcome.value,
            "code": self.code,
            "message": self.message,
            "data": dict(self.data),
            "tick": self.tick,
        }


@dataclass(frozen=True)
class BrainResponse:
    text: str
    calls: tuple[ToolCall, ...]
    usage: dict[str, int] = field(default_factory=dict)
    plan: tuple[str, ...] = ()


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    requests: int = 0
    retries: int = 0

    def add(self, other: TokenUsage) -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        self.requests += other.requests
        self.retries += other.retries

    def to_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "requests": self.requests,
            "retries": self.retries,
        }


@dataclass
class RunMetrics:
    mission_id: str
    run_id: str
    scenario: str
    brain_requested: str
    brain_resolved: str
    status: str
    finish_reason: str
    ticks: int
    decisions: int
    expected_victims: int
    rescued: int
    rescue_rate: float
    priority_score: float
    priority_rescue_rate: float
    path_steps: int
    battery_used: int
    recharges: int
    hazard_exposures: int
    safety_denials: int
    tool_errors: int
    fallbacks: int
    llm_calls: int
    elapsed_ms: int
    tokens: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)
