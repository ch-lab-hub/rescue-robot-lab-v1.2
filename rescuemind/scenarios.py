"""Scenario loading, validation and deterministic procedural generation."""

from __future__ import annotations

import json
import random
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .errors import ScenarioError
from .models import (
    Coord,
    EventSpec,
    HazardKind,
    HazardSpec,
    Scenario,
    VictimSpec,
)

SCENARIO_DIR = Path(__file__).resolve().parent / "scenarios"
DEFAULT_SCENARIO = "training_ground"
BUILTIN_NAMES = (
    "training_ground",
    "warehouse_fire",
    "subway_aftershock",
    "night_blackout",
)
_DIRECTIONS: tuple[Coord, ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ScenarioError(f"scenario file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ScenarioError(f"scenario file is not valid JSON ({path}): {exc}") from exc


def scenario_from_dict(raw: Any) -> Scenario:
    return Scenario.from_dict(raw)


def load_scenario(name_or_path: str | Path) -> Scenario:
    """Load a built-in scenario by name or a user-provided JSON path."""

    raw_name = str(name_or_path)
    candidate = Path(raw_name).expanduser()
    if candidate.is_file():
        return Scenario.from_dict(_read_json(candidate))
    name = candidate.stem if candidate.suffix == ".json" else raw_name
    if name not in BUILTIN_NAMES:
        available = ", ".join(BUILTIN_NAMES)
        raise ScenarioError(f"unknown scenario {raw_name!r}; built-ins: {available}")
    return Scenario.from_dict(_read_json(SCENARIO_DIR / f"{name}.json"))


def list_scenarios() -> list[Scenario]:
    return [load_scenario(name) for name in BUILTIN_NAMES]


def scenario_summaries() -> list[dict[str, Any]]:
    return [
        {
            "name": scenario.name,
            "title": scenario.title,
            "description": scenario.description,
            "difficulty": scenario.difficulty,
            "expected_victims": scenario.expected_victims,
            "grid_size": [scenario.width, scenario.height],
            "has_hazards": bool(scenario.hazards),
            "has_events": bool(scenario.events),
        }
        for scenario in list_scenarios()
    ]


def _neighbors(point: Coord, width: int, height: int) -> Iterable[Coord]:
    x, y = point
    for dx, dy in _DIRECTIONS:
        nx, ny = x + dx, y + dy
        if 0 <= nx < width and 0 <= ny < height:
            yield (nx, ny)


def _reachable(
    start: Coord,
    blocked: set[Coord],
    width: int,
    height: int,
) -> set[Coord]:
    seen = {start}
    queue: deque[Coord] = deque([start])
    while queue:
        point = queue.popleft()
        for nxt in _neighbors(point, width, height):
            if nxt not in blocked and nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def _risk_connected(
    start: Coord,
    targets: Iterable[Coord],
    blocked: set[Coord],
    hazards: list[HazardSpec],
    width: int,
    height: int,
    risk_limit: int,
) -> bool:
    risky: set[Coord] = set()
    for y in range(height):
        for x in range(width):
            risk = 0
            for hazard in hazards:
                dist = abs(x - hazard.x) + abs(y - hazard.y)
                if dist <= hazard.radius:
                    risk += hazard.intensity - (hazard.intensity * dist) // (hazard.radius + 1)
            if risk >= risk_limit:
                risky.add((x, y))
    reachable = _reachable(start, blocked | risky, width, height)
    return all(target in reachable for target in targets)


def _wall_segment(
    rng: random.Random,
    width: int,
    height: int,
    base: Coord,
    protected: set[Coord],
) -> set[Coord]:
    horizontal = rng.random() < 0.5
    length = rng.randint(4, 8)
    gap_span = rng.randint(1, 2)
    if horizontal:
        y = rng.randint(1, height - 3)
        x0 = rng.randint(1, max(1, width - length - 2))
        coords = {(x0 + i, y) for i in range(length)}
    else:
        x = rng.randint(1, width - 3)
        y0 = rng.randint(1, max(1, height - length - 2))
        coords = {(x, y0 + i) for i in range(length)}
    ordered = sorted(coords)
    if len(ordered) <= gap_span + 2:
        return set()
    gap_start = rng.randint(1, len(ordered) - gap_span - 1)
    for index in range(gap_start, gap_start + gap_span):
        ordered[index] = (-1, -1)
    result = set(ordered)
    result.discard((-1, -1))
    if base in result or any(abs(x - base[0]) + abs(y - base[1]) <= 2 for x, y in result):
        return set()
    if protected.intersection(result):
        return set()
    return result


def generate_scenario(
    seed: int,
    *,
    difficulty: str = "standard",
    name: str | None = None,
) -> Scenario:
    """Generate a deterministic, statically reachable rescue scenario.

    Generated maps deliberately avoid placing hazards on top of survivors or the
    base.  Dynamic hazards are scheduled so that every generated case exercises
    replanning and communication loss without creating impossible geometry.
    """

    if difficulty not in {"training", "standard", "hard"}:
        raise ScenarioError("difficulty must be training, standard or hard")
    rng = random.Random(seed)
    if difficulty == "training":
        width, height, victim_count = 14, 14, 2
        wall_attempts, hazard_count = 5, 0
        battery, kits, sensor_radius = 90, 2, 3
    elif difficulty == "standard":
        width, height, victim_count = 20, 20, 4
        wall_attempts, hazard_count = 11, 2
        battery, kits, sensor_radius = 100, 3, 3
    else:
        width, height, victim_count = 20, 20, 5
        wall_attempts, hazard_count = 15, 3
        battery, kits, sensor_radius = 100, 2, 3

    base: Coord = (0, 0)
    protected: set[Coord] = {base}
    obstacles: set[Coord] = set()
    for _ in range(wall_attempts * 5):
        if len(obstacles) > (width * height) // 4:
            break
        segment = _wall_segment(rng, width, height, base, protected)
        if not segment:
            continue
        trial = obstacles | segment
        open_cells = [(x, y) for y in range(height) for x in range(width) if (x, y) not in trial]
        # Keep the map as one connected component while walls are added.
        reachable = _reachable(base, trial, width, height)
        if len(reachable) == len(open_cells) and len(open_cells) >= width * height * 0.58:
            obstacles = trial
        if len(obstacles) >= wall_attempts * 3:
            break

    reachable_cells = sorted(
        _reachable(base, obstacles, width, height) - {base},
        key=lambda p: (abs(p[0] - base[0]) + abs(p[1] - base[1]), p),
    )
    victim_cells: list[Coord] = []
    candidates = [p for p in reachable_cells if abs(p[0]) + abs(p[1]) >= 5]
    rng.shuffle(candidates)
    for cell in candidates:
        if len(victim_cells) >= victim_count:
            break
        if all(abs(cell[0] - other[0]) + abs(cell[1] - other[1]) >= 3 for other in victim_cells):
            victim_cells.append(cell)
    if len(victim_cells) < victim_count:
        # Fall back to any reachable cells; validation still guarantees reachability.
        for cell in reachable_cells:
            if len(victim_cells) >= victim_count:
                break
            if cell not in victim_cells:
                victim_cells.append(cell)

    victims = tuple(
        VictimSpec(
            id=f"V{index + 1}",
            x=cell[0],
            y=cell[1],
            triage=1 + (seed + index * 3) % 5,
        )
        for index, cell in enumerate(victim_cells)
    )
    victim_set = {v.pos for v in victims}

    hazards: list[HazardSpec] = []
    hazard_centers: list[Coord] = []
    hazard_candidates = [
        p
        for p in reachable_cells
        if p not in victim_set
        and abs(p[0]) + abs(p[1]) >= 5
        and all(abs(p[0] - v.x) + abs(p[1] - v.y) >= 4 for v in victims)
    ]
    rng.shuffle(hazard_candidates)
    kinds = [HazardKind.FIRE, HazardKind.AFTERSHOCK]
    for index, center in enumerate(hazard_candidates):
        if len(hazards) >= hazard_count:
            break
        if any(abs(center[0] - c[0]) + abs(center[1] - c[1]) < 5 for c in hazard_centers):
            continue
        kind = kinds[index % len(kinds)]
        radius = 3 if kind is HazardKind.AFTERSHOCK else 2
        hazard_trial = HazardSpec(
            kind=kind,
            x=center[0],
            y=center[1],
            radius=radius,
            intensity=70 if kind is HazardKind.AFTERSHOCK else 62,
            decay_per_tick=6 if kind is HazardKind.AFTERSHOCK else 2,
            growth_period=12 if kind is HazardKind.FIRE and difficulty == "hard" else 0,
            max_radius=3 if kind is HazardKind.FIRE and difficulty == "hard" else 0,
        )
        if _risk_connected(
            base, victim_set, obstacles, [*hazards, hazard_trial], width, height, risk_limit=40
        ):
            hazards.append(hazard_trial)
            hazard_centers.append(center)

    events: list[EventSpec] = []
    if difficulty != "training":
        events.append(
            EventSpec(at_tick=22 + seed % 8, kind="comms_outage", params={"duration": 14})
        )
        # A non-blocking aftershock that changes routes without disconnecting them.
        safe_centers = [
            p
            for p in reachable_cells
            if p not in victim_set
            and p not in hazard_centers
            and abs(p[0]) + abs(p[1]) >= 5
            and all(abs(p[0] - v.x) + abs(p[1] - v.y) >= 4 for v in victims)
            and all(abs(p[0] - c[0]) + abs(p[1] - c[1]) >= 4 for c in hazard_centers)
        ]
        if safe_centers:
            center = rng.choice(safe_centers)
            event_hazard = HazardSpec(
                kind=HazardKind.AFTERSHOCK,
                x=center[0],
                y=center[1],
                radius=3,
                intensity=65,
                decay_per_tick=7,
            )
            if _risk_connected(
                base,
                victim_set,
                obstacles,
                [*hazards, event_hazard],
                width,
                height,
                risk_limit=40,
            ):
                events.append(
                    EventSpec(
                        at_tick=42 + seed % 9,
                        kind="hazard",
                        params={
                            "kind": "aftershock",
                            "center": [center[0], center[1]],
                            "radius": 3,
                            "intensity": 65,
                            "decay_per_tick": 7,
                        },
                    )
                )

    scenario = Scenario(
        name=name or f"generated_{difficulty}_{seed}",
        title=f"Generated {difficulty} sector #{seed}",
        description=(
            "Procedurally generated collapsed sector with line-of-sight uncertainty, "
            "hazard dynamics and interrupted uplinks."
        ),
        difficulty=difficulty,
        width=width,
        height=height,
        agent_start=base,
        base=base,
        obstacles=tuple(sorted(obstacles)),
        victims=victims,
        hazards=tuple(hazards),
        events=tuple(sorted(events, key=lambda event: event.at_tick)),
        battery=battery,
        rescue_kits=kits,
        max_steps=420 if difficulty != "hard" else 560,
        sensor_radius=sensor_radius,
        low_battery_threshold=22 if difficulty != "training" else 18,
        return_reserve=3,
        seed=seed,
    )
    scenario.validate()
    return scenario
