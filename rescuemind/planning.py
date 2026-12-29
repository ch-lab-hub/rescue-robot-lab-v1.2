"""Risk-aware graph search, information-gain frontier scoring and triage."""

from __future__ import annotations

import heapq
from dataclasses import dataclass

from .belief import BeliefMap, KnownVictim
from .models import Coord

_NEIGHBORS: tuple[Coord, ...] = ((1, 0), (0, 1), (-1, 0), (0, -1))


@dataclass(frozen=True)
class PathPlan:
    """A planned route.  ``path`` excludes the start but includes the goal."""

    path: tuple[Coord, ...]
    cost: float
    risk_cost: float

    @property
    def steps(self) -> int:
        return len(self.path)


@dataclass(frozen=True)
class FrontierCandidate:
    x: int
    y: int
    steps: int
    cost: float
    info_gain: float
    utility: float

    @property
    def pos(self) -> Coord:
        return (self.x, self.y)


@dataclass(frozen=True)
class VictimCandidate:
    id: str
    x: int
    y: int
    triage: int
    age_ticks: int
    steps_to: int | None
    return_steps: int | None
    required_battery: int | None
    feasible_now: bool
    feasible_after_charge: bool
    risk: int | None
    utility: float
    path: tuple[Coord, ...] = ()

    @property
    def pos(self) -> Coord:
        return (self.x, self.y)


def _step_cost(risk: int) -> float:
    return 1.0 + risk / 50.0


def plan_path(
    belief: BeliefMap,
    start: Coord,
    goal: Coord,
    *,
    risk_limit: int | None = None,
    max_expansions: int = 20_000,
) -> PathPlan | None:
    """A* over known floor cells using risk-weighted cost.

    Unknown cells are never traversed.  A zero-length path is a successful plan
    when ``start == goal``; callers must distinguish it from ``None`` (no route).
    """

    limit = belief.risk_limit if risk_limit is None else risk_limit
    if not belief.in_bounds(start) or not belief.in_bounds(goal):
        return None
    if start == goal:
        return PathPlan((), 0.0, 0.0)
    if not belief.safe_passable(goal, limit):
        return None

    counter = 0
    frontier: list[tuple[float, int, float, Coord]] = []
    heapq.heappush(
        frontier, (float(abs(goal[0] - start[0]) + abs(goal[1] - start[1])), counter, 0.0, start)
    )
    came_from: dict[Coord, Coord] = {}
    best_cost: dict[Coord, float] = {start: 0.0}
    expansions = 0

    while frontier:
        _, _, current_cost, current = heapq.heappop(frontier)
        if current_cost > best_cost.get(current, float("inf")):
            continue
        expansions += 1
        if expansions > max_expansions:
            return None
        if current == goal:
            path: list[Coord] = []
            node = current
            while node != start:
                path.append(node)
                node = came_from[node]
            path.reverse()
            risk_cost = sum((belief.risk_at(cell) or 0) for cell in path) / 100.0
            return PathPlan(tuple(path), current_cost, risk_cost)
        for dx, dy in _NEIGHBORS:
            nxt = (current[0] + dx, current[1] + dy)
            if not belief.safe_passable(nxt, limit):
                continue
            step_cost = _step_cost(belief.risk_at(nxt) or 0)
            new_cost = current_cost + step_cost
            if new_cost + 1e-12 >= best_cost.get(nxt, float("inf")):
                continue
            best_cost[nxt] = new_cost
            came_from[nxt] = current
            counter += 1
            heuristic = abs(goal[0] - nxt[0]) + abs(goal[1] - nxt[1])
            heapq.heappush(frontier, (new_cost + heuristic, counter, new_cost, nxt))
    return None


