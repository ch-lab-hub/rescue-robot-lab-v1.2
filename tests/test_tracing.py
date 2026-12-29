from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import make_scenario, victim

from rescuemind.config import Settings
from rescuemind.errors import TraceError
from rescuemind.kernel import MissionRunner
from rescuemind.memory import MemoryStore
from rescuemind.tracing import (
    TraceRecorder,
    json_safe,
    read_trace,
    verify_trace,
)


def _scenario():
    return make_scenario(
        victims=(victim("V1", 2, 0),),
        sensor_radius=3,
        battery=30,
        rescue_kits=1,
        low_battery_threshold=5,
        return_reserve=1,
        rescue_battery_cost=1,
        max_steps=60,
    )


@pytest.fixture
def valid_trace(tmp_path: Path, heuristic_settings: Settings, memory: MemoryStore) -> Path:
    trace_path = tmp_path / "valid.jsonl"
    runner = MissionRunner(
        scenario=_scenario(),
        settings=heuristic_settings,
        memory=memory,
        trace_path=trace_path,
    )
    runner.run()
    runner.close()
    return trace_path


def _write(path: Path, records: list[dict[str, Any]], *, renumber: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for index, record in enumerate(records, start=1):
            if renumber:
                record["seq"] = index
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _rewrite_and_expect(
    tmp_path: Path,
    records: list[dict[str, Any]],
    mutate: Callable[[list[dict[str, Any]]], None],
    expected: str,
    *,
    renumber: bool = True,
) -> None:
    changed = copy.deepcopy(records)
    mutate(changed)
    path = tmp_path / "tampered.jsonl"
    _write(path, changed, renumber=renumber)
    with pytest.raises(TraceError, match=expected):
        verify_trace(path)


def _first_index(
    records: list[dict[str, Any]],
    event_type: str,
    predicate: Callable[[dict[str, Any]], bool] | None = None,
) -> int:
    for index, record in enumerate(records):
        if record["type"] == event_type and (predicate is None or predicate(record)):
            return index
    raise AssertionError(f"event not found: {event_type}")


def test_valid_trace_verifies_with_summary(valid_trace: Path) -> None:
    records = read_trace(valid_trace)
    summary = verify_trace(valid_trace)
    assert summary.events == len(records)
    assert summary.status == "completed"
    assert summary.rescued == 1 and summary.expected == 1
    assert summary.tool_calls > 0 and summary.denied_calls == 0
    assert [record["seq"] for record in records] == list(range(1, len(records) + 1))
    assert records[0]["type"] == "mission_started"
    assert records[-1]["type"] == "mission_finished"
    assert summary.to_dict()["valid"] is True
    assert {record["mission_id"] for record in records} == {summary.mission_id}


def test_read_trace_rejects_missing_empty_and_invalid_json(tmp_path: Path) -> None:
    with pytest.raises(TraceError, match="not found"):
        read_trace(tmp_path / "missing.jsonl")
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(TraceError, match="empty"):
        verify_trace(empty)
    blank = tmp_path / "blank.jsonl"
    blank.write_text('{"seq":1}\n\n', encoding="utf-8")
    with pytest.raises(TraceError, match="empty line"):
        read_trace(blank)
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(TraceError, match="invalid JSON"):
        read_trace(bad)
    array = tmp_path / "array.jsonl"
    array.write_text("[]\n", encoding="utf-8")
    with pytest.raises(TraceError, match="must be an object"):
        read_trace(array)


def test_trace_structure_tampering_is_detected(valid_trace: Path, tmp_path: Path) -> None:
    records = read_trace(valid_trace)

    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows[2].update({"seq": 999}),
        "seq must be contiguous",
        renumber=False,
    )
    _rewrite_and_expect(
        tmp_path, records, lambda rows: rows[0].update({"schema": 2}), "unsupported schema"
    )
    _rewrite_and_expect(
        tmp_path, records, lambda rows: rows[0].update({"type": "mystery"}), "unknown event type"
    )
    _rewrite_and_expect(tmp_path, records, lambda rows: rows[0].pop("data"), "missing field")
    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows[2].update({"t_ms": rows[1]["t_ms"] - 1}),
        "t_ms must be nondecreasing",
    )
    _rewrite_and_expect(
        tmp_path, records, lambda rows: rows[2].update({"tick": -1}), "tick must be nondecreasing"
    )
    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows[1].update({"mission_id": "other"}),
        "mission_id/run_id changed",
    )
    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows[0].update({"run_id": "other"}),
        "mission_id/run_id changed",
    )
    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows.insert(1, copy.deepcopy(rows[0])),
        "duplicate mission start",
    )
    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows.append(copy.deepcopy(rows[-1])),
        "event after mission_finished",
    )
    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows.pop(),
        "end with mission_finished",
    )
    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows[0].update({"type": "reflection"}),
        "first event must be mission_started",
    )
    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows[0]["data"].update({"brain": ""}),
        "brain must be a string",
    )
    _rewrite_and_expect(
        tmp_path,
        records,
        lambda rows: rows[-1]["data"].pop("metrics"),
        "metrics must be an object",
    )


