"""JSONL recording replay adapter (read-only, dependency-free)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..errors import RescueMindError
from ..models import (
    CellObservation,
    HazardKind,
    HazardSighting,
    MissionStatus,
    Observation,
    Terrain,
    ToolCall,
    ToolResult,
)
from .base import readonly_denial

__all__ = [
    "DEFAULT_REPLAY_TTL_S",
    "ReplayExhaustedError",
    "ReplayRobotAdapter",
    "observation_from_dict",
]

# Fallback freshness window applied only when a recording line has expires_at=None.
# Placeholder for replay experiments, not a measured sensor latency bound.
DEFAULT_REPLAY_TTL_S = 1.0  # [unverified]


class ReplayExhaustedError(RescueMindError):
    """Raised by ``ReplayRobotAdapter.observe`` when all recorded lines are consumed."""


def _coord_from_raw(value: Any, label: str) -> tuple[int, int]:
    if isinstance(value, dict):
        value = [value.get("x"), value.get("y")]
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{label} must be [x, y]")
    x, y = value
    if (
        isinstance(x, bool)
        or isinstance(y, bool)
        or not isinstance(x, int)
        or not isinstance(y, int)
    ):
        raise ValueError(f"{label} coordinates must be integers")
    return (x, y)


def observation_from_dict(raw: Any) -> Observation:
    """Deserialize one observation dictionary (as produced by ``Observation.to_dict``)."""

    if not isinstance(raw, dict):
        raise ValueError("observation record must be a JSON object")
    try:
        cells_raw = raw.get("cells", [])
        hazards_raw = raw.get("hazards", [])
        if not isinstance(cells_raw, list) or not isinstance(hazards_raw, list):
            raise ValueError("cells and hazards must be arrays")
        cells = tuple(
            CellObservation(
                x=int(item["x"]),
                y=int(item["y"]),
                terrain=Terrain(str(item["terrain"])),
                risk=int(item["risk"]),
                victim_id=item.get("victim_id"),
                triage=item.get("triage"),
            )
            for item in cells_raw
        )
        hazards = tuple(
            HazardSighting(
                id=str(item["id"]),
                kind=HazardKind(str(item["kind"])),
                x=int(item["x"]),
                y=int(item["y"]),
                radius=int(item["radius"]),
                intensity=int(item["intensity"]),
                decay_per_tick=int(item["decay_per_tick"]),
            )
            for item in hazards_raw
        )
        raw_expires = raw.get("expires_at")
        return Observation(
            tick=int(raw["tick"]),
            position=_coord_from_raw(raw["position"], "position"),
            battery=int(raw["battery"]),
            kits=int(raw["kits"]),
            steps_left=int(raw["steps_left"]),
            cells=cells,
            hazards=hazards,
            comms_up=bool(raw["comms_up"]),
            command_complete=bool(raw["command_complete"]),
            mission_status=MissionStatus(str(raw.get("mission_status", "running"))),
            timestamp=float(raw["timestamp"]) if "timestamp" in raw else 0.0,
            source=str(raw.get("source", "recording")),
            confidence=float(raw.get("confidence", 1.0)),
            expires_at=None if raw_expires is None else float(raw_expires),
        )
    except KeyError as exc:
        raise ValueError(f"observation record missing required field: {exc}") from exc
    except TypeError as exc:
        raise ValueError(f"observation record has invalid field type: {exc}") from exc


class ReplayRobotAdapter:
    """Replays recorded JSONL observations on a local monotonic clock.

    Lines are returned in file order (out-of-order lines are *not* silently
    reordered). Timestamps are shifted onto the injected ``clock`` timebase by a
    constant offset anchored on the first frame, preserving original inter-frame
    spacing and TTLs. Freshness and confidence acceptance is left to the consumer
    (e.g. ``BeliefMap.update``), while replay health counters report what was seen.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Callable[[], float] = time.monotonic,
        default_ttl_s: float | None = DEFAULT_REPLAY_TTL_S,
        source_name: str = "replay",
    ) -> None:
        if default_ttl_s is not None and default_ttl_s < 0.0:
            raise ValueError("default_ttl_s must be non-negative or None")
        self._path = Path(path)
        self._clock = clock
        self._default_ttl_s = default_ttl_s
        self._source_name = source_name
        self._records: list[Observation] = []
        with self._path.open("r", encoding="utf-8") as handle:
            for line_no, line in enumerate(handle, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    raw = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"invalid JSON on line {line_no}: {exc.msg}") from exc
                try:
                    self._records.append(observation_from_dict(raw))
                except ValueError as exc:
                    raise ValueError(f"invalid observation on line {line_no}: {exc}") from exc

        self._cursor = 0
        self._time_offset: float | None = None
        self._prev_raw_timestamp: float | None = None
        self._prev_raw_tick: int | None = None
        self._out_of_order_frames = 0
        self._expired_frames_returned = 0
        self._last_confidence: float | None = None
        self._emergency_stop_requested = False
        self._last_result_tick = 0

    def observe(self) -> Observation:
        if self._cursor >= len(self._records):
            raise ReplayExhaustedError(f"replay recording exhausted: {self._path}")
        raw = self._records[self._cursor]
        self._cursor += 1
        now = self._clock()
        if self._time_offset is None:
            self._time_offset = now - raw.timestamp

        timestamp = raw.timestamp + self._time_offset
        if raw.expires_at is not None:
            expires_at: float | None = raw.expires_at + self._time_offset
        elif self._default_ttl_s is not None:
            expires_at = timestamp + self._default_ttl_s
        else:
            expires_at = None

        out_of_order = (
            self._prev_raw_timestamp is not None and raw.timestamp < self._prev_raw_timestamp
        ) or (self._prev_raw_tick is not None and raw.tick < self._prev_raw_tick)
        if out_of_order:
            self._out_of_order_frames += 1
        self._prev_raw_timestamp = raw.timestamp
        self._prev_raw_tick = raw.tick

        observation = replace(
            raw,
            timestamp=timestamp,
            expires_at=expires_at,
            source=f"{self._source_name}:{raw.source}",
        )
        if observation.is_expired(now):
            self._expired_frames_returned += 1
        self._last_confidence = observation.confidence
        self._last_result_tick = observation.tick
        return observation

    def execute(self, call: ToolCall) -> ToolResult:
        return readonly_denial(call, tick=self._last_result_tick, adapter_name="ReplayRobotAdapter")

    def emergency_stop(self) -> None:
        self._emergency_stop_requested = True

    def health(self) -> dict[str, object]:
        now = self._clock()
        exhausted = self._cursor >= len(self._records)
        return {
            "adapter": "replay",
            "recording_path": str(self._path),
            "readonly": True,
            "healthy": not self._emergency_stop_requested,
            "emergency_stop_requested": self._emergency_stop_requested,
            "frames_total": len(self._records),
            "frames_returned": self._cursor,
            "frames_remaining": len(self._records) - self._cursor,
            "exhausted": exhausted,
            "out_of_order_frames": self._out_of_order_frames,
            "expired_frames_returned": self._expired_frames_returned,
            "last_observation_confidence": self._last_confidence,
            "replay_clock_now": now,
        }
