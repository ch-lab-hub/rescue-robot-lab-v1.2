from __future__ import annotations

from dataclasses import replace

from conftest import hazard, make_scenario, victim

from rescuemind.belief import BeliefMap, CellMemory, KnownVictim
from rescuemind.brains import BrainContext, HeuristicBrain
from rescuemind.errors import LLMError
from rescuemind.llm import LLMResponse
from rescuemind.models import (
    HazardKind,
    RunMetrics,
    Terrain,
    TokenUsage,
)
from rescuemind.reflection import generate_reflection, heuristic_reflection
from rescuemind.sim.world import GridWorld


def context_for_scenario(scenario) -> BrainContext:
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
    return BrainContext(
        scenario=scenario,
        belief=belief,
        tick=world.tick,
        steps_left=world.steps_left,
        battery=world.battery,
        kits=world.kits,
        position=world.pos,
        current_risk=world.risk_at(world.pos),
        command_complete=False,
        comms_up=True,
    )


def fully_known_context(scenario) -> BrainContext:
    world = GridWorld(scenario)
    belief = BeliefMap(
        width=scenario.width,
        height=scenario.height,
        base=scenario.base,
        expected_victims=scenario.expected_victims,
        sensor_radius=scenario.sensor_radius,
        risk_limit=scenario.risk_limit,
    )
    for y in range(scenario.height):
        for x in range(scenario.width):
            terrain = Terrain.WALL if (x, y) in scenario.obstacles else Terrain.FLOOR
            belief.cells[(x, y)] = CellMemory(
                x=x, y=y, terrain=terrain, risk=world.risk_at((x, y)), last_seen_tick=0
            )
    for spec in scenario.victims:
        belief.victims[spec.id] = KnownVictim(
            id=spec.id,
            x=spec.x,
            y=spec.y,
            triage=spec.triage,
            status="detected",
            first_seen_tick=0,
            last_seen_tick=0,
        )
    return BrainContext(
        scenario=scenario,
        belief=belief,
        tick=0,
        steps_left=scenario.max_steps,
        battery=scenario.battery,
        kits=scenario.rescue_kits,
        position=scenario.agent_start,
        current_risk=world.risk_at(scenario.agent_start),
        command_complete=False,
        comms_up=True,
    )


def metrics(**overrides) -> RunMetrics:
    base = RunMetrics(
        mission_id="msn_1",
        run_id="run_1",
        scenario="warehouse_fire",
        brain_requested="heuristic",
        brain_resolved="heuristic",
        status="completed",
        finish_reason="all_survivors_rescued",
        ticks=120,
        decisions=30,
        expected_victims=5,
        rescued=5,
        rescue_rate=1.0,
        priority_score=15,
        priority_rescue_rate=1.0,
        path_steps=90,
        battery_used=100,
        recharges=2,
        hazard_exposures=0,
        safety_denials=0,
        tool_errors=0,
        fallbacks=0,
        llm_calls=0,
        elapsed_ms=1234,
    )
    return replace(base, **overrides)


def test_heuristic_navigates_to_feasible_victim() -> None:
    scenario = make_scenario(victims=(victim("V1", 2, 0),), sensor_radius=3)
    response = HeuristicBrain().decide(context_for_scenario(scenario))
    assert response.calls[0].name == "navigate_to"
    assert response.calls[0].arguments["x"] == 2
    assert response.calls[0].arguments["y"] == 0
    assert response.plan and "V1" in response.plan[0]
    assert response.text


def test_heuristic_evacuates_immediately_in_danger() -> None:
    scenario = make_scenario(victims=(victim("V1", 2, 0),), sensor_radius=3)
    dangerous = replace(context_for_scenario(scenario), current_risk=75)
    response = HeuristicBrain().decide(dangerous)
    assert response.calls[0].name == "evacuate"
    assert response.calls[0].arguments == {"max_steps": 6}
    assert "Evacuate" in response.plan[0]


def test_heuristic_finishes_or_returns_after_all_rescued() -> None:
    scenario = make_scenario(victims=(victim("V1", 2, 0),), sensor_radius=3)
    context = replace(context_for_scenario(scenario), command_complete=True)
    at_base = HeuristicBrain().decide(context)
    assert at_base.calls[0].name == "finish_mission"
    away = replace(context, position=(2, 0))
    returning = HeuristicBrain().decide(away)
    assert returning.calls[0].name == "navigate_to"
    assert returning.calls[0].arguments["x"] == 0 and returning.calls[0].arguments["y"] == 0


def test_heuristic_rescues_victim_at_current_cell() -> None:
    scenario = make_scenario(victims=(victim("V1", 2, 0),), sensor_radius=3)
    context = replace(context_for_scenario(scenario), position=(2, 0))
    response = HeuristicBrain().decide(context)
    assert response.calls[0].name == "rescue_victim"


def test_heuristic_recharges_at_base_when_low_or_out_of_kits() -> None:
    scenario = make_scenario(victims=(victim("V1", 2, 0),), sensor_radius=3)
    context = context_for_scenario(scenario)
    low = HeuristicBrain().decide(replace(context, battery=10))
    assert low.calls[0].name == "charge"
    no_kits = HeuristicBrain().decide(replace(context, kits=0))
    assert no_kits.calls[0].name == "charge"
    away_low = HeuristicBrain().decide(replace(context, position=(1, 0), battery=10, kits=1))
    assert away_low.calls[0].name == "navigate_to"
    assert away_low.calls[0].arguments["x"] == 0