def _frontier_search(
    belief: BeliefMap,
    start: Coord,
    *,
    risk_limit: int,
    max_steps: int | None = None,
) -> dict[Coord, tuple[float, int, tuple[Coord, ...]]]:
    """Single-source Dijkstra returning cost, step count and route for cells."""

    if not belief.in_bounds(start):
        return {}
    results: dict[Coord, tuple[float, int, tuple[Coord, ...]]] = {start: (0.0, 0, ())}
    frontier: list[tuple[float, int, int, Coord, tuple[Coord, ...]]] = [(0.0, 0, 0, start, ())]
    serial = 0
    while frontier:
        cost, steps, _, current, route = heapq.heappop(frontier)
        known = results.get(current)
        if known is None or cost > known[0] + 1e-12:
            continue
        if current != start and max_steps is not None and steps > max_steps:
            continue
        if max_steps is not None and steps >= max_steps:
            continue
        for dx, dy in _NEIGHBORS:
            nxt = (current[0] + dx, current[1] + dy)
            if not belief.safe_passable(nxt, risk_limit):
                continue
            new_cost = cost + _step_cost(belief.risk_at(nxt) or 0)
            new_steps = steps + 1
            if max_steps is not None and new_steps > max_steps:
                continue
            previous = results.get(nxt)
            if previous is not None and previous[0] <= new_cost + 1e-12:
                continue
            new_route = (*route, nxt)
            results[nxt] = (new_cost, new_steps, new_route)
            serial += 1
            heapq.heappush(frontier, (new_cost, new_steps, serial, nxt, new_route))
    return results


def frontier_info_gain(belief: BeliefMap, point: Coord, sensor_radius: int | None = None) -> float:
    radius = belief.sensor_radius if sensor_radius is None else sensor_radius
    gain = 0.0
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            dist = abs(dx) + abs(dy)
            if dist > radius:
                continue
            cell = (point[0] + dx, point[1] + dy)
            if belief.in_bounds(cell) and cell not in belief.cells:
                gain += 1.0 + 0.35 * (radius - dist)
    return gain


def frontier_candidates(
    belief: BeliefMap,
    start: Coord,
    *,
    budget_steps: int = 30,
    risk_limit: int | None = None,
    limit: int = 8,
) -> list[FrontierCandidate]:
    """Rank frontiers by expected information gain divided by travel cost."""

    limit_value = belief.risk_limit if risk_limit is None else risk_limit
    frontier = set(belief.frontiers())
    if not frontier:
        return []
    search = _frontier_search(belief, start, risk_limit=limit_value, max_steps=budget_steps)
    candidates: list[FrontierCandidate] = []
    for point, (cost, steps, _) in search.items():
        if point not in frontier:
            continue
        gain = frontier_info_gain(belief, point)
        if gain <= 0:
            continue
        utility = (gain + 0.5) / (cost + 2.0)
        candidates.append(
            FrontierCandidate(
                x=point[0],
                y=point[1],
                steps=steps,
                cost=cost,
                info_gain=gain,
                utility=utility,
            )
        )
    candidates.sort(key=lambda item: (-item.utility, item.steps, item.y, item.x))
    return candidates[:limit]


def victim_candidates(
    belief: BeliefMap,
    start: Coord,
    *,
    battery: int,
    battery_capacity: int,
    rescue_battery_cost: int,
    return_reserve: int,
    risk_limit: int | None = None,
    limit: int = 8,
) -> list[VictimCandidate]:
    """Score known survivors by triage, waiting time and round-trip feasibility."""

    limit_value = belief.risk_limit if risk_limit is None else risk_limit
    result: list[VictimCandidate] = []
    for victim in belief.active_victims():
        result.append(
            _score_victim(
                belief,
                start,
                victim,
                battery=battery,
                battery_capacity=battery_capacity,
                rescue_battery_cost=rescue_battery_cost,
                return_reserve=return_reserve,
                limit=limit_value,
            )
        )
    result.sort(
        key=lambda item: (
            not item.feasible_now,
            not item.feasible_after_charge,
            -item.utility,
            item.steps_to if item.steps_to is not None else 10**9,
            item.id,
        )
    )
    return result[:limit]


