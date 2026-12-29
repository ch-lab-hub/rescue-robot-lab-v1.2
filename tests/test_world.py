from __future__ import annotations

import pytest
from conftest import event, hazard, make_scenario, victim

from rescuemind.errors import ScenarioError, ToolError
from rescuemind.models import HazardKind, MissionStatus, Terrain
from rescuemind.sim.world import GridWorld


def test_observation_respects_radius_and_line_of_sight() -> None:
    scenario = make_scenario(
        width=7,
        height=7,
        base=(0, 0),
        agent_start=(0, 0),
        obstacles=((2, 0),),
        victims=(victim("V1", 3, 0),),
        sensor_radius=3,
    )
    world = GridWorld(scenario)
    observation = world.observe()
    assert observation.cell((2, 0)) is not None
    assert observation.cell((2, 0)).terrain is Terrain.WALL
    # The survivor is three cells away but directly behind a wall.
    assert observation.cell((3, 0)) is None
    assert all(cell.victim_id is None for cell in observation.cells)
    assert world.victims["V1"].found_tick is None
    assert world.drain_events() == []


def test_observation_diamond_and_local_victim_sighting() -> None:
    scenario = make_scenario(
        width=7,
        height=7,
        base=(3, 3),
        agent_start=(3, 3),
        victims=(victim("V1", 5, 3, triage=5),),
        sensor_radius=2,
    )
    world = GridWorld(scenario)
    observation = world.observe()
    positions = {cell.pos for cell in observation.cells}
    assert (5, 3) in positions
    assert (5, 5) not in positions  # diagonal corner is outside Manhattan radius
    seen = observation.cell((5, 3))
    assert seen is not None and seen.victim_id == "V1" and seen.triage == 5
    assert observation.command_complete is False
    assert observation.comms_up is True
    events = world.drain_events()
    assert [item.kind for item in events] == ["victim_detected"]
    # Re-observing must not duplicate the detection event.
    world.observe()
    assert world.drain_events() == []


def test_move_battery_and_rescue_lifecycle() -> None:
    world = GridWorld(make_scenario(victims=(victim("V1", 3, 0),)))
    world.drain_events()
    world.move((1, 0))
    world.move((2, 0))
    world.move((3, 0))
    assert world.pos == (3, 0)
    assert world.battery == 57
    assert world.tick == 3
    assert world.path_steps == 3
    observation = world.observe()
    assert observation.cell((3, 0)) is not None
    assert observation.cell((3, 0)).victim_id == "V1"

    rescued = world.rescue_current()
    assert rescued.id == "V1"
    assert rescued.rescued is True and rescued.rescued_tick == 6
    assert world.rescued_count == 1
    assert world.all_rescued is True
    assert world.kits == 1
    assert world.battery == 55
    assert world.tick == 6
    kinds = [item.kind for item in world.drain_events()]
    assert "victim_detected" in kinds and "victim_rescued" in kinds
    with pytest.raises(ToolError, match="no unrescued survivor"):
        world.rescue_current()

    with pytest.raises(ToolError) as finish_error:
        world.finish_mission()
    assert finish_error.value.code == "not_at_base"
    for step in ((2, 0), (1, 0), (0, 0)):
        world.move(step)
    assert world.battery == 52
    world.finish_mission()
    assert world.status is MissionStatus.COMPLETED
    assert world.finish_reason == "all_survivors_rescued"
    with pytest.raises(ToolError) as terminal_error:
        world.move((1, 0))
    assert terminal_error.value.code == "mission_terminal"


def test_premature_finish_and_missing_rescue_kit() -> None:
    world = GridWorld(make_scenario(victims=(victim("V1", 1, 0),), rescue_kits=1))
    with pytest.raises(ToolError) as finish_error:
        world.finish_mission()
    assert finish_error.value.code == "goal_not_met"
    world.move((1, 0))
    world.observe()
    world.kits = 0
    with pytest.raises(ToolError) as rescue_error:
        world.rescue_current()
    assert rescue_error.value.code == "no_rescue_kits"


def test_move_validation_and_budget() -> None:
    world = GridWorld(
        make_scenario(
            obstacles=((1, 0),),
            victims=(victim("V1", 0, 2),),
            battery=20,
            max_steps=3,
        )
    )
    with pytest.raises(ToolError) as diagonal:
        world.move((1, 1))
    assert diagonal.value.code == "not_adjacent"
    with pytest.raises(ToolError) as wall:
        world.move((1, 0))
    assert wall.value.code == "blocked"
    with pytest.raises(ToolError) as outside:
        world.move((-1, 0))
    assert outside.value.code == "blocked"
    world.move((0, 1))
    world.move((0, 2))
    world.move((0, 1))
    with pytest.raises(ToolError) as exhausted:
        world.wait()
    assert exhausted.value.code == "step_budget_exhausted"
    assert world.tick == 3


