from __future__ import annotations

from conftest import make_scenario, victim

from rescuemind.belief import BeliefMap, CellMemory, KnownVictim
from rescuemind.models import (
    CellObservation,
    Coord,
    HazardKind,
    HazardSighting,
    MissionStatus,
    Observation,
    Terrain,
)
from rescuemind.planning import (
    frontier_candidates,
    frontier_info_gain,
    plan_path,
    plan_to_safety,
    shortest_step_count,
    victim_candidates,
)
from rescuemind.sim.world import GridWorld


def belief_from_ascii(
    rows: list[str],
    *,
    base: Coord = (0, 0),
    risk_limit: int = 40,
    expected: int = 1,
    sensor_radius: int = 2,
    risks: dict[Coord, int] | None = None,
    tick: int = 0,
) -> BeliefMap:
    risks = risks or {}
    height = len(rows)
    width = len(rows[0])
    belief = BeliefMap(
        width=width,
        height=height,
        base=base,
        expected_victims=expected,
        sensor_radius=sensor_radius,
        risk_limit=risk_limit,
    )
    belief.tick = tick
    for y, row in enumerate(rows):
        for x, symbol in enumerate(row):
            if symbol == "?":
                continue
            terrain = Terrain.WALL if symbol == "#" else Terrain.FLOOR
            belief.cells[(x, y)] = CellMemory(
                x=x,
                y=y,
                terrain=terrain,
                risk=risks.get((x, y), 0),
                last_seen_tick=tick,
            )
    return belief


def test_astar_zero_length_path_is_success() -> None:
    belief = belief_from_ascii(["...", "...", "..."])
    plan = plan_path(belief, (1, 1), (1, 1))
    assert plan is not None
    assert plan.path == ()
    assert plan.steps == 0
    assert plan.cost == 0.0


def test_astar_avoids_walls_and_unknown_cells() -> None:
    belief = belief_from_ascii(["..#..", "..#..", "..#..", "..#..", "....."])
    plan = plan_path(belief, (0, 0), (4, 0))
    assert plan is not None
    assert plan.steps == 12
    assert all(belief.is_known_floor(cell) for cell in plan.path)
    assert (2, 0) not in plan.path
    assert plan_path(belief, (0, 0), (4, 4)) is not None

    gap_belief = belief_from_ascii(["..#..", "..#..", "..#..", "..#..", "....."])
    del gap_belief.cells[(2, 4)]
    assert plan_path(gap_belief, (0, 0), (4, 0)) is None
    assert plan_path(belief, (0, 0), (4, 4)) is not None


def test_astar_rejects_unknown_and_unsafe_goals() -> None:
    belief = belief_from_ascii(["...", "...", "..."], risks={(2, 1): 40})
    assert plan_path(belief, (0, 0), (2, 2)) is not None
    belief_unknown = belief_from_ascii(["...", "...", "???"])
    assert plan_path(belief_unknown, (0, 0), (1, 2)) is None
    assert plan_path(belief, (0, 1), (2, 1)) is None
    assert shortest_step_count(belief, (0, 0), (1, 1)) == 2
    assert shortest_step_count(belief, (0, 0), (2, 1)) is None


def test_astar_prefers_detour_around_moderate_risk() -> None:
    belief = belief_from_ascii(
        [".....", ".....", "....."],
        risks={(1, 1): 35, (2, 1): 35, (3, 1): 35},
    )
    plan = plan_path(belief, (0, 1), (4, 1))
    assert plan is not None
    assert plan.steps == 6
    assert (1, 1) not in plan.path
    assert (2, 1) not in plan.path
    assert (3, 1) not in plan.path


def test_frontier_detection_and_information_gain() -> None:
    belief = belief_from_ascii(
        [
            "...??",
            "??#??",
            "..???",
            "?????",
            "?????",
        ]
    )
    frontiers = set(belief.frontiers())
    assert {(2, 0), (1, 2)} <= frontiers
    assert (2, 1) not in frontiers  # a wall is never a frontier
    assert frontier_info_gain(belief, (2, 0)) > 0
    candidates = frontier_candidates(belief, (0, 0), budget_steps=8, limit=5)
    assert candidates
    assert all(item.x >= 0 and item.y >= 0 for item in candidates)
    assert candidates == sorted(
        candidates, key=lambda item: (-item.utility, item.steps, item.y, item.x)
    )
    assert all(item.steps >= 0 and item.info_gain > 0 for item in candidates)


def test_frontiers_empty_when_map_fully_known() -> None:
    belief = belief_from_ascii(["...", "...", "..."])
    assert belief.frontiers() == []
    assert frontier_candidates(belief, (0, 0)) == []


