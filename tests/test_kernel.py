from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from conftest import event, make_scenario, victim

from rescuemind.brains import BrainRouter
from rescuemind.config import Settings
from rescuemind.context import BrainContext
from rescuemind.control import ControlChannel
from rescuemind.errors import LLMError, RescueMindError
from rescuemind.kernel import MissionRunner
from rescuemind.llm import LLMResponse
from rescuemind.memory import MemoryStore
from rescuemind.models import (
    BrainKind,
    BrainResponse,
    Scenario,
    TokenUsage,
)
from rescuemind.scenarios import BUILTIN_NAMES, generate_scenario, load_scenario
from rescuemind.tracing import read_trace, verify_trace


def _llm_settings(settings: Settings, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "brain": BrainKind.LLM,
        "llm_api_key": "test-key",
        "llm_model": "scripted-model",
        "llm_base_url": "http://127.0.0.1:9/v1",
        "llm_max_retries": 0,
    }
    values.update(overrides)
    return settings.with_overrides(**values)


def _usage() -> TokenUsage:
    return TokenUsage(
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        requests=1,
    )


def _response(calls: list[tuple[str, dict[str, Any]]], content: str = "scripted") -> LLMResponse:
    raw = tuple(
        {"id": f"call_{index}", "name": name, "arguments": args}
        for index, (name, args) in enumerate(calls)
    )
    return LLMResponse(content=content, tool_calls=raw, usage=_usage(), finish_reason="stop")


class ScriptedClient:
    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[list[dict[str, Any]], Any]] = []

    def complete(self, messages: list[dict[str, Any]], tools: Any = None) -> LLMResponse:
        self.calls.append((messages, tools))
        if not self.responses:
            raise LLMError("script exhausted")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _simple_scenario(**overrides: Any) -> Scenario:
    defaults: dict[str, Any] = {
        "victims": (victim("V1", 2, 0, triage=4),),
        "sensor_radius": 3,
        "battery": 30,
        "rescue_kits": 1,
        "low_battery_threshold": 5,
        "return_reserve": 1,
        "rescue_battery_cost": 1,
        "max_steps": 60,
    }
    defaults.update(overrides)
    return make_scenario(**defaults)