def test_charge_restores_battery_and_kits_with_tick_cost() -> None:
    world = GridWorld(make_scenario(charge_ticks=2))
    world.battery = 9
    world.kits = 0
    world.charge()
    assert world.battery == world.scenario.battery
    assert world.kits == world.max_kits
    assert world.tick == 2
    assert world.recharges == 1
    kinds = [item.kind for item in world.drain_events()]
    assert "recharged" in kinds


def test_hazards_decay_expand_and_expire() -> None:
    aftershock = hazard(HazardKind.AFTERSHOCK, 4, 4, radius=2, intensity=80, decay=5)
    world = GridWorld(make_scenario(hazards=(aftershock,)))
    assert world.risk_at((4, 4)) == 80
    world.wait()
    assert world.risk_at((4, 4)) == 75
    for _ in range(16):
        world.wait()
    assert world.hazards == []
    assert any(item.kind == "hazard_expired" for item in world.drain_events())

    fire = hazard(
        HazardKind.FIRE,
        4,
        4,
        radius=1,
        intensity=70,
        decay=1,
        growth=2,
        max_radius=3,
    )
    burning = GridWorld(make_scenario(hazards=(fire,)))
    burning.wait()
    assert burning.hazards[0].radius == 1
    burning.wait()
    assert burning.hazards[0].radius == 2
    burning.wait()
    burning.wait()
    assert burning.hazards[0].radius == 3


def test_scheduled_comms_outage_and_restore() -> None:
    outage = event(2, "comms_outage", duration=3)
    world = GridWorld(make_scenario(events=(outage,)))
    assert world.comms_up is True
    world.wait()
    world.wait()
    assert world.comms_up is False
    assert world.observe().comms_up is False
    kinds = [item.kind for item in world.drain_events()]
    assert "comms_outage_started" in kinds
    assert "comms_lost" in kinds
    world.wait()
    world.wait()
    assert world.comms_up is False
    world.wait()
    assert world.comms_up is True
    kinds = [item.kind for item in world.drain_events()]
    assert "comms_restored" in kinds


def test_scheduled_hazard_and_rubble_events() -> None:
    scenario = make_scenario(
        events=(
            event(
                2,
                "hazard",
                kind="fire",
                center=[4, 4],
                radius=2,
                intensity=60,
                decay_per_tick=5,
            ),
            event(1, "rubble", cells=[[1, 0], [2, 1]]),
        )
    )
    world = GridWorld(scenario)
    world.move((1, 0))
    # The rubble event occurs at tick 1 while the robot is at (1,0).
    assert world.tick == 1
    assert (1, 0) not in world.walls
    assert (2, 1) in world.walls
    world.wait()  # tick 2: the scheduled fire is created
    assert world.tick == 2
    assert (4, 4) in {item.pos for item in world.hazards}
    assert world.risk_at((4, 4)) == 60
    kinds = [item.kind for item in world.drain_events()]
    assert "rubble" in kinds and "hazard_started" in kinds


def test_rubble_skips_agent_cell_and_exposure_is_recorded() -> None:
    scenario = make_scenario(events=(event(1, "rubble", cells=[[1, 0], [2, 0]]),))
    world = GridWorld(scenario)
    world.move((1, 0))
    world.wait()  # tick 2; rubble at tick 1 skipped the robot cell
    assert (1, 0) not in world.walls
    assert (2, 0) in world.walls
    assert any(item.kind == "hazard_exposure" for item in world.drain_events()) is False

    hazard_event = event(
        1,
        "hazard",
        kind="aftershock",
        center=[0, 0],
        radius=2,
        intensity=80,
        decay_per_tick=5,
    )
    exposed = GridWorld(make_scenario(events=(hazard_event,)))
    assert exposed.risk_at(exposed.pos) == 0
    exposed.wait()
    assert exposed.risk_at(exposed.pos) == 80
    assert exposed.hazard_exposures == 1
    events = exposed.drain_events()
    assert any(item.kind == "hazard_exposure" for item in events)


def test_world_checkpoint_roundtrip() -> None:
    scenario = make_scenario(
        victims=(victim("V1", 3, 0), victim("V2", 0, 2)),
        hazards=(hazard(HazardKind.FIRE, 5, 5, radius=2, intensity=60, decay=1),),
        events=(event(2, "comms_outage", duration=2),),
    )
    world = GridWorld(scenario)
    world.move((1, 0))
    world.move((2, 0))
    world.move((3, 0))
    world.observe()
    world.rescue_current()
    world.wait()
    world.drain_events()
    state = world.to_state()
    restored = GridWorld.from_state(scenario, state)
    assert restored.to_state() == state
    assert restored.pos == world.pos
    assert restored.status is world.status
    assert restored.pending_events == []


def test_abort_is_terminal_and_idempotent() -> None:
    world = GridWorld(make_scenario())
    world.abort("manual_abort")
    world.abort("second_abort")
    assert world.status is MissionStatus.ABORTED
    assert world.finish_reason == "manual_abort"
    with pytest.raises(ToolError) as error:
        world.wait()
    assert error.value.code == "mission_terminal"


def test_world_requires_valid_scenario() -> None:
    with pytest.raises(ScenarioError):
        GridWorld(make_scenario(width=2))
