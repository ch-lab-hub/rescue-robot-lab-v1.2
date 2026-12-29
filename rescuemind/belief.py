"""Agent-owned belief state built exclusively from observations and own actions."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from .models import (
    CellObservation,
    Coord,
    HazardKind,
    HazardSighting,
    Observation,
    Terrain,
)

__all__ = [
    "DEFAULT_MIN_OBSERVATION_CONFIDENCE",
    "BeliefMap",
    "CellMemory",
    "KnownHazard",
    "KnownVictim",
]

DEFAULT_MIN_OBSERVATION_CONFIDENCE = 0.6  # [unverified]

_CARDINALS: tuple[Coord, ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))


@dataclass
class CellMemory:
    x: int
    y: int
    terrain: Terrain
    risk: int
    victim_id: str | None = None
    triage: int | None = None
    last_seen_tick: int = 0

    @property
    def pos(self) -> Coord:
        return (self.x, self.y)

    def to_state(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "terrain": self.terrain.value,
            "risk": self.risk,
            "victim_id": self.victim_id,
            "triage": self.triage,
            "last_seen_tick": self.last_seen_tick,
        }

    @classmethod
    def from_state(cls, raw: dict[str, Any]) -> CellMemory:
        return cls(
            x=int(raw["x"]),
            y=int(raw["y"]),
            terrain=Terrain(str(raw["terrain"])),
            risk=int(raw["risk"]),
            victim_id=raw.get("victim_id"),
            triage=raw.get("triage"),
            last_seen_tick=int(raw.get("last_seen_tick", 0)),
        )


@dataclass
class KnownVictim:
    id: str
    x: int
    y: int
    triage: int
    status: str = "detected"
    first_seen_tick: int = 0
    last_seen_tick: int = 0

    @property
    def pos(self) -> Coord:
        return (self.x, self.y)

    def to_state(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "x": self.x,
            "y": self.y,
            "triage": self.triage,
            "status": self.status,
            "first_seen_tick": self.first_seen_tick,
            "last_seen_tick": self.last_seen_tick,
        }

    @classmethod
    def from_state(cls, raw: dict[str, Any]) -> KnownVictim:
        return cls(
            id=str(raw["id"]),
            x=int(raw["x"]),
            y=int(raw["y"]),
            triage=int(raw["triage"]),
            status=str(raw.get("status", "detected")),
            first_seen_tick=int(raw.get("first_seen_tick", 0)),
            last_seen_tick=int(raw.get("last_seen_tick", 0)),
        )


@dataclass
class KnownHazard:
    sighting: HazardSighting
    last_seen_tick: int

    def to_state(self) -> dict[str, Any]:
        return {
            "id": self.sighting.id,
            "kind": self.sighting.kind.value,
            "x": self.sighting.x,
            "y": self.sighting.y,
            "radius": self.sighting.radius,
            "intensity": self.sighting.intensity,
            "decay_per_tick": self.sighting.decay_per_tick,
            "last_seen_tick": self.last_seen_tick,
        }

    @classmethod
    def from_state(cls, raw: dict[str, Any]) -> KnownHazard:
        sighting = HazardSighting(
            id=str(raw["id"]),
            kind=HazardKind(str(raw["kind"])),
            x=int(raw["x"]),
            y=int(raw["y"]),
            radius=int(raw["radius"]),
            intensity=int(raw["intensity"]),
            decay_per_tick=int(raw["decay_per_tick"]),
        )
        return cls(sighting=sighting, last_seen_tick=int(raw.get("last_seen_tick", 0)))


class BeliefMap:
    """Belief map: known terrain, risk and survivor sightings.

    Unknown coordinates are simply absent from ``cells``.  Stale risk values on
    cells outside a rejected observation's footprint are deliberately retained
    until re-observed, and known hazards are never cleared by rejected updates.
    However, a rejected (expired, low-confidence or out-of-order) observation is
    never merged as ground truth: its reported cells are dropped back to unknown
    rather than left marked safe from an unverified reading, and pose/telemetry
    fields are left untouched.
    """

    def __init__(
        self,
        *,
        width: int,
        height: int,
        base: Coord,
        expected_victims: int,
        sensor_radius: int,
        risk_limit: int,
        min_confidence: float = DEFAULT_MIN_OBSERVATION_CONFIDENCE,
    ) -> None:
        if not 0.0 <= min_confidence <= 1.0:
            raise ValueError("min_confidence must be within [0.0, 1.0]")
        self.width = width
        self.height = height
        self.base = base
        self.expected_victims = expected_victims
        self.sensor_radius = sensor_radius
        self.risk_limit = risk_limit
        self.min_confidence = min_confidence
        self.cells: dict[Coord, CellMemory] = {}
        self.victims: dict[str, KnownVictim] = {}
        self.hazards: dict[str, KnownHazard] = {}
        self.tick = 0
        self.position: Coord = base
        self.command_complete = False
        self.comms_up = True
        self.mission_status = "running"
        self.last_observation_timestamp: float | None = None
        self.last_rejection: str | None = None
        self.rejected_observations = 0

    # ------------------------------------------------------------- updates
    def update(self, observation: Observation, *, now: float | None = None) -> None:
        current_time = time.monotonic() if now is None else now
        rejection = self._rejection_reason(observation, current_time)
        if rejection is not None:
            self.last_rejection = rejection
            self.rejected_observations += 1
            for observed in observation.cells:
                if self.in_bounds(observed.pos):
                    self.cells.pop(observed.pos, None)
            return

        self.last_rejection = None
        self.last_observation_timestamp = observation.timestamp
        self.tick = observation.tick
        self.position = observation.position
        self.command_complete = observation.command_complete
        self.comms_up = observation.comms_up
        self.mission_status = observation.mission_status.value
        for observed in observation.cells:
            self._apply_cell(observed, observation.tick)
        for sighting in observation.hazards:
            self.hazards[sighting.id] = KnownHazard(sighting, observation.tick)

    def _rejection_reason(self, observation: Observation, now: float) -> str | None:
        if observation.is_expired(now):
            return "expired"
        if observation.confidence < self.min_confidence:
            return "low_confidence"
        if (
            self.last_observation_timestamp is not None
            and observation.timestamp < self.last_observation_timestamp
        ):
            return "out_of_order"
        if observation.tick < self.tick:
            return "out_of_order"
        return None

    def _apply_cell(self, observed: CellObservation, tick: int) -> None:
        old = self.cells.get(observed.pos)
        victim_id = observed.victim_id
        triage = observed.triage
        self.cells[observed.pos] = CellMemory(
            x=observed.x,
            y=observed.y,
            terrain=observed.terrain,
            risk=observed.risk,
            victim_id=victim_id,
            triage=triage,
            last_seen_tick=tick,
        )
        if victim_id is not None and triage is not None:
            known = self.victims.get(victim_id)
            if known is None:
                self.victims[victim_id] = KnownVictim(
                    id=victim_id,
                    x=observed.x,
                    y=observed.y,
                    triage=triage,
                    status="detected",
                    first_seen_tick=tick,
                    last_seen_tick=tick,
                )
            else:
                known.x, known.y = observed.x, observed.y
                known.triage = triage
                known.last_seen_tick = tick
                if known.status != "rescued":
                    known.status = "detected"
        elif observed.terrain is Terrain.WALL and old is not None and old.victim_id:
            known = self.victims.get(old.victim_id)
            if known is not None and known.status != "rescued":
                known.status = "lost"

    def mark_rescued(self, victim_id: str) -> None:
        known = self.victims.get(victim_id)
        if known is not None:
            known.status = "rescued"
        cell = self.cells.get((known.x, known.y)) if known else None
        if cell is not None and cell.victim_id == victim_id:
            cell.victim_id = None
            cell.triage = None

    # ------------------------------------------------------------- queries
    def in_bounds(self, point: Coord) -> bool:
        return 0 <= point[0] < self.width and 0 <= point[1] < self.height

    def cell_at(self, point: Coord) -> CellMemory | None:
        return self.cells.get(point)

    def explored_cells(self) -> int:
        return len(self.cells)

    def explored_ratio(self) -> float:
        return len(self.cells) / float(self.width * self.height)

    def is_known_floor(self, point: Coord) -> bool:
        cell = self.cells.get(point)
        return cell is not None and cell.terrain is Terrain.FLOOR

    def safe_passable(self, point: Coord, risk_limit: int | None = None) -> bool:
        cell = self.cells.get(point)
        limit = self.risk_limit if risk_limit is None else risk_limit
        return cell is not None and cell.terrain is Terrain.FLOOR and cell.risk < limit

    def risk_at(self, point: Coord) -> int | None:
        cell = self.cells.get(point)
        return cell.risk if cell is not None else None

    def active_victims(self) -> list[KnownVictim]:
        return sorted(
            (victim for victim in self.victims.values() if victim.status == "detected"),
            key=lambda victim: victim.id,
        )

    def rescued_victims(self) -> list[KnownVictim]:
        return sorted(
            (victim for victim in self.victims.values() if victim.status == "rescued"),
            key=lambda victim: victim.id,
        )

    @property
    def rescued_count(self) -> int:
        return sum(1 for victim in self.victims.values() if victim.status == "rescued")

    @property
    def remaining_reported(self) -> int:
        return max(0, self.expected_victims - self.rescued_count)

    def frontiers(self) -> list[Coord]:
        frontier: list[Coord] = []
        for point, cell in self.cells.items():
            if cell.terrain is not Terrain.FLOOR:
                continue
            for dx, dy in _CARDINALS:
                neighbor = (point[0] + dx, point[1] + dy)
                if self.in_bounds(neighbor) and neighbor not in self.cells:
                    frontier.append(point)
                    break
        return sorted(frontier)

    # --------------------------------------------------------- serialization
    def to_state(self) -> dict[str, Any]:
        return {
            "version": 1,
            "tick": self.tick,
            "position": list(self.position),
            "command_complete": self.command_complete,
            "comms_up": self.comms_up,
            "mission_status": self.mission_status,
            "cells": [cell.to_state() for cell in self.cells.values()],
            "victims": [victim.to_state() for victim in self.victims.values()],
            "hazards": [hazard.to_state() for hazard in self.hazards.values()],
            "min_confidence": self.min_confidence,
            "last_observation_timestamp": self.last_observation_timestamp,
            "last_rejection": self.last_rejection,
            "rejected_observations": self.rejected_observations,
        }

    @classmethod
    def from_state(cls, base_info: dict[str, Any], state: dict[str, Any]) -> BeliefMap:
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ValueError("unsupported belief checkpoint version")
        belief = cls(
            width=int(base_info["width"]),
            height=int(base_info["height"]),
            base=(int(base_info["base"][0]), int(base_info["base"][1])),
            expected_victims=int(base_info["expected_victims"]),
            sensor_radius=int(base_info["sensor_radius"]),
            risk_limit=int(base_info["risk_limit"]),
        )
        belief.tick = int(state["tick"])
        belief.position = (int(state["position"][0]), int(state["position"][1]))
        belief.command_complete = bool(state.get("command_complete", False))
        belief.comms_up = bool(state.get("comms_up", True))
        belief.mission_status = str(state.get("mission_status", "running"))
        belief.min_confidence = float(
            state.get("min_confidence", DEFAULT_MIN_OBSERVATION_CONFIDENCE)
        )
        raw_last_ts = state.get("last_observation_timestamp")
        belief.last_observation_timestamp = None if raw_last_ts is None else float(raw_last_ts)
        raw_rejection = state.get("last_rejection")
        belief.last_rejection = None if raw_rejection is None else str(raw_rejection)
        belief.rejected_observations = int(state.get("rejected_observations", 0))
        belief.cells = {
            (int(raw["x"]), int(raw["y"])): CellMemory.from_state(raw) for raw in state["cells"]
        }
        belief.victims = {str(raw["id"]): KnownVictim.from_state(raw) for raw in state["victims"]}
        belief.hazards = {str(raw["id"]): KnownHazard.from_state(raw) for raw in state["hazards"]}
        return belief