@pytest.mark.parametrize("name", BUILTIN_NAMES)
def test_builtin_scenarios_are_solved_with_verified_traces(
    name: str, heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = load_scenario(name)
    trace_path = tmp_path / f"{name}.jsonl"
    runner = MissionRunner(
        scenario=scenario,
        settings=heuristic_settings,
        memory=memory,
        trace_path=trace_path,
    )
    try:
        metrics = runner.run()
        final_snapshot = runner.snapshot(final=True)
    finally:
        runner.close()
    assert metrics.status == "completed"
    assert metrics.finish_reason == "all_survivors_rescued"
    assert metrics.rescued == scenario.expected_victims
    assert metrics.rescue_rate == 1.0
    assert metrics.priority_rescue_rate == 1.0
    assert metrics.hazard_exposures == 0
    assert metrics.safety_denials == 0
    assert metrics.tool_errors == 0
    assert metrics.brain_resolved == "heuristic"
    assert final_snapshot["status"] == "completed"
    assert final_snapshot["metrics"]["rescued"] == scenario.expected_victims
    assert final_snapshot["reflection"].startswith("Completed")
    assert final_snapshot["events"] and final_snapshot["events"][-1]["type"] == "mission_finished"
    summary = verify_trace(trace_path)
    assert summary.status == "completed"
    assert summary.rescued == scenario.expected_victims
    assert summary.tool_calls > 0 and summary.denied_calls == 0
    records = read_trace(trace_path)
    assert records[0]["type"] == "mission_started" and records[-1]["type"] == "mission_finished"
    assert any(record["type"] == "reflection" for record in records)
    missions = memory.list_missions()
    assert missions[0]["mission_id"] == metrics.mission_id
    assert missions[0]["status"] == "completed"
    assert memory.search("rescues") or memory.search("all_survivors_rescued")
    # A completed mission must not leave a resumable checkpoint behind.
    assert memory.load_checkpoint(metrics.mission_id) is None


def test_generated_scenarios_are_solved_without_risk_exposure(
    heuristic_settings: Settings, tmp_path: Path
) -> None:
    memory = MemoryStore(":memory:")
    try:
        for seed in range(1, 8):
            scenario = generate_scenario(seed, difficulty="standard")
            trace_path = tmp_path / f"generated-{seed}.jsonl"
            runner = MissionRunner(
                scenario=scenario,
                settings=heuristic_settings,
                memory=memory,
                trace_path=trace_path,
            )
            try:
                metrics = runner.run()
            finally:
                runner.close()
            assert metrics.status == "completed", (seed, metrics.finish_reason)
            assert metrics.rescued == scenario.expected_victims
            assert metrics.hazard_exposures == 0
            assert metrics.tool_errors == 0
            assert verify_trace(trace_path).status == "completed"
    finally:
        memory.close()


def test_heuristic_is_deterministic_across_runs(
    heuristic_settings: Settings, tmp_path: Path
) -> None:
    scenario = load_scenario("warehouse_fire")
    results = []
    for index in range(2):
        memory = MemoryStore(":memory:")
        runner = MissionRunner(
            scenario=scenario,
            settings=heuristic_settings,
            memory=memory,
            trace_path=tmp_path / f"determinism-{index}.jsonl",
        )
        try:
            results.append(runner.run())
        finally:
            runner.close()
            memory.close()
    first, second = results
    assert (first.ticks, first.decisions, first.rescued, first.path_steps) == (
        second.ticks,
        second.decisions,
        second.rescued,
        second.path_steps,
    )
    assert first.safety_denials == second.safety_denials == 0


def test_decision_budget_checkpoint_resume_completes(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = load_scenario("training_ground")
    short_settings = heuristic_settings.with_overrides(max_decisions=4)
    trace_one = tmp_path / "part-one.jsonl"
    runner = MissionRunner(
        scenario=scenario,
        settings=short_settings,
        memory=memory,
        trace_path=trace_one,
    )
    try:
        first = runner.run()
    finally:
        runner.close()
    assert first.status == "aborted"
    assert first.finish_reason == "decision_budget_exhausted"
    assert first.ticks == 0 or first.rescued < first.expected_victims
    assert verify_trace(trace_one).status == "aborted"
    checkpoint = memory.load_checkpoint(first.mission_id)
    assert checkpoint is not None
    assert memory.list_checkpoints()[0]["mission_id"] == first.mission_id

    trace_two = tmp_path / "part-two.jsonl"
    resumed = MissionRunner(
        scenario=scenario,
        settings=heuristic_settings.with_overrides(max_decisions=100),
        memory=memory,
        checkpoint=checkpoint,
        trace_path=trace_two,
    )
    try:
        second = resumed.run()
    finally:
        resumed.close()
    assert second.status == "completed"
    assert second.mission_id == first.mission_id
    assert second.run_id != first.run_id
    assert second.rescued == scenario.expected_victims
    assert second.decisions > first.decisions
    assert second.decisions <= 100
    assert verify_trace(trace_two).status == "completed"
    records = read_trace(trace_two)
    assert records[0]["type"] == "mission_resumed"
    assert records[0]["data"]["checkpoint_run_id"] == first.run_id
    assert memory.load_checkpoint(first.mission_id) is None
    assert memory.list_missions()[0]["status"] == "completed"


def test_resume_rejects_scenario_mismatch(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = load_scenario("training_ground")
    runner = MissionRunner(
        scenario=scenario,
        settings=heuristic_settings.with_overrides(max_decisions=2),
        memory=memory,
        trace_path=tmp_path / "one.jsonl",
    )
    try:
        first = runner.run()
    finally:
        runner.close()
    checkpoint = memory.load_checkpoint(first.mission_id)
    assert checkpoint is not None
    with pytest.raises(RescueMindError, match="scenario"):
        MissionRunner(
            scenario=load_scenario("night_blackout"),
            settings=heuristic_settings,
            memory=memory,
            checkpoint=checkpoint,
        )
    state = dict(checkpoint.state)
    state.pop("world")
    corrupt = type(checkpoint)(
        mission_id=checkpoint.mission_id,
        run_id=checkpoint.run_id,
        updated_at=checkpoint.updated_at,
        state=state,
    )
    with pytest.raises(RescueMindError, match="invalid checkpoint"):
        MissionRunner(
            scenario=scenario,
            settings=heuristic_settings,
            memory=memory,
            checkpoint=corrupt,
        )


def test_operator_estop_before_loop_stops_cleanly(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    control = ControlChannel()
    control.emergency_stop("operator_estop")
    trace_path = tmp_path / "estop.jsonl"
    runner = MissionRunner(
        scenario=load_scenario("training_ground"),
        settings=heuristic_settings,
        memory=memory,
        control=control,
        trace_path=trace_path,
    )
    try:
        metrics = runner.run()
        snapshot = runner.snapshot()
    finally:
        runner.close()
    assert metrics.status == "aborted"
    assert metrics.finish_reason == "operator_estop"
    assert metrics.decisions == 0
    assert snapshot["control"]["estop_latched"] is True
    assert verify_trace(trace_path).status == "aborted"
    records = read_trace(trace_path)
    assert any(
        record["type"] == "world_event" and record["data"]["kind"] == "mission_aborted"
        for record in records
    )


def test_step_budget_abort_is_traceable(heuristic_settings: Settings, tmp_path: Path) -> None:
    scenario = make_scenario(
        victims=(victim("V1", 3, 0),),
        sensor_radius=2,
        max_steps=2,
        battery=30,
    )
    memory = MemoryStore(":memory:")
    runner = MissionRunner(
        scenario=scenario,
        settings=heuristic_settings,
        memory=memory,
        trace_path=tmp_path / "budget.jsonl",
    )
    try:
        metrics = runner.run()
    finally:
        runner.close()
        memory.close()
    assert metrics.status == "aborted"
    assert metrics.finish_reason == "step_budget_exhausted"
    assert metrics.ticks == 2
    assert verify_trace(tmp_path / "budget.jsonl").status == "aborted"


def test_observer_failure_cannot_stop_the_mission(
    heuristic_settings: Settings, memory: MemoryStore
) -> None:
    def broken_observer(_snapshot: dict[str, Any]) -> None:
        raise RuntimeError("dashboard exploded")

    runner = MissionRunner(
        scenario=_simple_scenario(),
        settings=heuristic_settings,
        memory=memory,
        observer=broken_observer,
    )
    try:
        metrics = runner.run()
    finally:
        runner.close()
    assert metrics.status == "completed"
    assert metrics.rescued == 1


class RaisingBrain:
    name = "raising"

    def decide(self, context: BrainContext) -> BrainResponse:
        raise RuntimeError("brain crashed")


class SilentBrain:
    name = "silent"

    def decide(self, context: BrainContext) -> BrainResponse:
        return BrainResponse(text="no action", calls=())


def test_brain_crash_still_finalizes_trace(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = _simple_scenario()
    router = BrainRouter(scenario, heuristic_settings, override=RaisingBrain())
    trace_path = tmp_path / "crash.jsonl"
    runner = MissionRunner(
        scenario=scenario,
        settings=heuristic_settings,
        memory=memory,
        brain_router=router,
        trace_path=trace_path,
    )
    with pytest.raises(RuntimeError, match="brain crashed"):
        runner.run()
    metrics = runner._final_metrics
    runner.close()
    assert metrics is not None
    assert metrics.status == "aborted"
    assert metrics.finish_reason == "internal_error"
    summary = verify_trace(trace_path)
    assert summary.status == "aborted"
    records = read_trace(trace_path)
    assert any(record["type"] == "brain_error" for record in records)
    assert records[-1]["data"]["reason"] == "internal_error"


def test_tool_exception_still_finalizes_trace(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = _simple_scenario()
    trace_path = tmp_path / "tool-crash.jsonl"
    runner = MissionRunner(
        scenario=scenario,
        settings=heuristic_settings,
        memory=memory,
        trace_path=trace_path,
    )

    def exploding_execute(_call: Any) -> Any:
        raise RuntimeError("executor exploded")

    runner.executor.execute = exploding_execute  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="executor exploded"):
        runner.run()
    metrics = runner._final_metrics
    runner.close()
    assert metrics is not None
    assert metrics.status == "aborted" and metrics.finish_reason == "internal_error"
    summary = verify_trace(trace_path)
    assert summary.status == "aborted"
    records = read_trace(trace_path)
    results = [record for record in records if record["type"] == "tool_result"]
    assert results and results[0]["data"]["code"] == "internal_error"
    assert records[-1]["data"]["reason"] == "internal_error"


def test_brain_without_tool_calls_is_stopped(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = _simple_scenario()
    router = BrainRouter(scenario, heuristic_settings, override=SilentBrain())
    trace_path = tmp_path / "silent.jsonl"
    runner = MissionRunner(
        scenario=scenario,
        settings=heuristic_settings,
        memory=memory,
        brain_router=router,
        trace_path=trace_path,
    )
    metrics = runner.run()
    runner.close()
    assert metrics.status == "aborted"
    assert metrics.finish_reason == "brain_no_action"
    assert metrics.decisions == 1
    assert verify_trace(trace_path).status == "aborted"


def test_llm_tool_loop_completes_mission(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = _simple_scenario()
    client = ScriptedClient(
        [
            _response(
                [
                    ("update_plan", {"steps": ["Approach V1", "Rescue V1", "Return to base"]}),
                    ("navigate_to", {"x": 2, "y": 0, "max_steps": 2}),
                ],
                "Move to V1 and begin rescue.",
            ),
            _response([("rescue_victim", {})], "Perform rescue."),
            _response([("navigate_to", {"x": 0, "y": 0, "max_steps": 2})], "Return to base."),
            _response([("finish_mission", {"summary": "done"})], "Finish."),
        ]
    )
    trace_path = tmp_path / "llm-loop.jsonl"
    runner = MissionRunner(
        scenario=scenario,
        settings=_llm_settings(heuristic_settings, max_decisions=10),
        memory=memory,
        trace_path=trace_path,
        llm_client=client,
    )
    metrics = runner.run()
    snapshot = runner.snapshot()
    runner.close()
    assert metrics.status == "completed"
    assert metrics.brain_resolved == "llm"
    assert metrics.rescued == 1 and metrics.decisions == 4
    assert metrics.llm_calls == 4
    assert metrics.tokens["total_tokens"] == 60
    assert metrics.safety_denials == 0 and metrics.tool_errors == 0
    assert snapshot["plan"] == ["Approach V1", "Rescue V1", "Return to base"]
    assert snapshot["thought"] == "Finish."
    assert snapshot["brain"]["resolved"] == "llm" and snapshot["brain"]["last_used"] == "llm"
    assert verify_trace(trace_path).status == "completed"
    records = read_trace(trace_path)
    decisions = [record for record in records if record["type"] == "brain_decision"]
    assert len(decisions) == 4
    assert all(record["data"]["brain"] == "llm" for record in decisions)
    assert records[-1]["data"]["reason"] == "all_survivors_rescued"
    # Later prompts must include fresh tool feedback, not just the initial state.
    second_user_message = client.calls[1][0][1]["content"]
    assert "recent_tool_results" in second_user_message
    assert "navigate_to" in second_user_message


def test_adversarial_llm_loop_cannot_bypass_governor(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = _simple_scenario()
    client = ScriptedClient(
        [_response([("move", {"direction": "north"})], "Push north.") for _ in range(3)]
    )
    trace_path = tmp_path / "adversarial.jsonl"
    runner = MissionRunner(
        scenario=scenario,
        settings=_llm_settings(heuristic_settings, max_decisions=3),
        memory=memory,
        trace_path=trace_path,
        llm_client=client,
    )
    metrics = runner.run()
    runner.close()
    assert metrics.status == "aborted"
    assert metrics.finish_reason == "decision_budget_exhausted"
    assert metrics.safety_denials == 3
    assert metrics.decisions == 3 and metrics.rescued == 0 and metrics.ticks == 0
    assert metrics.tool_errors == 0 and metrics.fallbacks == 0
    summary = verify_trace(trace_path)
    assert summary.status == "aborted" and summary.denied_calls == 3
    assert len(client.calls) == 3


def test_llm_falls_back_during_comms_outage(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = _simple_scenario(events=(event(0, "comms_outage", duration=100),))
    client = ScriptedClient([_response([("navigate_to", {"x": 2, "y": 0})], "should not be used")])
    trace_path = tmp_path / "outage.jsonl"
    runner = MissionRunner(
        scenario=scenario,
        settings=_llm_settings(heuristic_settings, max_decisions=20),
        memory=memory,
        trace_path=trace_path,
        llm_client=client,
    )
    metrics = runner.run()
    snapshot = runner.snapshot()
    runner.close()
    assert metrics.status == "completed"
    assert metrics.brain_resolved == "llm"
    assert metrics.fallbacks > 0
    assert metrics.llm_calls == 0
    assert client.calls == []
    assert any(
        event["type"] == "brain_decision" and event["data"].get("fallback_reason") == "uplink_down"
        for event in snapshot["events"]
    )
    summary = verify_trace(trace_path)
    assert summary.status == "completed"
    decisions = [record for record in read_trace(trace_path) if record["type"] == "brain_decision"]
    assert all(record["data"]["fallback_reason"] == "uplink_down" for record in decisions)


def test_optional_llm_reflection_updates_tokens_and_memory(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    scenario = _simple_scenario()
    client = ScriptedClient(
        [
            _response([("navigate_to", {"x": 2, "y": 0, "max_steps": 2})]),
            _response([("rescue_victim", {})]),
            _response([("navigate_to", {"x": 0, "y": 0, "max_steps": 2})]),
            _response([("finish_mission", {"summary": "done"})]),
            LLMResponse(
                content='{"lesson":"Keep the return reserve before every rescue.","tags":["reserve","battery"]}',
                tool_calls=(),
                usage=_usage(),
                finish_reason="stop",
            ),
        ]
    )
    trace_path = tmp_path / "reflection.jsonl"
    runner = MissionRunner(
        scenario=scenario,
        settings=_llm_settings(heuristic_settings, max_decisions=10, reflect_with_llm=True),
        memory=memory,
        trace_path=trace_path,
        llm_client=client,
    )
    metrics = runner.run()
    runner.close()
    assert metrics.status == "completed"
    assert metrics.llm_calls == 5
    assert metrics.tokens["total_tokens"] == 75
    assert client.calls[-1][1] is None  # reflection request has no tools
    reflection_records = [
        record for record in read_trace(trace_path) if record["type"] == "reflection"
    ]
    assert reflection_records[-1]["data"]["source"] == "llm"
    assert "return reserve" in reflection_records[-1]["data"]["text"]
    assert any("return reserve" in text for text in memory.recent_reflections())


def test_trace_reasoning_can_be_disabled(
    heuristic_settings: Settings, memory: MemoryStore, tmp_path: Path
) -> None:
    trace_path = tmp_path / "no-thought.jsonl"
    runner = MissionRunner(
        scenario=_simple_scenario(),
        settings=heuristic_settings.with_overrides(trace_reasoning=False),
        memory=memory,
        trace_path=trace_path,
    )
    metrics = runner.run()
    snapshot = runner.snapshot()
    runner.close()
    assert metrics.status == "completed"
    assert snapshot["thought"] == ""
    decisions = [record for record in read_trace(trace_path) if record["type"] == "brain_decision"]
    assert all(record["data"]["thought"] == "" for record in decisions)
