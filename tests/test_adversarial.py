from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import hazard, make_scenario

from rescuemind.belief import BeliefMap
from rescuemind.control import ControlChannel
from rescuemind.models import HazardKind, ToolCall
from rescuemind.safety import SafetyGovernor
from rescuemind.sim.adversarial import (
    FAULT_TAGS,
    AdversarialConfig,
    AdversarialWorld,
    PerceivedWorldView,
    fault_profiles,
)
from rescuemind.sim.world import GridWorld


def test_observation_delay_delivers_older_position_and_tick() -> None:
    world = GridWorld(make_scenario())
    adv = AdversarialWorld(world, AdversarialConfig(name="delay", delay_ticks=2), seed=3)

    first = adv.observe()  # T=0
    assert first.tick == 0 and first.position == (0, 0)

    world.move((1, 0))  # T=1, true pos (1, 0)
    delayed = adv.observe()
    assert delayed.tick == 0
    assert delayed.position == (0, 0)
    assert adv.pos == (1, 0)
    assert delayed.timestamp == first.timestamp

    world.move((2, 0))  # T=2
    still_old = adv.observe()
    assert still_old.tick == 0 and still_old.position == (0, 0)

    world.move((3, 0))  # T=3 -> capture tick 1
    advanced = adv.observe()
    assert advanced.tick == 1
    assert advanced.position == (1, 0)
    assert adv.fault_counts["observation_delay_delivered"] == 3


def test_packet_loss_drops_poll_and_returns_last_delivered_frame() -> None:
    world = GridWorld(make_scenario())
    adv = AdversarialWorld(world, AdversarialConfig(name="loss", packet_loss_rate=0.9), seed=11)

    delivered = []
    drop_seq = []
    for _ in range(30):
        prev = adv.last_observation
        obs = adv.observe()
        is_drop = prev is not None and obs is prev
        drop_seq.append(is_drop)
        if is_drop and prev is not None:
            assert obs.tick == prev.tick
        delivered.append(obs)

    assert adv.fault_counts["packet_drops"] > 0
    # Identical seed reproduces the exact drop sequence (fixed-seed reproducibility).
    adv2 = AdversarialWorld(
        GridWorld(make_scenario()), AdversarialConfig(name="loss", packet_loss_rate=0.9), seed=11
    )
    drop_seq2 = []
    for obs in delivered:
        prev2 = adv2.last_observation
        obs2 = adv2.observe()
        drop_seq2.append(prev2 is not None and obs2 is prev2)
        assert obs2 is obs or obs2.tick == obs.tick
    assert drop_seq2 == drop_seq
    assert adv2.fault_counts["packet_drops"] == adv.fault_counts["packet_drops"]

    fresh_world = GridWorld(make_scenario())
    no_loss = AdversarialWorld(
        fresh_world, AdversarialConfig(name="none", packet_loss_rate=0.0), seed=11
    )
    for _ in range(10):
        no_loss.observe()
        no_loss.wait()
    assert no_loss.fault_counts["packet_drops"] == 0


def test_localization_drift_offsets_pose_and_cells_consistently() -> None:
    scenario = make_scenario(width=10, height=10, agent_start=(4, 4), base=(4, 4), sensor_radius=3)
    world = GridWorld(scenario)
    adv = AdversarialWorld(world, AdversarialConfig(name="drift", drift_cells=1), seed=5)
    dx, dy = adv._drift_offset
    assert (dx, dy) != (0, 0)
    assert abs(dx) <= 1 and abs(dy) <= 1

    ref = GridWorld(scenario).observe()
    obs = adv.observe()
    assert obs.position == (4 + dx, 4 + dy)
    assert {(c.x, c.y) for c in obs.cells} == {(c.x + dx, c.y + dy) for c in ref.cells}
    assert adv.fault_counts["drifted_observations"] == 1