def test_heuristic_explores_best_frontier_when_no_victim_known() -> None:
    scenario = make_scenario(victims=(victim("V1", 6, 6),), sensor_radius=2)
    context = context_for_scenario(scenario)
    assert not context.belief.active_victims()
    response = HeuristicBrain().decide(context)
    assert response.calls[0].name == "navigate_to"
    target = (response.calls[0].arguments["x"], response.calls[0].arguments["y"])
    assert target in context.belief.frontiers()
    assert "frontier" in response.text.lower()


def test_heuristic_waits_when_known_victim_is_hazard_blocked() -> None:
    scenario = make_scenario(
        width=5,
        height=5,
        victims=(victim("V1", 4, 0),),
        hazards=(
            hazard(
                HazardKind.FIRE,
                x=4,
                y=0,
                radius=2,
                intensity=80,
                decay=1,
                growth=0,
            ),
        ),
        battery=60,
        rescue_kits=2,
    )
    context = fully_known_context(scenario)
    assert context.belief.frontiers() == []
    response = HeuristicBrain().decide(context)
    assert response.calls[0].name == "wait"
    assert "blocked" in response.text
    waited = ({"name": "wait", "ok": True, "code": "ok", "message": "", "data": {}},) * 35
    response = HeuristicBrain().decide(replace(context, recent_results=waited))
    assert response.calls[0].name == "finish_mission"

    away = replace(context, position=(1, 0), battery=40)
    returning = HeuristicBrain().decide(away)
    assert returning.calls[0].name == "navigate_to"
    assert returning.calls[0].arguments["x"] == 0


def test_heuristic_keeps_exploring_when_known_victim_is_structurally_blocked() -> None:
    belief = BeliefMap(
        width=6,
        height=5,
        base=(0, 0),
        expected_victims=1,
        sensor_radius=2,
        risk_limit=40,
    )
    for y in range(5):
        for x in range(3):
            belief.cells[(x, y)] = CellMemory(
                x=x,
                y=y,
                terrain=Terrain.FLOOR,
                risk=80 if (x, y) == (2, 0) else 0,
                last_seen_tick=0,
            )
    belief.victims["V1"] = KnownVictim(
        id="V1", x=2, y=0, triage=5, first_seen_tick=0, last_seen_tick=0
    )
    scenario = make_scenario(
        width=6,
        height=5,
        victims=(victim("V1", 2, 0, triage=5),),
        sensor_radius=2,
    )
    context = BrainContext(
        scenario=scenario,
        belief=belief,
        tick=0,
        steps_left=100,
        battery=80,
        kits=1,
        position=(1, 0),
        current_risk=0,
        command_complete=False,
        comms_up=True,
    )
    response = HeuristicBrain().decide(context)
    assert response.calls[0].name == "navigate_to"
    target = (response.calls[0].arguments["x"], response.calls[0].arguments["y"])
    assert target != scenario.base
    assert target in belief.frontiers()
    assert "frontier" in response.text.lower()


def test_heuristic_reflection_completed_and_blocked() -> None:
    completed = heuristic_reflection("warehouse_fire", metrics())
    assert completed.source == "heuristic"
    assert "Completed 5/5 rescues" in completed.text
    assert "clean_safety" in completed.tags
    assert "all_rescued" in completed.tags
    assert "recharge_required" in completed.tags
    aborted = heuristic_reflection(
        "subway_aftershock",
        metrics(
            status="aborted",
            finish_reason="decision_budget_exhausted",
            rescued=2,
            priority_rescue_rate=0.4,
            safety_denials=3,
            hazard_exposures=1,
            tool_errors=2,
        ),
    )
    assert "decision_budget_exhausted" in aborted.text
    assert "use fewer" in aborted.text
    assert "safety_learning" in aborted.tags
    assert "tool error" in aborted.text


class ReflectionClient:
    def __init__(self, content: str = "", error: Exception | None = None) -> None:
        self.content = content
        self.error = error
        self.calls = 0
        self.tools_seen = []

    def complete(self, messages, tools=None):  # type: ignore[no-untyped-def]
        self.calls += 1
        self.tools_seen.append(tools)
        if self.error is not None:
            raise self.error
        return LLMResponse(
            content=self.content,
            tool_calls=(),
            usage=TokenUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, requests=1),
            finish_reason="stop",
        )


def test_generate_reflection_with_llm_and_fallback() -> None:
    client = ReflectionClient(
        '{"lesson":"Rescue the highest-triage reachable survivor first.","tags":["triage","battery"]}'
    )
    result = generate_reflection(
        "warehouse_fire",
        metrics(),
        client=client,
        use_llm=True,  # type: ignore[arg-type]
    )
    assert result.source == "llm"
    assert result.text == "Rescue the highest-triage reachable survivor first."
    assert "triage" in result.tags and "warehouse_fire" in result.tags
    assert result.usage is not None and result.usage.total_tokens == 30
    assert client.calls == 1 and client.tools_seen == [None]

    unused = ReflectionClient("should not be called")
    result = generate_reflection(
        "warehouse_fire",
        metrics(),
        client=unused,
        use_llm=False,  # type: ignore[arg-type]
    )
    assert result.source == "heuristic" and unused.calls == 0

    failing = ReflectionClient(error=LLMError("provider down"))
    result = generate_reflection(
        "warehouse_fire",
        metrics(),
        client=failing,
        use_llm=True,  # type: ignore[arg-type]
    )
    assert result.source == "heuristic" and failing.calls == 1

    plain = ReflectionClient("  Plain text lesson without JSON.  ")
    result = generate_reflection(
        "warehouse_fire",
        metrics(),
        client=plain,
        use_llm=True,  # type: ignore[arg-type]
    )
    assert result.source == "llm"
    assert result.text == "Plain text lesson without JSON."
    assert "llm_reflection" in result.tags
