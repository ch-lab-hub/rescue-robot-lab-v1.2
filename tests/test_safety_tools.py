from __future__ import annotations

from dataclasses import dataclass

import pytest
from conftest import hazard, make_scenario, victim

from rescuemind.belief import BeliefMap
from rescuemind.control import ControlChannel
from rescuemind.errors import ToolError
from rescuemind.models import HazardKind, HazardSpec, ToolCall, ToolOutcome
from rescuemind.safety import SafetyGovernor
from rescuemind.sim.world import GridWorld
from rescuemind.tools import ToolExecutor, ToolRegistry


@dataclass
class Env:
    scenario: object
    world: GridWorld
    belief: BeliefMap
    control: ControlChannel
    governor: SafetyGovernor
    executor: ToolExecutor
    memory: object


def make_env(scenario, memory, control: ControlChannel | None = None) -> Env:
    world = GridWorld(scenario)
    observation = world.observe()
    belief = BeliefMap(
        width=scenario.width,
        height=scenario.height,
        base=scenario.base,
        expected_victims=scenario.expected_victims,
        sensor_radius=scenario.sensor_radius,
        risk_limit=scenario.risk_limit,
    )
    belief.update(observation)
    world.drain_events()
    control = control or ControlChannel()
    governor = SafetyGovernor(scenario, control)
    executor = ToolExecutor(
        world=world,
        belief=belief,
        memory=memory,
        mission_id="msn_test",
        run_id="run_test",
        governor=governor,
        control=control,
    )
    return Env(scenario, world, belief, control, governor, executor, memory)


def call(name: str, **arguments: object) -> ToolCall:
    return ToolCall(call_id="c001-0", name=name, arguments=dict(arguments))


def refresh(env: Env) -> None:
    env.belief.update(env.world.observe())
    env.world.drain_events()


def test_unknown_premature_and_noop_actions_are_denied(memory) -> None:
    env = make_env(make_scenario(), memory)
    assert (
        env.governor.authorize(call("finish_mission"), env.world, env.belief).code == "goal_not_met"
    )
    assert (
        env.governor.authorize(call("rescue_victim"), env.world, env.belief).code
        == "no_victim_here"
    )
    assert env.governor.authorize(call("charge"), env.world, env.belief).code == "already_full"
    assert (
        env.governor.authorize(call("move", direction="west"), env.world, env.belief).code
        == "unknown_or_blocked"
    )
    assert (
        env.governor.authorize(call("move", direction="north"), env.world, env.belief).code
        == "unknown_or_blocked"
    )
    assert (
        env.governor.authorize(call("shell", command="whoami"), env.world, env.belief).code
        == "unknown_tool"
    )
    assert (
        env.governor.authorize(call("move", direction="east"), env.world, env.belief).allowed
        is True
    )
    env.world.battery = 10
    env.world.kits = 0
    assert env.governor.authorize(call("charge"), env.world, env.belief).allowed is True


def test_tool_registry_normalizes_and_rejects_bad_arguments() -> None:
    assert ToolRegistry.normalize("navigate_to", {"x": 1, "y": 2}) == {
        "x": 1,
        "y": 2,
        "max_steps": 8,
    }
    assert ToolRegistry.normalize("evacuate", {}) == {"max_steps": 4}
    assert ToolRegistry.normalize("remember", {"note": "  keep door clear  "}) == {
        "note": "keep door clear",
        "importance": 0.6,
    }
    assert ToolRegistry.normalize("update_plan", {"steps": [" A ", "B"]}) == {"steps": ["A", "B"]}
    with pytest.raises(ToolError) as error:
        ToolRegistry.normalize("navigate_to", {"x": 1})
    assert error.value.code == "invalid_arguments"
    for name, args in [
        ("navigate_to", {"x": True, "y": 2}),
        ("navigate_to", {"x": 1, "y": 2, "max_steps": 31}),
        ("navigate_to", {"x": 1, "y": 2, "extra": 1}),
        ("navigate_to", {"x": 1.0, "y": 2}),
        ("move", {"direction": "diagonal"}),
        ("wait", {"reason": "x" * 201}),
        ("update_plan", {"steps": []}),
        ("update_plan", {"steps": ["x"] * 7}),
        ("remember", {"note": "x", "importance": 1.5}),
        ("query_memory", {"query": "x", "limit": 9}),
        ("finish_mission", {"summary": "x" * 501}),
        ("unknown_tool", {}),
    ]:
        with pytest.raises(ToolError):
            ToolRegistry.normalize(name, args)
    with pytest.raises(ToolError):
        ToolRegistry.normalize("move", "north")  # type: ignore[arg-type]