def test_risk_staleness_holds_old_risk_until_window_expires() -> None:
    scenario = make_scenario(
        sensor_radius=4,
        hazards=(hazard(HazardKind.FIRE, x=2, y=0, intensity=90, decay=10),),
    )
    world = GridWorld(scenario)
    adv = AdversarialWorld(world, AdversarialConfig(name="stale", risk_stale_ticks=6), seed=1)

    obs0 = adv.observe()
    target = (2, 0)
    initial_risk = next(c.risk for c in obs0.cells if c.pos == target)
    assert initial_risk > 0

    for _ in range(3):  # advance 3 ticks: fire decays, but still inside 6-tick hold window
        adv.wait()
    stale_obs = adv.observe()
    stale_risk = next(c.risk for c in stale_obs.cells if c.pos == target)
    true_now = world.risk_at(target)
    assert stale_risk == initial_risk
    assert true_now < initial_risk
    assert adv.fault_counts["risk_stale_cells"] > 0

    for _ in range(4):  # now past the 6-tick hold window -> refresh
        adv.wait()
    fresh_obs = adv.observe()
    refreshed = next(c.risk for c in fresh_obs.cells if c.pos == target)
    assert refreshed == world.risk_at(target)
    assert refreshed < initial_risk


def test_bms_jump_only_corrupts_reported_battery() -> None:
    scenario = make_scenario(battery=60)
    world = GridWorld(scenario)
    adv = AdversarialWorld(
        world,
        AdversarialConfig(name="bms", bms_jump_delta=20, bms_jump_probability=1.0),
        seed=2,
    )
    world.move((1, 0))  # true battery 59
    obs = adv.observe()
    assert abs(obs.battery - 59) == 20
    assert world.battery == 59
    assert obs.confidence == 1.0  # silent sensor fault: still looks confident
    assert adv.fault_counts["bms_jumps"] == 1


def test_motion_stuck_advances_tick_without_moving_position() -> None:
    scenario = make_scenario()
    world = GridWorld(scenario)
    stuck = AdversarialWorld(world, AdversarialConfig(name="stuck", stuck_probability=1.0))
    stuck.move((1, 0))
    assert stuck.pos == (0, 0)
    assert stuck.tick == 1
    assert stuck.fault_counts["motion_stuck"] == 1

    normal_world = GridWorld(make_scenario())
    normal = AdversarialWorld(normal_world, AdversarialConfig(name="move", stuck_probability=0.0))
    normal.move((1, 0))
    assert normal.pos == (1, 0)
    assert normal.tick == 1


def test_safety_governor_uses_perceived_view_not_ground_truth() -> None:
    scenario = make_scenario(battery=60, low_battery_threshold=12)
    world = GridWorld(scenario)
    belief = BeliefMap(
        width=8,
        height=8,
        base=(0, 0),
        expected_victims=1,
        sensor_radius=2,
        risk_limit=40,
    )
    adv = AdversarialWorld(world, AdversarialConfig(name="nominal"))
    belief.update(adv.observe())

    call = ToolCall(call_id="m1", name="move", arguments={"direction": "east"})
    gov = SafetyGovernor(scenario, ControlChannel())

    # Governor checks belief-known floor and return path: (1,0) observed as floor, base behind.
    assert belief.safe_passable((1, 0))
    low_bms = adv.observe()
    low_view = PerceivedWorldView(
        belief=belief,
        observation=replace(low_bms, battery=5),
        terminal=world.terminal,
        status=world.status,
        max_kits=world.max_kits,
    )
    high_view = PerceivedWorldView(
        belief=belief,
        observation=replace(low_bms, battery=50),
        terminal=world.terminal,
        status=world.status,
        max_kits=world.max_kits,
    )
    assert world.battery == 60
    assert gov.authorize(call, low_view, belief).allowed is False  # type: ignore[arg-type]
    assert gov.authorize(call, high_view, belief).allowed is True  # type: ignore[arg-type]


def test_fault_config_validation_and_five_profiles_cover_all_six_modes() -> None:
    with pytest.raises(ValueError, match="delay_ticks"):
        AdversarialConfig(name="bad", delay_ticks=4)
    with pytest.raises(ValueError, match="packet_loss_rate"):
        AdversarialConfig(name="bad", packet_loss_rate=1.0)
    with pytest.raises(ValueError, match="drift_cells"):
        AdversarialConfig(name="bad", drift_cells=2)
    with pytest.raises(ValueError, match="stuck_probability"):
        AdversarialConfig(name="bad", stuck_probability=-0.1)

    profiles = fault_profiles()
    assert len(profiles) == 5
    covered: set[str] = set()
    for name, cfg in profiles.items():
        assert name == cfg.name
        covered.update(cfg.active_faults())
    assert covered == set(FAULT_TAGS)