def test_victim_candidates_triage_battery_and_ordering() -> None:
    belief = belief_from_ascii(["........"] * 8, tick=5)
    belief.victims["V1"] = KnownVictim(
        id="V1", x=5, y=0, triage=5, first_seen_tick=0, last_seen_tick=5
    )
    belief.victims["V2"] = KnownVictim(
        id="V2", x=2, y=0, triage=1, first_seen_tick=0, last_seen_tick=5
    )
    candidates = victim_candidates(
        belief,
        (0, 0),
        battery=20,
        battery_capacity=60,
        rescue_battery_cost=3,
        return_reserve=3,
    )
    assert [item.id for item in candidates] == ["V1", "V2"]
    first, second = candidates
    assert first.required_battery == 5 + 3 + 5 + 3
    assert second.required_battery == 2 + 3 + 2 + 3
    assert first.feasible_now and second.feasible_now
    assert first.age_ticks == 5
    assert first.utility > second.utility

    tight = victim_candidates(
        belief,
        (0, 0),
        battery=12,
        battery_capacity=12,
        rescue_battery_cost=3,
        return_reserve=3,
    )
    assert [item.id for item in tight] == ["V2", "V1"]
    assert tight[0].feasible_now is True
    assert tight[1].feasible_now is False
    assert tight[1].feasible_after_charge is False


def test_victim_candidate_unreachable_is_infeasible() -> None:
    belief = belief_from_ascii([".#.", ".#.", ".#."])
    belief.victims["V1"] = KnownVictim(id="V1", x=2, y=0, triage=4)
    candidates = victim_candidates(
        belief,
        (0, 0),
        battery=50,
        battery_capacity=60,
        rescue_battery_cost=3,
        return_reserve=3,
    )
    assert len(candidates) == 1
    assert candidates[0].feasible_now is False
    assert candidates[0].steps_to is None
    assert candidates[0].utility == 0.0


def test_plan_to_safety_escapes_high_risk_cells() -> None:
    belief = belief_from_ascii([".....", ".....", "....."], risks={(2, 2): 80, (1, 2): 60})
    plan = plan_to_safety(belief, (2, 2), max_steps=8)
    assert plan is not None
    assert plan.path
    assert (plan.path[-1]) != (2, 2)
    final_risk = belief.risk_at(plan.path[-1])
    assert final_risk is not None and final_risk < 40
    assert plan_to_safety(belief, (0, 0)) is not None
    assert plan_to_safety(belief, (0, 0)).steps == 0  # type: ignore[union-attr]
    assert plan_to_safety(belief, (2, 2), max_steps=0) is None


def test_belief_update_tracks_known_victims_hazards_and_staleness() -> None:
    world = GridWorld(
        make_scenario(
            sensor_radius=3,
            victims=(victim("V1", 2, 0, triage=4),),
        )
    )
    observation = world.observe()
    belief = BeliefMap(
        width=world.width,
        height=world.height,
        base=world.base,
        expected_victims=1,
        sensor_radius=3,
        risk_limit=40,
    )
    belief.update(observation)
    assert observation.position == (0, 0)
    assert (0, 0) in belief.cells
    assert belief.victims["V1"].status == "detected"
    assert belief.cells[(2, 0)].victim_id == "V1"
    assert belief.frontiers()
    assert belief.explored_ratio() > 0

    belief.mark_rescued("V1")
    assert belief.rescued_count == 1
    assert belief.remaining_reported == 0
    assert belief.cells[(2, 0)].victim_id is None
    assert not belief.active_victims()

    sighting = HazardSighting(
        id="H0",
        kind=HazardKind.FIRE,
        x=1,
        y=1,
        radius=2,
        intensity=70,
        decay_per_tick=2,
    )
    observation_with_hazard = Observation(
        tick=3,
        position=(0, 0),
        battery=50,
        kits=1,
        steps_left=10,
        cells=(
            CellObservation(x=0, y=0, terrain=Terrain.FLOOR, risk=0),
            CellObservation(x=1, y=0, terrain=Terrain.FLOOR, risk=30),
        ),
        hazards=(sighting,),
        comms_up=False,
        command_complete=False,
        mission_status=MissionStatus.RUNNING,
    )
    belief.update(observation_with_hazard)
    assert belief.cells[(1, 0)].risk == 30
    # Stale risk of cells that were not observed again is retained.
    assert (2, 0) in belief.cells
    assert "H0" in belief.hazards
    assert belief.tick == 3 and belief.comms_up is False

    observation_without_hazard = Observation(
        tick=4,
        position=(0, 0),
        battery=50,
        kits=1,
        steps_left=9,
        cells=observation_with_hazard.cells,
        hazards=(),
        comms_up=True,
        command_complete=False,
    )
    belief.update(observation_without_hazard)
    assert "H0" in belief.hazards
    assert belief.hazards["H0"].last_seen_tick == 3


def test_belief_checkpoint_roundtrip() -> None:
    world = GridWorld(make_scenario(sensor_radius=3, victims=(victim("V1", 2, 0),)))
    belief = BeliefMap(
        width=world.width,
        height=world.height,
        base=world.base,
        expected_victims=1,
        sensor_radius=3,
        risk_limit=40,
    )
    belief.update(world.observe())
    belief.mark_rescued("V1")
    state = belief.to_state()
    restored = BeliefMap.from_state(
        {
            "width": world.width,
            "height": world.height,
            "base": list(world.base),
            "expected_victims": 1,
            "sensor_radius": 3,
            "risk_limit": 40,
        },
        state,
    )
    assert restored.to_state() == state
    assert restored.rescued_count == 1