def test_navigate_macro_rescue_return_finish_flow(memory) -> None:
    env = make_env(make_scenario(), memory)
    world, belief, governor, executor = env.world, env.belief, env.governor, env.executor

    first = call("navigate_to", x=2, y=0, max_steps=1)
    assert governor.authorize(first, world, belief).allowed
    result = executor.execute(first)
    assert result.ok is True
    assert result.outcome is ToolOutcome.NOOP
    assert result.code == "partial"
    assert result.data["steps_taken"] == 1
    assert result.data["arrived"] is False
    certificate = result.data["safety_certificate"]
    assert certificate["kind"] == "navigate"
    assert certificate["battery_margin"] >= 0
    assert certificate["battery_required"] == 2 + 2 + 2  # outbound + return + reserve
    assert world.pos == (1, 0)
    assert world.tick == 1
    assert belief.position == (1, 0)
    assert belief.active_victims() and belief.active_victims()[0].id == "V1"

    second = call("navigate_to", x=2, y=0, max_steps=1)
    assert governor.authorize(second, world, belief).allowed
    result = executor.execute(second)
    assert result.data["arrived"] is True and world.pos == (2, 0)
    third = call("navigate_to", x=3, y=0, max_steps=1)
    assert governor.authorize(third, world, belief).allowed
    assert executor.execute(third).data["arrived"] is True
    assert world.pos == (3, 0)

    rescue = call("rescue_victim")
    assert governor.authorize(rescue, world, belief).allowed
    result = executor.execute(rescue)
    assert result.ok is True
    assert result.data["victim_id"] == "V1"
    assert result.data["safety_certificate"]["kind"] == "rescue"
    assert result.data["safety_certificate"]["battery_margin"] >= 0
    assert world.rescued_count == 1 and belief.rescued_count == 1
    assert any(item["kind"] == "victim_rescued" for item in result.data["world_events"])
    assert governor.authorize(call("rescue_victim"), world, belief).code == "no_victim_here"
    assert governor.authorize(call("finish_mission"), world, belief).code == "not_at_base"

    home = call("navigate_to", x=0, y=0, max_steps=8)
    assert governor.authorize(home, world, belief).allowed
    result = executor.execute(home)
    assert result.data["arrived"] is True and world.pos == (0, 0)
    finish = call("finish_mission", summary="unit test complete")
    assert governor.authorize(finish, world, belief).allowed
    result = executor.execute(finish)
    assert result.ok is True and world.status.value == "completed"
    assert world.finish_reason == "all_survivors_rescued"


def test_navigate_to_unknown_and_unsafe_targets_are_denied(memory) -> None:
    env = make_env(
        make_scenario(
            victims=(victim("V1", 4, 0),),
            hazards=(hazard(HazardKind.FIRE, 2, 0, radius=2, intensity=80, decay=5),),
        ),
        memory,
    )
    denied = env.governor.authorize(call("move", direction="east"), env.world, env.belief)
    assert denied.allowed is False and denied.code == "unsafe_destination"
    denied = env.governor.authorize(call("navigate_to", x=1, y=0), env.world, env.belief)
    assert denied.code == "unsafe_target"
    denied = env.governor.authorize(call("navigate_to", x=4, y=0), env.world, env.belief)
    assert denied.code == "unknown_or_blocked"
    denied = env.governor.authorize(call("navigate_to", x=99, y=0), env.world, env.belief)
    assert denied.code == "out_of_bounds"
    assert env.governor.authorize(call("wait"), env.world, env.belief).allowed


def test_low_battery_rule_allows_only_return_route(memory) -> None:
    env = make_env(make_scenario(low_battery_threshold=12, victims=(victim("V1", 5, 0),)), memory)
    env.world.pos = (2, 0)
    env.world.battery = 12
    refresh(env)
    denied = env.governor.authorize(call("move", direction="east"), env.world, env.belief)
    assert denied.allowed is False and denied.code == "low_battery_return"
    home = call("navigate_to", x=0, y=0, max_steps=4)
    assert env.governor.authorize(home, env.world, env.belief).allowed
    result = env.executor.execute(home)
    assert result.data["arrived"] is True
    assert env.world.pos == (0, 0)
    assert env.world.battery == 10


def test_reserve_rule_blocks_trip_that_cannot_return(memory) -> None:
    env = make_env(
        make_scenario(
            low_battery_threshold=0,
            return_reserve=2,
            battery=60,
            victims=(victim("V1", 5, 0),),
        ),
        memory,
    )
    env.world.pos = (1, 0)
    env.world.battery = 4
    refresh(env)
    denied = env.governor.authorize(call("move", direction="east"), env.world, env.belief)
    assert denied.allowed is False and denied.code == "battery_reserve"
    denied = env.governor.authorize(call("navigate_to", x=2, y=0), env.world, env.belief)
    assert denied.code == "battery_reserve"
    home = call("navigate_to", x=0, y=0, max_steps=4)
    assert env.governor.authorize(home, env.world, env.belief).allowed


def test_rescue_requires_kits_and_battery_reserve(memory) -> None:
    env = make_env(
        make_scenario(
            low_battery_threshold=1,
            return_reserve=2,
            rescue_battery_cost=2,
            rescue_kits=1,
            victims=(victim("V1", 1, 0),),
        ),
        memory,
    )
    move = call("move", direction="east")
    assert env.governor.authorize(move, env.world, env.belief).allowed
    env.executor.execute(move)
    env.world.kits = 0
    assert (
        env.governor.authorize(call("rescue_victim"), env.world, env.belief).code
        == "no_rescue_kits"
    )
    env.world.kits = 1
    env.world.battery = 4
    assert (
        env.governor.authorize(call("rescue_victim"), env.world, env.belief).code
        == "battery_reserve"
    )
    env.world.battery = 5
    rescue = call("rescue_victim")
    assert env.governor.authorize(rescue, env.world, env.belief).allowed
    result = env.executor.execute(rescue)
    assert result.ok is True
    assert env.world.battery == 3
    assert env.world.kits == 0


