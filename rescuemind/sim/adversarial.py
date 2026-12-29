"""Fault-injecting wrapper around ``GridWorld`` for adversarial simulation.

Fault modes (independently configurable in ``AdversarialConfig``):
1. ``delay_ticks``: observation latency (deliver frame captured N ticks earlier, 1-3 supported).
2. ``packet_loss_rate``: dropped polls return the previously delivered observation unchanged.
3. ``drift_cells``: localization offset in [-N, +N] cells (N=1 for +/-1 cell); applied to the
   reported pose and to local cell/hazard coordinates consistently.
4. ``risk_stale_ticks``: per-cell risk readouts use a sample-and-hold cache that only refreshes
   every ``risk_stale_ticks`` capture ticks; terrain/victim fields are unaffected.
5. ``bms_jump_delta`` / ``bms_jump_probability``: reported battery jumps by +/- magnitude with
   given probability per poll (ground-truth battery is untouched).
6. ``stuck_probability``: an attempted physical move advances the world by one tick (via
   ``GridWorld.wait()``) without changing position, so tick advances while pose does not.

Boundary rule: physics runs on the wrapped ground-truth ``GridWorld``. Faults corrupt what
crosses the sensor/observation boundary (``observe()``) and physical motion outcome (``move``).
``ground_truth`` is exposed ONLY for offline scoring; brains and ``SafetyGovernor`` must never
read it (the governor receives a ``PerceivedWorldView`` plus ``BeliefMap`` instead).
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from types import SimpleNamespace

from ..belief import BeliefMap
from ..models import (
    CellObservation,
    Coord,
    HazardSighting,
    MissionStatus,
    Observation,
)
from .world import GridWorld, VictimState, WorldEvent

MAX_OBSERVATION_DELAY_TICKS = 3  # Stage B spec: configurable observation delay is 1-3 ticks.
MAX_LOCALIZATION_DRIFT_CELLS = 1  # Stage B spec: localization drift is +/-1 cell.

# Unmeasured placeholder fault parameters used by the default sweep profiles.
# They model assumptions about real sensor/vehicle faults, not measured data.
SIM_TICK_MONOTONIC_S = 1.0  # [unverified]
PRESET_DELAY_TICKS = 2  # [unverified]
PRESET_PACKET_LOSS_RATE = 0.3  # [unverified]
PRESET_DRIFT_CELLS = 1  # [unverified]
PRESET_RISK_STALE_TICKS = 10  # [unverified]
PRESET_BMS_JUMP_DELTA = 20  # [unverified]
PRESET_BMS_JUMP_PROBABILITY = 0.25  # [unverified]
PRESET_STUCK_PROBABILITY = 0.3  # [unverified]

FAULT_TAGS: tuple[str, ...] = (
    "observation_delay",
    "packet_loss",
    "localization_drift",
    "risk_staleness",
    "bms_jump",
    "motion_stuck",
)


@dataclass(frozen=True)
class AdversarialConfig:
    name: str
    delay_ticks: int = 0
    packet_loss_rate: float = 0.0
    drift_cells: int = 0
    risk_stale_ticks: int = 0
    bms_jump_delta: int = 0
    bms_jump_probability: float = 0.0
    stuck_probability: float = 0.0

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("fault config name must be non-empty")
        if not 0 <= self.delay_ticks <= MAX_OBSERVATION_DELAY_TICKS:
            raise ValueError(f"delay_ticks must be within 0..{MAX_OBSERVATION_DELAY_TICKS}")
        if not 0.0 <= self.packet_loss_rate < 1.0:
            raise ValueError("packet_loss_rate must be within [0.0, 1.0)")
        if not 0 <= self.drift_cells <= MAX_LOCALIZATION_DRIFT_CELLS:
            raise ValueError(f"drift_cells must be within 0..{MAX_LOCALIZATION_DRIFT_CELLS}")
        if self.risk_stale_ticks < 0:
            raise ValueError("risk_stale_ticks must be non-negative")
        if self.bms_jump_delta < 0:
            raise ValueError("bms_jump_delta magnitude must be non-negative")
        if not 0.0 <= self.bms_jump_probability <= 1.0:
            raise ValueError("bms_jump_probability must be within [0.0, 1.0]")
        if not 0.0 <= self.stuck_probability <= 1.0:
            raise ValueError("stuck_probability must be within [0.0, 1.0]")

    def active_faults(self) -> tuple[str, ...]:
        active: list[str] = []
        if self.delay_ticks > 0:
            active.append("observation_delay")
        if self.packet_loss_rate > 0.0:
            active.append("packet_loss")
        if self.drift_cells > 0:
            active.append("localization_drift")
        if self.risk_stale_ticks > 0:
            active.append("risk_staleness")
        if self.bms_jump_delta > 0 and self.bms_jump_probability > 0.0:
            active.append("bms_jump")
        if self.stuck_probability > 0.0:
            active.append("motion_stuck")
        return tuple(active)


def fault_profiles() -> dict[str, AdversarialConfig]:
    """Return the 5 fault configurations used by ``scripts/adversarial_sweep.py``.

    Together they exercise all 6 fault modes: 3 single-fault configurations plus
    2 multi-fault combinations. A zero-fault baseline is run separately as reference.
    """

    return {
        "obs_delay_2": AdversarialConfig(
            name="obs_delay_2",
            delay_ticks=PRESET_DELAY_TICKS,
        ),
        "packet_loss_30": AdversarialConfig(
            name="packet_loss_30",
            packet_loss_rate=PRESET_PACKET_LOSS_RATE,
        ),
        "loc_drift_pm1": AdversarialConfig(
            name="loc_drift_pm1",
            drift_cells=PRESET_DRIFT_CELLS,
        ),
        "risk_stale_bms_spike": AdversarialConfig(
            name="risk_stale_bms_spike",
            risk_stale_ticks=PRESET_RISK_STALE_TICKS,
            bms_jump_delta=PRESET_BMS_JUMP_DELTA,
            bms_jump_probability=PRESET_BMS_JUMP_PROBABILITY,
        ),
        "motion_stuck_bms_combo": AdversarialConfig(
            name="motion_stuck_bms_combo",
            stuck_probability=PRESET_STUCK_PROBABILITY,
            bms_jump_delta=PRESET_BMS_JUMP_DELTA,
            bms_jump_probability=PRESET_BMS_JUMP_PROBABILITY,
        ),
    }


class PerceivedWorldView:
    """The world attributes ``SafetyGovernor`` reads, sourced from belief + last observation.

    On real hardware a safety monitor never has oracle ground truth: it checks pose,
    battery and hazards from the perception pipeline. Passing this view to the
    unmodified ``SafetyGovernor`` preserves every invariant formula while letting
    sensor faults propagate into safety decisions.
    """

    def __init__(
        self,
        *,
        belief: BeliefMap,
        observation: Observation,
        terminal: bool,
        status: MissionStatus,
        max_kits: int,
    ) -> None:
        self._belief = belief
        self._observation = observation
        self.terminal = terminal
        self.status = status
        self.pos: Coord = belief.position
        self.battery = observation.battery
        self.kits = observation.kits
        self.max_kits = max_kits
        self.steps_left = observation.steps_left
        self.all_rescued = observation.command_complete

    def active_victim_at(self, point: Coord) -> object | None:
        for victim in self._belief.active_victims():
            if victim.pos == point:
                return SimpleNamespace(id=victim.id, x=victim.x, y=victim.y)
        return None


class AdversarialWorld:
    """Wraps a ``GridWorld`` and injects configured sensor and motion faults."""

    def __init__(
        self,
        world: GridWorld,
        config: AdversarialConfig,
        *,
        seed: int = 0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._world = world
        self.config = config
        self._rng = random.Random(seed)
        self._base_monotonic = float(clock())
        self._history: dict[int, Observation] = {}
        self._last_delivered: Observation | None = None
        self._risk_hold: dict[Coord, tuple[int, int]] = {}
        self._drift_offset: tuple[int, int] = self._sample_drift(config.drift_cells)
        self.fault_counts: dict[str, int] = {
            "observation_delay_delivered": 0,
            "packet_drops": 0,
            "drifted_observations": 0,
            "risk_stale_cells": 0,
            "bms_jumps": 0,
            "motion_stuck": 0,
        }

    def _sample_drift(self, magnitude: int) -> tuple[int, int]:
        if magnitude <= 0:
            return (0, 0)
        candidates = [
            (dx, dy)
            for dx in range(-magnitude, magnitude + 1)
            for dy in range(-magnitude, magnitude + 1)
            if (dx, dy) != (0, 0)
        ]
        return self._rng.choice(candidates)

    @property
    def ground_truth(self) -> GridWorld:
        """Ground-truth simulator instance, for offline scoring only."""

        return self._world

    @property
    def last_observation(self) -> Observation | None:
        return self._last_delivered

    # ------------------------------------------------------ delegated state
    @property
    def tick(self) -> int:
        return self._world.tick

    @property
    def pos(self) -> Coord:
        return self._world.pos

    @property
    def battery(self) -> int:
        return self._world.battery

    @property
    def kits(self) -> int:
        return self._world.kits

    @property
    def max_kits(self) -> int:
        return self._world.max_kits

    @property
    def steps_left(self) -> int:
        return self._world.steps_left

    @property
    def status(self) -> MissionStatus:
        return self._world.status

    @property
    def terminal(self) -> bool:
        return self._world.terminal

    @property
    def all_rescued(self) -> bool:
        return self._world.all_rescued

    @property
    def comms_up(self) -> bool:
        return self._world.comms_up

    @property
    def base(self) -> Coord:
        return self._world.base

    @property
    def width(self) -> int:
        return self._world.width

    @property
    def height(self) -> int:
        return self._world.height

    @property
    def rescued_count(self) -> int:
        return self._world.rescued_count

    @property
    def hazard_exposures(self) -> int:
        return self._world.hazard_exposures

    def active_victim_at(self, point: Coord) -> VictimState | None:
        return self._world.active_victim_at(point)

    def risk_at(self, point: Coord) -> int:
        """Ground-truth risk (environment query, not for brain belief fabrication)."""

        return self._world.risk_at(point)

    def drain_events(self) -> list[WorldEvent]:
        return self._world.drain_events()

    # ------------------------------------------------------ faulted boundary
    def observe(self) -> Observation:
        world_tick = self._world.tick
        raw = self._world.observe()
        self._history[world_tick] = raw
        oldest_kept = max(0, world_tick - max(self.config.delay_ticks + 2, 16))
        for tick_key in [key for key in self._history if key < oldest_kept]:
            del self._history[tick_key]

        u_loss = self._rng.random()
        u_bms = self._rng.random()

        # Packet loss: sensor poll dropped, upstream receives the previous frame unchanged.
        if self._last_delivered is not None and u_loss < self.config.packet_loss_rate:
            self.fault_counts["packet_drops"] += 1
            return self._last_delivered

        capture_tick = max(0, world_tick - self.config.delay_ticks)
        source_obs = self._history.get(capture_tick, raw)
        if capture_tick != world_tick:
            self.fault_counts["observation_delay_delivered"] += 1

        risk_cells: list[CellObservation] = []
        for cell in source_obs.cells:
            risk = self._held_risk(cell.pos, cell.risk, capture_tick)
            risk_cells.append(
                CellObservation(
                    x=cell.x,
                    y=cell.y,
                    terrain=cell.terrain,
                    risk=risk,
                    victim_id=cell.victim_id,
                    triage=cell.triage,
                )
            )

        battery = raw.battery
        if (
            self.config.bms_jump_delta > 0
            and self.config.bms_jump_probability > 0.0
            and u_bms < self.config.bms_jump_probability
        ):
            sign = self._rng.choice((-1, 1))
            jumped = raw.battery + sign * self.config.bms_jump_delta
            battery = max(0, min(self._world.scenario.battery, jumped))
            self.fault_counts["bms_jumps"] += 1

        dx, dy = self._drift_offset
        pos = source_obs.position
        if dx != 0 or dy != 0:
            pos = self._clamped_pos(pos[0] + dx, pos[1] + dy)
            shifted_cells: list[CellObservation] = []
            for cell in risk_cells:
                nx, ny = cell.x + dx, cell.y + dy
                if 0 <= nx < self.width and 0 <= ny < self.height:
                    shifted_cells.append(replace(cell, x=nx, y=ny))
            risk_cells = shifted_cells
            shifted_hazards: tuple[HazardSighting, ...] = tuple(
                replace(h, x=h.x + dx, y=h.y + dy)
                for h in source_obs.hazards
                if 0 <= h.x + dx < self.width and 0 <= h.y + dy < self.height
            )
            self.fault_counts["drifted_observations"] += 1
        else:
            shifted_hazards = source_obs.hazards

        observation = replace(
            source_obs,
            position=pos,
            battery=battery,
            cells=tuple(risk_cells),
            hazards=shifted_hazards,
            timestamp=self._base_monotonic + capture_tick * SIM_TICK_MONOTONIC_S,
            source="adversarial",
            confidence=1.0,
            expires_at=None,
        )
        self._last_delivered = observation
        return observation

    def _held_risk(self, pos: Coord, current_risk: int, capture_tick: int) -> int:
        if self.config.risk_stale_ticks <= 0:
            return current_risk
        held = self._risk_hold.get(pos)
        if held is None or capture_tick - held[1] >= self.config.risk_stale_ticks:
            self._risk_hold[pos] = (current_risk, capture_tick)
            return current_risk
        if held[0] != current_risk:
            self.fault_counts["risk_stale_cells"] += 1
        return held[0]

    def _clamped_pos(self, x: int, y: int) -> Coord:
        return (max(0, min(self.width - 1, x)), max(0, min(self.height - 1, y)))

    def move(self, step: Coord) -> None:
        if self._rng.random() < self.config.stuck_probability:
            # Motor/controller stall: position stays, time (tick) and hazard dynamics advance.
            self.fault_counts["motion_stuck"] += 1
            self._world.wait()
            return
        self._world.move(step)

    def wait(self) -> None:
        self._world.wait()

    def charge(self) -> None:
        self._world.charge()

    def rescue_current(self) -> VictimState:
        return self._world.rescue_current()

    def finish_mission(self) -> None:
        self._world.finish_mission()

    def abort(self, reason: str) -> None:
        self._world.abort(reason)
