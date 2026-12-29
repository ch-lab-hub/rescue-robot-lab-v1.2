"""Deterministic grid-world simulator with partial observability and hazards.

The simulator is the environment, not the agent.  It owns ground truth and
exposes only a local line-of-sight observation.  Brains never read ``walls``,
hidden victims or ground-truth hazard state for planning; the safety governor
only reads the agent's belief map plus hard simulator limits.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..errors import ScenarioError, ToolError
from ..models import (
    TERMINAL_STATUSES,
    CellObservation,
    Coord,
    EventSpec,
    HazardKind,
    HazardSighting,
    HazardSpec,
    MissionStatus,
    Observation,
    Scenario,
    Terrain,
)

RESCUE_TICKS = 3
_DIRECTIONS: dict[str, Coord] = {
    "north": (0, -1),
    "south": (0, 1),
    "east": (1, 0),
    "west": (-1, 0),
}


@dataclass
class VictimState:
    id: str
    x: int
    y: int
    triage: int
    note: str = ""
    rescued: bool = False
    found_tick: int | None = None
    rescued_tick: int | None = None

    @property
    def pos(self) -> Coord:
        return (self.x, self.y)

    def to_state(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "x": self.x,
            "y": self.y,
            "triage": self.triage,
            "note": self.note,
            "rescued": self.rescued,
            "found_tick": self.found_tick,
            "rescued_tick": self.rescued_tick,
        }

    @classmethod
    def from_state(cls, raw: dict[str, Any]) -> VictimState:
        return cls(
            id=str(raw["id"]),
            x=int(raw["x"]),
            y=int(raw["y"]),
            triage=int(raw["triage"]),
            note=str(raw.get("note", "")),
            rescued=bool(raw.get("rescued", False)),
            found_tick=raw.get("found_tick"),
            rescued_tick=raw.get("rescued_tick"),
        )


@dataclass
class HazardState:
    id: str
    kind: HazardKind
    x: int
    y: int
    radius: int
    intensity: float
    decay_per_tick: float
    growth_period: int
    max_radius: int
    born_tick: int

    @property
    def pos(self) -> Coord:
        return (self.x, self.y)

    def contribution(self, point: Coord) -> float:
        dist = abs(point[0] - self.x) + abs(point[1] - self.y)
        if dist > self.radius:
            return 0.0
        return max(0.0, self.intensity - (self.intensity * dist) / (self.radius + 1))

    def sighting(self) -> HazardSighting:
        return HazardSighting(
            id=self.id,
            kind=self.kind,
            x=self.x,
            y=self.y,
            radius=self.radius,
            intensity=round(self.intensity),
            decay_per_tick=round(self.decay_per_tick),
        )

    def to_state(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "x": self.x,
            "y": self.y,
            "radius": self.radius,
            "intensity": self.intensity,
            "decay_per_tick": self.decay_per_tick,
            "growth_period": self.growth_period,
            "max_radius": self.max_radius,
            "born_tick": self.born_tick,
        }

    @classmethod
    def from_state(cls, raw: dict[str, Any]) -> HazardState:
        return cls(
            id=str(raw["id"]),
            kind=HazardKind(str(raw["kind"])),
            x=int(raw["x"]),
            y=int(raw["y"]),
            radius=int(raw["radius"]),
            intensity=float(raw["intensity"]),
            decay_per_tick=float(raw["decay_per_tick"]),
            growth_period=int(raw["growth_period"]),
            max_radius=int(raw["max_radius"]),
            born_tick=int(raw["born_tick"]),
        )


@dataclass(frozen=True)
class WorldEvent:
    kind: str
    data: dict[str, Any]


class GridWorld:
    """Ground-truth rescue environment with deterministic tick evolution."""

    def __init__(self, scenario: Scenario) -> None:
        scenario.validate()
        self.scenario = scenario
        self.width = scenario.width
        self.height = scenario.height
        self.base = scenario.base
        self.pos = scenario.agent_start
        self.walls: set[Coord] = set(scenario.obstacles)
        self.victims: dict[str, VictimState] = {
            spec.id: VictimState(id=spec.id, x=spec.x, y=spec.y, triage=spec.triage, note=spec.note)
            for spec in scenario.victims
        }
        self.hazards: list[HazardState] = []
        self._next_hazard_seq = 0
        for spec in scenario.hazards:
            self._add_hazard(spec, born_tick=0, announce=False)
        self.battery = scenario.battery
        self.kits = scenario.rescue_kits
        self.max_kits = scenario.rescue_kits
        self.tick = 0
        self.status = MissionStatus.RUNNING
        self.finish_reason = ""
        self.comms_until: int | None = None
        self.applied_events: set[int] = set()
        self.pending_events: list[WorldEvent] = []
        self.path_steps = 0
        self.energy_spent = 0
        self.recharges = 0
        self.hazard_exposures = 0
        self.rescued_count = 0
        self._comms_up_last = True
        self._apply_due_events()
        self._comms_up_last = self.comms_up

    # ------------------------------------------------------------------ state
    @property
    def comms_up(self) -> bool:
        return self.comms_until is None or self.tick >= self.comms_until

    @property
    def steps_left(self) -> int:
        return max(0, self.scenario.max_steps - self.tick)

    @property
    def all_rescued(self) -> bool:
        return all(victim.rescued for victim in self.victims.values())

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def in_bounds(self, point: Coord) -> bool:
        return 0 <= point[0] < self.width and 0 <= point[1] < self.height

    def is_wall(self, point: Coord) -> bool:
        return point in self.walls or not self.in_bounds(point)

    def active_victim_at(self, point: Coord) -> VictimState | None:
        for victim in self.victims.values():
            if not victim.rescued and victim.pos == point:
                return victim
        return None

    def hazard_by_id(self, hazard_id: str) -> HazardState | None:
        return next((hazard for hazard in self.hazards if hazard.id == hazard_id), None)

    def risk_at(self, point: Coord) -> int:
        if not self.in_bounds(point):
            return 0
        total = sum(hazard.contribution(point) for hazard in self.hazards)
        return max(0, min(100, round(total)))

    def drain_events(self) -> list[WorldEvent]:
        events = self.pending_events
        self.pending_events = []
        return events

    def _emit(self, kind: str, **data: Any) -> None:
        self.pending_events.append(WorldEvent(kind, data))

    # -------------------------------------------------------------- hazards
    def _add_hazard(
        self,
        spec: HazardSpec,
        *,
        born_tick: int,
        announce: bool = True,
    ) -> HazardState:
        hazard = HazardState(
            id=f"H{self._next_hazard_seq}",
            kind=spec.kind,
            x=spec.x,
            y=spec.y,
            radius=spec.radius,
            intensity=float(spec.intensity),
            decay_per_tick=float(spec.decay_per_tick),
            growth_period=spec.growth_period,
            max_radius=spec.max_radius,
            born_tick=born_tick,
        )
        self._next_hazard_seq += 1
        self.hazards.append(hazard)
        if announce:
            self._emit(
                "hazard_started",
                id=hazard.id,
                type=hazard.kind.value,
                x=hazard.x,
                y=hazard.y,
                radius=hazard.radius,
                intensity=round(hazard.intensity),
            )
        return hazard

    def _evolve_hazards(self) -> None:
        survivors: list[HazardState] = []
        for hazard in self.hazards:
            if (
                hazard.kind is HazardKind.FIRE
                and hazard.growth_period > 0
                and hazard.growth_period < 1000
                and hazard.radius < hazard.max_radius
                and hazard.born_tick < self.tick
                and (self.tick - hazard.born_tick) % hazard.growth_period == 0
            ):
                hazard.radius += 1
                hazard.intensity = max(hazard.intensity, 70.0)
                self._emit(
                    "hazard_expanded",
                    id=hazard.id,
                    x=hazard.x,
                    y=hazard.y,
                    radius=hazard.radius,
                )
            hazard.intensity = max(0.0, hazard.intensity - hazard.decay_per_tick)
            if hazard.intensity <= 0:
                self._emit("hazard_expired", id=hazard.id, type=hazard.kind.value)
            else:
                survivors.append(hazard)
        self.hazards = survivors

    def _apply_due_events(self) -> None:
        for index, event in enumerate(self.scenario.events):
            if index in self.applied_events or event.at_tick != self.tick:
                continue
            self.applied_events.add(index)
            self._apply_event(event)

    def _apply_event(self, event: EventSpec) -> None:
        params = event.params
        try:
            if event.kind == "comms_outage":
                duration = int(params.get("duration", 10))
                if duration <= 0:
                    return
                self.comms_until = max(self.comms_until or 0, self.tick + duration)
                self._emit("comms_outage_started", until_tick=self.comms_until)
            elif event.kind == "hazard":
                kind = HazardKind(str(params.get("kind", "aftershock")))
                center = params.get("center", [0, 0])
                if not isinstance(center, (list, tuple)):
                    raise ValueError("center must be a pair")
                spec = HazardSpec(
                    kind=kind,
                    x=int(center[0]),
                    y=int(center[1]),
                    radius=int(params.get("radius", 2)),
                    intensity=int(params.get("intensity", 60)),
                    decay_per_tick=int(params.get("decay_per_tick", 5)),
                    growth_period=int(params.get("growth_period", 0)),
                    max_radius=int(params.get("max_radius", 0)),
                )
                if not self.in_bounds(spec.pos):
                    raise ValueError("hazard center out of bounds")
                self._add_hazard(spec, born_tick=self.tick)
            elif event.kind == "rubble":
                cells = params.get("cells", [])
                added: list[list[int]] = []
                skipped: list[list[int]] = []
                for raw_cell in cells:
                    cell = (int(raw_cell[0]), int(raw_cell[1]))
                    if cell == self.pos or cell == self.base or self.active_victim_at(cell):
                        skipped.append(list(cell))
                        continue
                    if self.in_bounds(cell) and cell not in self.walls:
                        self.walls.add(cell)
                        added.append(list(cell))
                self._emit("rubble", added=added, skipped=skipped)
        except (KeyError, TypeError, ValueError) as exc:
            raise ScenarioError(f"invalid scheduled event at tick {event.at_tick}: {exc}") from exc

    # ------------------------------------------------------------- mechanics
    def _check_can_spend(self, ticks: int) -> None:
        if self.terminal:
            raise ToolError("mission_terminal", f"mission is already {self.status.value}")
        if self.tick + ticks > self.scenario.max_steps:
            raise ToolError(
                "step_budget_exhausted",
                f"action needs {ticks} ticks but only {self.steps_left} remain",
            )

    def _record_exposure(self) -> None:
        risk = self.risk_at(self.pos)
        if risk >= self.scenario.evacuation_risk:
            self.hazard_exposures += 1
            self._emit(
                "hazard_exposure",
                x=self.pos[0],
                y=self.pos[1],
                risk=risk,
                threshold=self.scenario.evacuation_risk,
            )

    def _advance(self, ticks: int) -> None:
        for _ in range(ticks):
            self.tick += 1
            if self.comms_until is not None and self.tick >= self.comms_until:
                self.comms_until = None
            self._evolve_hazards()
            self._apply_due_events()
            comms = self.comms_up
            if self._comms_up_last and not comms:
                self._emit("comms_lost", until_tick=self.comms_until)
            elif not self._comms_up_last and comms:
                self._emit("comms_restored")
            self._comms_up_last = comms
            self._record_exposure()

    def move(self, step: Coord) -> None:
        """Move one cardinal cell.  ``step`` is an absolute destination."""

        self._check_can_spend(1)
        if abs(step[0] - self.pos[0]) + abs(step[1] - self.pos[1]) != 1:
            raise ToolError("not_adjacent", "destination must be one cardinal step away")
        if not self.in_bounds(step) or self.is_wall(step):
            raise ToolError("blocked", f"destination {step} is a wall")
        if self.battery < 1:
            raise ToolError("battery_depleted", "not enough battery to move")
        self.battery -= 1
        self.energy_spent += 1
        self.pos = step
        self.path_steps += 1
        self._advance(1)

    def wait(self) -> None:
        self._check_can_spend(1)
        self._advance(1)

    def rescue_current(self) -> VictimState:
        self._check_can_spend(RESCUE_TICKS)
        victim = self.active_victim_at(self.pos)
        if victim is None:
            raise ToolError("no_victim_here", "no unrescued survivor is at the current cell")
        if self.kits <= 0:
            raise ToolError("no_rescue_kits", "rescue kit inventory is empty")
        cost = self.scenario.rescue_battery_cost
        if self.battery < cost:
            raise ToolError("battery_depleted", "not enough battery to perform rescue")
        if self.risk_at(self.pos) >= self.scenario.evacuation_risk:
            raise ToolError(
                "hazard_unsafe",
                f"current cell risk {self.risk_at(self.pos)} is too high to begin rescue",
            )
        self._advance(RESCUE_TICKS)
        if self.risk_at(self.pos) >= self.scenario.evacuation_risk:
            self._emit(
                "rescue_interrupted",
                victim_id=victim.id,
                x=victim.x,
                y=victim.y,
                risk=self.risk_at(self.pos),
            )
            raise ToolError(
                "hazard_interrupted",
                "hazard escalated during rescue; procedure aborted before completing",
            )
        self.battery -= cost
        self.energy_spent += cost
        self.kits -= 1
        victim.rescued = True
        victim.rescued_tick = self.tick
        self.rescued_count += 1
        self._emit(
            "victim_rescued",
            victim_id=victim.id,
            x=victim.x,
            y=victim.y,
            triage=victim.triage,
            index=self.rescued_count,
        )
        return victim

    def charge(self) -> None:
        self._check_can_spend(self.scenario.charge_ticks)
        if self.pos != self.base:
            raise ToolError("not_at_base", "charging is only possible at the base")
        self._advance(self.scenario.charge_ticks)
        self.battery = self.scenario.battery
        self.kits = self.max_kits
        self.recharges += 1
        self._emit("recharged", battery=self.battery, kits=self.kits, x=self.pos[0], y=self.pos[1])

    def finish_mission(self) -> None:
        if self.terminal:
            raise ToolError("mission_terminal", f"mission is already {self.status.value}")
        if not self.all_rescued:
            remaining = sum(1 for victim in self.victims.values() if not victim.rescued)
            raise ToolError(
                "goal_not_met",
                f"{remaining} survivor(s) remain unrescued; mission cannot be completed",
            )
        if self.pos != self.base:
            raise ToolError(
                "not_at_base",
                "all survivors are rescued; return to base before finishing the mission",
            )
        self.status = MissionStatus.COMPLETED
        self.finish_reason = "all_survivors_rescued"
        self._emit(
            "mission_completed",
            tick=self.tick,
            rescued=self.rescued_count,
            x=self.pos[0],
            y=self.pos[1],
        )

    def abort(self, reason: str) -> None:
        if self.terminal:
            return
        self.status = MissionStatus.ABORTED
        self.finish_reason = reason
        self._emit("mission_aborted", reason=reason, tick=self.tick, rescued=self.rescued_count)

    # ------------------------------------------------------------- perception
    def _line_of_sight(self, start: Coord, target: Coord) -> bool:
        x0, y0 = start
        x1, y1 = target
        dx = abs(x1 - x0)
        dy = abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx - dy
        while (x0, y0) != (x1, y1):
            twice = 2 * err
            if twice > -dy:
                err -= dy
                x0 += sx
            if twice < dx:
                err += dx
                y0 += sy
            if (x0, y0) != (x1, y1) and (x0, y0) in self.walls:
                return False
        return True

    def observe(self) -> Observation:
        radius = self.scenario.sensor_radius
        cells: list[CellObservation] = []
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                if abs(dx) + abs(dy) > radius:
                    continue
                point = (self.pos[0] + dx, self.pos[1] + dy)
                if not self.in_bounds(point) or not self._line_of_sight(self.pos, point):
                    continue
                terrain = Terrain.WALL if point in self.walls else Terrain.FLOOR
                victim = self.active_victim_at(point) if terrain is Terrain.FLOOR else None
                if victim is not None and victim.found_tick is None:
                    victim.found_tick = self.tick
                    self._emit(
                        "victim_detected",
                        victim_id=victim.id,
                        x=victim.x,
                        y=victim.y,
                        triage=victim.triage,
                    )
                cells.append(
                    CellObservation(
                        x=point[0],
                        y=point[1],
                        terrain=terrain,
                        risk=self.risk_at(point),
                        victim_id=victim.id if victim else None,
                        triage=victim.triage if victim else None,
                    )
                )
        sightings: list[HazardSighting] = []
        for hazard in self.hazards:
            if abs(hazard.x - self.pos[0]) + abs(
                hazard.y - self.pos[1]
            ) <= radius and self._line_of_sight(self.pos, hazard.pos):
                sightings.append(hazard.sighting())
        return Observation(
            tick=self.tick,
            position=self.pos,
            battery=self.battery,
            kits=self.kits,
            steps_left=self.steps_left,
            cells=tuple(cells),
            hazards=tuple(sightings),
            comms_up=self.comms_up,
            command_complete=self.all_rescued,
            mission_status=self.status,
        )

    # --------------------------------------------------------- serialization
    def to_state(self) -> dict[str, Any]:
        return {
            "version": 1,
            "walls": [list(cell) for cell in sorted(self.walls)],
            "victims": {key: value.to_state() for key, value in self.victims.items()},
            "hazards": [hazard.to_state() for hazard in self.hazards],
            "next_hazard_seq": self._next_hazard_seq,
            "pos": list(self.pos),
            "battery": self.battery,
            "kits": self.kits,
            "tick": self.tick,
            "status": self.status.value,
            "finish_reason": self.finish_reason,
            "comms_until": self.comms_until,
            "applied_events": sorted(self.applied_events),
            "path_steps": self.path_steps,
            "energy_spent": self.energy_spent,
            "recharges": self.recharges,
            "hazard_exposures": self.hazard_exposures,
            "rescued_count": self.rescued_count,
        }

    @classmethod
    def from_state(cls, scenario: Scenario, state: dict[str, Any]) -> GridWorld:
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ValueError("unsupported world checkpoint version")
        world = cls(scenario)
        world.walls = {(int(cell[0]), int(cell[1])) for cell in state["walls"]}
        world.victims = {
            key: VictimState.from_state(raw) for key, raw in dict(state["victims"]).items()
        }
        if set(world.victims) != {victim.id for victim in scenario.victims}:
            raise ValueError("checkpoint victims do not match scenario")
        world.hazards = [HazardState.from_state(raw) for raw in state["hazards"]]
        world._next_hazard_seq = int(state["next_hazard_seq"])
        world.pos = (int(state["pos"][0]), int(state["pos"][1]))
        world.battery = int(state["battery"])
        world.kits = int(state["kits"])
        world.tick = int(state["tick"])
        world.status = MissionStatus(str(state["status"]))
        world.finish_reason = str(state.get("finish_reason", ""))
        world.comms_until = state.get("comms_until")
        world.applied_events = {int(index) for index in state.get("applied_events", [])}
        world.path_steps = int(state.get("path_steps", 0))
        world.energy_spent = int(state.get("energy_spent", 0))
        world.recharges = int(state.get("recharges", 0))
        world.hazard_exposures = int(state.get("hazard_exposures", 0))
        world.rescued_count = int(state.get("rescued_count", 0))
        world.pending_events = []
        world._comms_up_last = world.comms_up
        return world

    # -------------------------------------------------------------- snapshots
    def snapshot(self) -> dict[str, Any]:
        """Operator/dashboard view (contains simulator ground truth)."""

        walls: list[list[int]] = [list(cell) for cell in sorted(self.walls)]
        risk_grid = [[self.risk_at((x, y)) for x in range(self.width)] for y in range(self.height)]
        return {
            "grid": {"width": self.width, "height": self.height},
            "base": list(self.base),
            "agent": {
                "x": self.pos[0],
                "y": self.pos[1],
                "battery": self.battery,
                "max_battery": self.scenario.battery,
                "kits": self.kits,
                "max_kits": self.max_kits,
            },
            "tick": self.tick,
            "max_steps": self.scenario.max_steps,
            "status": self.status.value,
            "finish_reason": self.finish_reason,
            "comms_up": self.comms_up,
            "walls": walls,
            "risk": risk_grid,
            "victims": [
                {
                    "id": victim.id,
                    "x": victim.x,
                    "y": victim.y,
                    "triage": victim.triage,
                    "status": "rescued" if victim.rescued else "trapped",
                    "found_tick": victim.found_tick,
                    "rescued_tick": victim.rescued_tick,
                    "note": victim.note,
                }
                for victim in self.victims.values()
            ],
            "hazards": [
                {
                    "id": hazard.id,
                    "type": hazard.kind.value,
                    "x": hazard.x,
                    "y": hazard.y,
                    "radius": hazard.radius,
                    "intensity": round(hazard.intensity),
                    "decay_per_tick": hazard.decay_per_tick,
                    "growth_period": hazard.growth_period,
                    "max_radius": hazard.max_radius,
                }
                for hazard in self.hazards
            ],
            "rescued": self.rescued_count,
            "expected_victims": len(self.victims),
            "all_rescued": self.all_rescued,
            "metrics": {
                "path_steps": self.path_steps,
                "energy_spent": self.energy_spent,
                "recharges": self.recharges,
                "hazard_exposures": self.hazard_exposures,
            },
        }
