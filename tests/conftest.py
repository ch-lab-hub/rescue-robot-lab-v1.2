from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from rescuemind.config import Settings
from rescuemind.models import (
    BrainKind,
    Coord,
    EventSpec,
    HazardKind,
    HazardSpec,
    Scenario,
    VictimSpec,
)


def make_scenario(**overrides: Any) -> Scenario:
    defaults: dict[str, Any] = {
        "name": "unit_test",
        "title": "Unit Test Grid",
        "description": "Small deterministic scenario for unit tests.",
        "difficulty": "training",
        "width": 8,
        "height": 8,
        "agent_start": (0, 0),
        "base": (0, 0),
        "obstacles": (),
        "victims": (VictimSpec(id="V1", x=3, y=0, triage=3),),
        "hazards": (),
        "events": (),
        "battery": 60,
        "rescue_kits": 2,
        "max_steps": 160,
        "sensor_radius": 2,
        "low_battery_threshold": 12,
        "risk_limit": 40,
        "evacuation_risk": 70,
        "return_reserve": 2,
        "rescue_battery_cost": 2,
        "charge_ticks": 2,
        "seed": 0,
    }
    defaults.update(overrides)
    return Scenario(**defaults)


def victim(vid: str, x: int, y: int, triage: int = 3) -> VictimSpec:
    return VictimSpec(id=vid, x=x, y=y, triage=triage)


def hazard(
    kind: HazardKind,
    x: int,
    y: int,
    *,
    radius: int = 2,
    intensity: int = 80,
    decay: int = 5,
    growth: int = 0,
    max_radius: int = 0,
) -> HazardSpec:
    return HazardSpec(
        kind=kind,
        x=x,
        y=y,
        radius=radius,
        intensity=intensity,
        decay_per_tick=decay,
        growth_period=growth,
        max_radius=max_radius,
    )


def event(at_tick: int, event_kind: str, **params: Any) -> EventSpec:
    return EventSpec(at_tick=at_tick, kind=event_kind, params=params)


def wall_line(start: Coord, end: Coord, *, skip: set[Coord] | None = None) -> tuple[Coord, ...]:
    skip = skip or set()
    x0, y0 = start
    x1, y1 = end
    cells: list[Coord] = []
    if x0 == x1:
        step = 1 if y1 >= y0 else -1
        for y in range(y0, y1 + step, step):
            if (x0, y) not in skip:
                cells.append((x0, y))
    elif y0 == y1:
        step = 1 if x1 >= x0 else -1
        for x in range(x0, x1 + step, step):
            if (x, y0) not in skip:
                cells.append((x, y0))
    else:
        raise ValueError("wall_line only supports horizontal/vertical lines")
    return tuple(cells)


@pytest.fixture
def memory() -> Any:
    from rescuemind.memory import MemoryStore

    store = MemoryStore(":memory:")
    try:
        yield store
    finally:
        store.close()


@pytest.fixture
def heuristic_settings(tmp_path: Path) -> Settings:
    return Settings(
        memory_path=tmp_path / "memory.sqlite3",
        brain=BrainKind.HEURISTIC,
        max_decisions=100,
        stall_ticks=60,
        llm_model=None,
        llm_api_key=None,
    )