def _score_victim(
    belief: BeliefMap,
    start: Coord,
    victim: KnownVictim,
    *,
    battery: int,
    battery_capacity: int,
    rescue_battery_cost: int,
    return_reserve: int,
    limit: int,
) -> VictimCandidate:
    age = max(0, belief.tick - victim.first_seen_tick)
    outbound = plan_path(belief, start, victim.pos, risk_limit=limit)
    if outbound is None:
        return VictimCandidate(
            id=victim.id,
            x=victim.x,
            y=victim.y,
            triage=victim.triage,
            age_ticks=age,
            steps_to=None,
            return_steps=None,
            required_battery=None,
            feasible_now=False,
            feasible_after_charge=False,
            risk=belief.risk_at(victim.pos),
            utility=0.0,
        )
    inbound = plan_path(belief, victim.pos, belief.base, risk_limit=limit)
    return_steps = inbound.steps if inbound is not None else None
    steps_to = outbound.steps
    if return_steps is None:
        required = None
        feasible_charge = False
    else:
        required = steps_to + rescue_battery_cost + return_steps + return_reserve
        feasible_charge = required <= battery_capacity
    feasible_now = required is not None and required <= battery
    priority_value = victim.triage * 12.0 + 8.0 + min(age, 80) * 0.4
    utility = priority_value / (steps_to + 10.0)
    return VictimCandidate(
        id=victim.id,
        x=victim.x,
        y=victim.y,
        triage=victim.triage,
        age_ticks=age,
        steps_to=steps_to,
        return_steps=return_steps,
        required_battery=required,
        feasible_now=feasible_now,
        feasible_after_charge=feasible_charge,
        risk=belief.risk_at(victim.pos),
        utility=utility,
        path=outbound.path,
    )


def shortest_step_count(
    belief: BeliefMap,
    start: Coord,
    goal: Coord,
    *,
    risk_limit: int | None = None,
) -> int | None:
    plan = plan_path(belief, start, goal, risk_limit=risk_limit)
    return plan.steps if plan is not None else None


def plan_to_safety(
    belief: BeliefMap,
    start: Coord,
    *,
    risk_limit: int | None = None,
    max_steps: int = 24,
) -> PathPlan | None:
    """Find the cheapest route to a cell below the risk limit.

    Unlike :func:`plan_path`, high-risk known cells may be crossed while
    escaping.  They carry a much larger cost so the planner leaves danger by
    the shortest sensible route rather than cutting through a fire.
    """

    limit = belief.risk_limit if risk_limit is None else risk_limit
    if not belief.in_bounds(start):
        return None
    start_cell = belief.cell_at(start)
    if start_cell is not None and start_cell.terrain.value == "floor" and start_cell.risk < limit:
        return PathPlan((), 0.0, 0.0)
    if max_steps <= 0:
        return None

    frontier: list[tuple[float, int, int, Coord, tuple[Coord, ...]]] = [(0.0, 0, 0, start, ())]
    best: dict[Coord, float] = {start: 0.0}
    serial = 0
    while frontier:
        cost, steps, _, current, route = heapq.heappop(frontier)
        if cost > best.get(current, float("inf")) + 1e-12:
            continue
        cell = belief.cell_at(current)
        if (
            current != start
            and cell is not None
            and cell.terrain.value == "floor"
            and cell.risk < limit
        ):
            risk_cost = sum((belief.risk_at(p) or 0) for p in route) / 100.0
            return PathPlan(route, cost, risk_cost)
        if steps >= max_steps:
            continue
        for dx, dy in _NEIGHBORS:
            nxt = (current[0] + dx, current[1] + dy)
            if not belief.is_known_floor(nxt):
                continue
            risk = belief.risk_at(nxt) or 0
            new_cost = cost + 1.0 + risk / 20.0
            if new_cost + 1e-12 >= best.get(nxt, float("inf")):
                continue
            best[nxt] = new_cost
            serial += 1
            heapq.heappush(frontier, (new_cost, steps + 1, serial, nxt, (*route, nxt)))
    return None