def test_trace_semantic_tampering_is_detected(valid_trace: Path, tmp_path: Path) -> None:
    records = read_trace(valid_trace)
    request_index = _first_index(records, "tool_request")
    safety_index = request_index + 1
    assert records[safety_index]["type"] == "safety_decision"
    result_index = safety_index + 1
    assert records[result_index]["type"] == "tool_result"

    def swap_request_and_safety(rows: list[dict[str, Any]]) -> None:
        rows[request_index], rows[safety_index] = rows[safety_index], rows[request_index]

    _rewrite_and_expect(
        tmp_path,
        records,
        swap_request_and_safety,
        "safety_decision must follow exactly one tool_request",
    )

    def remove_safety(rows: list[dict[str, Any]]) -> None:
        del rows[safety_index]

    _rewrite_and_expect(
        tmp_path, records, remove_safety, "lacks preceding request and safety decision"
    )

    def deny_without_denying_result(rows: list[dict[str, Any]]) -> None:
        rows[safety_index]["data"]["allowed"] = False

    _rewrite_and_expect(
        tmp_path, records, deny_without_denying_result, "tool succeeded despite safety denial"
    )

    def change_denied_code(rows: list[dict[str, Any]]) -> None:
        rows[safety_index]["data"]["allowed"] = False
        rows[result_index]["data"]["ok"] = False
        rows[result_index]["data"]["code"] = "something_else"

    _rewrite_and_expect(
        tmp_path, records, change_denied_code, "denied tool result code must equal safety code"
    )

    decision_index = _first_index(records, "brain_decision")

    def drop_planned_calls(rows: list[dict[str, Any]]) -> None:
        rows[decision_index]["data"]["calls"] = []

    _rewrite_and_expect(tmp_path, records, drop_planned_calls, "does not match next planned call")

    def remove_result(rows: list[dict[str, Any]]) -> None:
        del rows[result_index]

    _rewrite_and_expect(
        tmp_path,
        records,
        remove_result,
        "unresolved tool call|lacks preceding request|previous brain decision still has unresolved",
    )

    def corrupt_planned_call_id(rows: list[dict[str, Any]]) -> None:
        rows[decision_index]["data"]["calls"][0]["call_id"] = "other"

    _rewrite_and_expect(
        tmp_path, records, corrupt_planned_call_id, "does not match next planned call"
    )

    def bad_tool_request_arguments(rows: list[dict[str, Any]]) -> None:
        rows[request_index]["data"]["arguments"] = "not-an-object"

    _rewrite_and_expect(
        tmp_path, records, bad_tool_request_arguments, "arguments must be an object"
    )


def test_trace_rejects_tool_result_with_unknown_call_id(valid_trace: Path, tmp_path: Path) -> None:
    records = read_trace(valid_trace)
    result_index = _first_index(records, "tool_result")
    records[result_index]["data"]["call_id"] = "c999-0"
    path = tmp_path / "unknown-call.jsonl"
    _write(path, records)
    with pytest.raises(TraceError, match="never planned"):
        verify_trace(path)


def test_trace_recorder_contract(tmp_path: Path) -> None:
    recorder = TraceRecorder(None, mission_id="m1", run_id="r1")
    record = recorder.emit("mission_started", 0, {"scenario": "x", "brain": "heuristic"})
    assert record["seq"] == 1 and record["type"] == "mission_started"
    with pytest.raises(ValueError, match="unknown trace event"):
        recorder.emit("not_a_type", 0, {})
    with pytest.raises(TypeError, match="must be a dict"):
        recorder.emit("reflection", 0, [])  # type: ignore[arg-type]
    recorder.close()
    recorder.close()
    with pytest.raises(RuntimeError, match="closed"):
        recorder.emit("reflection", 0, {})

    path = tmp_path / "nested" / "trace.jsonl"
    writer = TraceRecorder(path, mission_id="m1", run_id="r1")
    writer.emit(
        "observation",
        0,
        {"tick": 0, "nan": float("nan"), "setting": {1, 2}, "object": object()},
    )
    writer.close()
    line = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert line["schema"] == 1 and line["data"]["tick"] == 0
    assert line["data"]["nan"] == "nan"
    assert sorted(line["data"]["setting"]) == [1, 2]
    assert isinstance(line["data"]["object"], str)


def test_json_safe_converts_non_json_types() -> None:
    converted = json_safe({"x": {1, 2}})
    assert sorted(converted["x"]) == [1, 2]
    assert json_safe({"x": (1, 2)}) == {"x": [1, 2]}
    assert json_safe({1: "int-key"}) == {"1": "int-key"}
    assert json_safe(float("inf")) == "inf"
    assert json_safe(None) is None
