from __future__ import annotations

import math

import pytest
from conftest import event, hazard, make_scenario, victim, wall_line

from rescuemind.errors import ScenarioError
from rescuemind.models import (
    EventSpec,
    HazardKind,
    HazardSpec,
    Scenario,
    VictimSpec,
)
from rescuemind.scenarios import (
    BUILTIN_NAMES,
    generate_scenario,
    list_scenarios,
    load_scenario,
    scenario_summaries,
)


def test_builtin_scenarios_validate_and_roundtrip() -> None:
    scenarios = list_scenarios()
    assert [scenario.name for scenario in scenarios] == list(BUILTIN_NAMES)
    for scenario in scenarios:
        restored = Scenario.from_dict(scenario.to_dict())
        assert restored.to_dict() == scenario.to_dict()
        assert restored.validate() is None
        assert restored.expected_victims >= 3
    summaries = scenario_summaries()
    assert {item["name"] for item in summaries} == set(BUILTIN_NAMES)
    assert all("expected_victims" in item for item in summaries)


@pytest.mark.parametrize("name", BUILTIN_NAMES)
def test_load_builtin_by_name_and_file(name: str, tmp_path) -> None:
    path = tmp_path / f"{name}.json"
    scenario = load_scenario(name)
    import json

    path.write_text(json.dumps(scenario.to_dict()), encoding="utf-8")
    loaded = load_scenario(path)
    assert loaded.to_dict() == scenario.to_dict()


def test_scenario_loader_rejects_unknown_name() -> None:
    with pytest.raises(ScenarioError, match="unknown scenario"):
        load_scenario("does_not_exist")


def test_generated_scenarios_are_deterministic_and_reachable() -> None:
    first = generate_scenario(17, difficulty="standard")
    second = generate_scenario(17, difficulty="standard")
    assert first.to_dict() == second.to_dict()
    different = generate_scenario(18, difficulty="standard")
    assert first.to_dict() != different.to_dict()
    for seed in range(1, 8):
        scenario = generate_scenario(seed, difficulty="standard")
        scenario.validate()
        assert scenario.expected_victims == 4
        assert scenario.base not in scenario.obstacles
        assert len(scenario.events) >= 2
        assert any(
            item["kind"] == "comms_outage" for item in map(EventSpec.to_dict, scenario.events)
        )
    for difficulty, expected in (("training", 2), ("standard", 4), ("hard", 5)):
        assert generate_scenario(3, difficulty=difficulty).expected_victims == expected


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"victims": ()}, "at least one victim"),
        (
            {"victims": (victim("V1", 2, 0), victim("V1", 3, 0))},
            "duplicate victim id",
        ),
        (
            {"victims": (victim("V1", 2, 0), victim("V2", 2, 0))},
            "duplicate victim position",
        ),
        (
            {"victims": (victim("V1", 2, 0),), "obstacles": ((2, 0),)},
            "inside an obstacle",
        ),
        ({"width": 3}, "dimensions"),
        ({"sensor_radius": 1}, "sensor_radius"),
        ({"rescue_kits": 0}, "rescue_kits"),
        ({"battery": 10, "low_battery_threshold": 10}, "low_battery_threshold"),
        ({"risk_limit": 80, "evacuation_risk": 60}, "must not exceed"),
        ({"description": " "}, "description"),
    ],
)
def test_invalid_scenario_fields_raise_scenario_error(overrides, message) -> None:
    scenario = make_scenario(**overrides)
    with pytest.raises(ScenarioError, match=message):
        scenario.validate()


def test_unreachable_victim_rejected() -> None:
    walls = wall_line((1, 0), (1, 7))
    scenario = make_scenario(obstacles=walls, victims=(victim("V1", 4, 4),))
    with pytest.raises(ScenarioError, match="victims unreachable from base"):
        scenario.validate()


def test_hazard_on_base_rejected() -> None:
    scenario = make_scenario(hazards=(hazard(HazardKind.AFTERSHOCK, 0, 0, radius=2, intensity=80),))
    with pytest.raises(ScenarioError, match=r"base is unsafe|hazard cannot start on the base"):
        scenario.validate()


def test_unknown_hazard_event_kind_is_scenario_error() -> None:
    scenario = make_scenario(events=(event(5, "hazard", kind="meteor", center=[2, 2]),))
    with pytest.raises(ScenarioError, match="kind is not a known hazard"):
        scenario.validate()


def test_scheduled_rubble_that_traps_a_victim_is_rejected() -> None:
    walls = wall_line((1, 0), (1, 7), skip={(1, 3)})
    scenario = make_scenario(
        obstacles=walls,
        victims=(victim("V1", 4, 4),),
        events=(event(3, "rubble", cells=[[1, 3]]),),
    )
    with pytest.raises(ScenarioError, match="after scheduled rubble"):
        scenario.validate()


def test_risk_at_matches_world_rounding_and_caps() -> None:
    single = make_scenario(hazards=(hazard(HazardKind.FIRE, 3, 3, radius=2, intensity=75),))
    assert single.risk_at((3, 3)) == 75
    assert math.isclose(single.risk_at((3, 2)), 50, abs_tol=1)
    scenario = make_scenario(
        hazards=(
            hazard(HazardKind.FIRE, 3, 3, radius=2, intensity=75),
            hazard(HazardKind.COLLAPSE, 3, 3, radius=2, intensity=75),
        )
    )
    assert scenario.risk_at((3, 3)) == 100
    assert scenario.risk_at((0, 0)) == 0
    assert isinstance(scenario.risk_at((3, 1)), int)


def test_hazard_spec_and_event_validation() -> None:
    with pytest.raises(ScenarioError, match="safe identifier"):
        VictimSpec(id="bad id", x=2, y=0)
    with pytest.raises(ScenarioError):
        HazardSpec(kind=HazardKind.FIRE, x=0, y=0, radius=0)
    with pytest.raises(ScenarioError):
        EventSpec(at_tick=-1, kind="comms_outage", params={})
    with pytest.raises(ScenarioError):
        EventSpec(at_tick=1, kind="unknown", params={})