def test_charge_and_wait_execute_through_tool_gateway(memory) -> None:
    env = make_env(make_scenario(charge_ticks=2), memory)
    env.world.battery = 7
    env.world.kits = 0
    charge = call("charge")
    assert env.governor.authorize(charge, env.world, env.belief).allowed
    result = env.executor.execute(charge)
    assert result.ok is True and result.data["battery"] == 60 and result.data["kits"] == 2
    assert env.world.tick == 2 and env.world.recharges == 1
    assert env.governor.authorize(call("charge"), env.world, env.belief).code == "already_full"
    wait = call("wait", reason="observe")
    assert env.governor.authorize(wait, env.world, env.belief).allowed
    result = env.executor.execute(wait)
    assert result.ok is True and env.world.tick == 3


def test_finish_is_denied_while_base_is_hazardous(memory) -> None:
    env = make_env(make_scenario(), memory)
    env.world.victims["V1"].rescued = True
    env.world.rescued_count = 1
    env.world._add_hazard(
        HazardSpec(
            kind=HazardKind.FIRE,
            x=0,
            y=0,
            radius=1,
            intensity=80,
            decay_per_tick=1,
            growth_period=0,
            max_radius=0,
        ),
        born_tick=0,
        announce=False,
    )
    refresh(env)
    assert env.world.all_rescued is True
    assert env.world.risk_at(env.world.pos) >= env.scenario.risk_limit
    decision = env.governor.authorize(call("finish_mission"), env.world, env.belief)
    assert decision.allowed is False and decision.code == "unsafe_to_finish"


def test_evacuation_escape_and_wait_veto(memory) -> None:
    scenario = make_scenario(
        width=6,
        height=6,
        sensor_radius=4,
        victims=(victim("V1", 5, 5),),
    )
    env = make_env(scenario, memory)
    env.world.pos = (2, 1)
    env.world.battery = 40
    env.world._add_hazard(
        HazardSpec(
            kind=HazardKind.FIRE,
            x=2,
            y=1,
            radius=1,
            intensity=90,
            decay_per_tick=1,
            growth_period=0,
            max_radius=0,
        ),
        born_tick=0,
        announce=False,
    )
    refresh(env)
    assert env.world.risk_at(env.world.pos) == 90
    assert env.governor.authorize(call("wait"), env.world, env.belief).code == "unsafe_to_wait"
    step = env.governor.authorize(call("move", direction="west"), env.world, env.belief)
    assert step.allowed is True
    assert env.governor.authorize(call("evacuate", max_steps=1), env.world, env.belief).allowed
    result = env.executor.execute(call("evacuate", max_steps=4))
    assert result.ok is True
    assert result.data["safe"] is True
    assert env.belief.risk_at(env.world.pos) < scenario.risk_limit
    assert env.world.hazard_exposures == 0
    assert env.governor.authorize(call("evacuate"), env.world, env.belief).code == "not_in_danger"


def test_control_channel_latches_and_pause_veto(memory) -> None:
    env = make_env(make_scenario(), memory)
    move = call("move", direction="east")
    assert env.control.pause("operator") is True
    assert env.governor.authorize(move, env.world, env.belief).code == "operator_paused"
    assert env.control.resume() is True
    assert env.governor.authorize(move, env.world, env.belief).allowed
    env.control.emergency_stop()
    assert env.control.estop is True
    assert env.control.resume() is False
    assert env.control.pause() is False
    assert env.governor.authorize(move, env.world, env.belief).code == "operator_estop"
    env.control.reset()
    assert env.governor.authorize(move, env.world, env.belief).allowed


def test_executor_defense_in_depth_and_utility_tools(memory) -> None:
    env = make_env(make_scenario(), memory)
    bad = env.executor.execute(ToolCall(call_id="x", name="shell", arguments={"cmd": "whoami"}))
    assert bad.ok is False and bad.code == "unknown_tool"
    bad = env.executor.execute(call("move", direction="up"))
    assert bad.ok is False and bad.code == "invalid_arguments"
    assert env.world.tick == 0

    plan = env.executor.execute(call("update_plan", steps=["Check room A", "Rescue V1"]))
    assert plan.ok is True
    assert env.executor.plan == ["Check room A", "Rescue V1"]
    stored = env.executor.execute(call("remember", note="Corridor east of base is clear."))
    assert stored.ok is True and stored.data["episode_id"] > 0
    recalled = env.executor.execute(call("query_memory", query="corridor base", limit=3))
    assert recalled.ok is True
    assert any("Corridor east" in item["text"] for item in recalled.data["results"])
    assert env.world.tick == 0
