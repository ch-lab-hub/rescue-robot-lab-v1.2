"""Append-only JSONL mission traces and a strict semantic verifier."""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import TraceError
from .models import utc_now

TRACE_TYPES = frozenset(
    {
        "mission_started",
        "mission_resumed",
        "brain_decision",
        "brain_error",
        "tool_request",
        "tool_rejected",
        "safety_decision",
        "tool_result",
        "world_event",
        "observation",
        "checkpoint",
        "reflection",
        "memory_error",
        "mission_finished",
    }
)


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(item) for item in value]
    return str(value)


@dataclass(frozen=True)
class TraceSummary:
    events: int
    mission_id: str
    run_id: str
    status: str
    rescued: int
    expected: int
    tool_calls: int
    denied_calls: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": True,
            "events": self.events,
            "mission_id": self.mission_id,
            "run_id": self.run_id,
            "status": self.status,
            "rescued": self.rescued,
            "expected": self.expected,
            "tool_calls": self.tool_calls,
            "denied_calls": self.denied_calls,
        }


class TraceRecorder:
    """Write one self-contained JSONL trace for a run."""

    def __init__(self, path: str | Path | None, *, mission_id: str, run_id: str) -> None:
        self.path = Path(path).expanduser() if path is not None else None
        self.mission_id = mission_id
        self.run_id = run_id
        self._lock = threading.Lock()
        self._start = time.monotonic()
        self._seq = 0
        self._closed = False
        self._fp: Any = None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fp = self.path.open("w", encoding="utf-8", newline="\n")

    def emit(self, event_type: str, tick: int, data: dict[str, Any]) -> dict[str, Any]:
        if event_type not in TRACE_TYPES:
            raise ValueError(f"unknown trace event type {event_type!r}")
        if not isinstance(data, dict):
            raise TypeError("trace event data must be a dict")
        with self._lock:
            if self._closed:
                raise RuntimeError("trace recorder is closed")
            self._seq += 1
            record = {
                "schema": 1,
                "seq": self._seq,
                "t_ms": int((time.monotonic() - self._start) * 1000),
                "timestamp": utc_now(),
                "tick": int(tick),
                "type": event_type,
                "mission_id": self.mission_id,
                "run_id": self.run_id,
                "data": json_safe(data),
            }
            if self._fp is not None:
                self._fp.write(
                    json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                )
                self._fp.write("\n")
                self._fp.flush()
            return record

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._fp is not None:
                self._fp.flush()
                self._fp.close()
                self._fp = None


def read_trace(path: str | Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        with Path(path).expanduser().open("r", encoding="utf-8-sig") as handle:
            for lineno, raw in enumerate(handle, start=1):
                line = raw.rstrip("\r\n")
                if not line:
                    raise TraceError(f"line {lineno}: empty line in JSONL trace")
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise TraceError(f"line {lineno}: invalid JSON ({exc.msg})") from exc
                if not isinstance(record, dict):
                    raise TraceError(f"line {lineno}: trace record must be an object")
                records.append(record)
    except FileNotFoundError as exc:
        raise TraceError(f"trace file not found: {path}") from exc
    return records


class _CallState:
    def __init__(self) -> None:
        self.requested = False
        self.safety: bool | None = None
        self.safety_code: str | None = None
        self.finished = False


def verify_trace(path: str | Path) -> TraceSummary:
    """Validate structure, ordering, pairing and finish records of a trace."""

    records = read_trace(path)
    if not records:
        raise TraceError("trace is empty")
    required = {
        "schema",
        "seq",
        "t_ms",
        "timestamp",
        "tick",
        "type",
        "mission_id",
        "run_id",
        "data",
    }
    first = records[0]
    mission_id = _require_str(first, "mission_id", 1)
    run_id = _require_str(first, "run_id", 1)
    prev_t = -1
    prev_tick = -1
    expected_calls: list[str] = []
    calls: dict[str, _CallState] = {}
    finished = False
    status = ""
    rescued = 0
    expected = 0
    denied = 0
    started_events = 0

    for index, record in enumerate(records):
        lineno = index + 1
        missing = required - set(record)
        if missing:
            raise TraceError(f"line {lineno}: missing field(s) {sorted(missing)}")
        if record["schema"] != 1:
            raise TraceError(f"line {lineno}: unsupported schema {record['schema']!r}")
        if record["seq"] != lineno:
            raise TraceError(f"line {lineno}: seq must be contiguous from 1, got {record['seq']!r}")
        if not _is_int(record["t_ms"]) or record["t_ms"] < prev_t:
            raise TraceError(f"line {lineno}: t_ms must be nondecreasing integers")
        prev_t = int(record["t_ms"])
        if not _is_int(record["tick"]) or record["tick"] < prev_tick:
            raise TraceError(f"line {lineno}: tick must be nondecreasing integers")
        prev_tick = int(record["tick"])
        if record["mission_id"] != mission_id or record["run_id"] != run_id:
            raise TraceError(f"line {lineno}: mission_id/run_id changed within a trace")
        if not isinstance(record["timestamp"], str) or not record["timestamp"]:
            raise TraceError(f"line {lineno}: timestamp must be a non-empty string")
        event_type = record["type"]
        if event_type not in TRACE_TYPES:
            raise TraceError(f"line {lineno}: unknown event type {event_type!r}")
        data = record["data"]
        if not isinstance(data, dict):
            raise TraceError(f"line {lineno}: data must be an object")
        if finished:
            raise TraceError(f"line {lineno}: event after mission_finished")
        if index == 0 and event_type not in {"mission_started", "mission_resumed"}:
            raise TraceError(
                f"line {lineno}: first event must be mission_started or mission_resumed"
            )
        if index > 0 and event_type in {"mission_started", "mission_resumed"}:
            raise TraceError(f"line {lineno}: duplicate mission start")
        if event_type in {"mission_started", "mission_resumed"}:
            started_events += 1
            _require_str(data, "brain", 1)
            _require_str(data, "scenario", 1)
        elif event_type == "brain_decision":
            if expected_calls:
                raise TraceError(
                    f"line {lineno}: previous brain decision still has unresolved tool calls"
                )
            _require_int(data, "decision")
            _require_str(data, "brain", 1)
            _require_str(data, "thought", 0)
            raw_calls = data.get("calls")
            if not isinstance(raw_calls, list):
                raise TraceError(f"line {lineno}: brain_decision.calls must be a list")
            seen_in_decision: set[str] = set()
            for item in raw_calls:
                if not isinstance(item, dict):
                    raise TraceError(f"line {lineno}: each planned call must be an object")
                call_id = item.get("call_id")
                if not isinstance(call_id, str) or not call_id:
                    raise TraceError(f"line {lineno}: planned call lacks call_id")
                if call_id in seen_in_decision:
                    raise TraceError(f"line {lineno}: duplicate call_id {call_id!r} in decision")
                seen_in_decision.add(call_id)
                expected_calls.append(call_id)
                calls[call_id] = _CallState()
        elif event_type == "tool_request":
            call_id = _pop_expected(lineno, data, expected_calls)
            _require_str(data, "name", 1)
            if not isinstance(data.get("arguments"), dict):
                raise TraceError(f"line {lineno}: tool_request.arguments must be an object")
            state = calls[call_id]
            if state.requested:
                raise TraceError(f"line {lineno}: duplicate tool_request for {call_id!r}")
            state.requested = True
            if state.finished:
                raise TraceError(f"line {lineno}: tool_result precedes tool_request")
        elif event_type == "tool_rejected":
            call_id = _pop_expected(lineno, data, expected_calls)
            state = calls[call_id]
            if state.finished or state.requested or state.safety is not None:
                raise TraceError(f"line {lineno}: invalid tool_rejected placement for {call_id!r}")
            _require_str(data, "code", 1)
            _require_str(data, "message", 0)
            state.finished = True
        elif event_type == "safety_decision":
            call_id = _require_str(data, "call_id", 1)
            state = _state_for(lineno, calls, call_id)
            if not state.requested or state.safety is not None or state.finished:
                raise TraceError(
                    f"line {lineno}: safety_decision must follow exactly one tool_request"
                )
            if not isinstance(data.get("allowed"), bool):
                raise TraceError(f"line {lineno}: safety_decision.allowed must be boolean")
            _require_str(data, "code", 1)
            _require_str(data, "reason", 0)
            state.safety = bool(data["allowed"])
            state.safety_code = str(data["code"])
            if not state.safety:
                denied += 1
        elif event_type == "tool_result":
            call_id = _require_str(data, "call_id", 1)
            state = _state_for(lineno, calls, call_id)
            if not state.requested or state.safety is None or state.finished:
                raise TraceError(
                    f"line {lineno}: tool_result for {call_id!r} lacks preceding request and safety decision"
                )
            if not isinstance(data.get("ok"), bool):
                raise TraceError(f"line {lineno}: tool_result.ok must be boolean")
            _require_str(data, "code", 1)
            _require_str(data, "message", 0)
            if not isinstance(data.get("data"), dict):
                raise TraceError(f"line {lineno}: tool_result.data must be an object")
            if state.safety is False and data["ok"]:
                raise TraceError(
                    f"line {lineno}: tool succeeded despite safety denial ({call_id!r})"
                )
            if state.safety is False and data["code"] != state.safety_code:
                raise TraceError(
                    f"line {lineno}: denied tool result code must equal safety code "
                    f"({data['code']!r} != {state.safety_code!r})"
                )
            state.finished = True
        elif event_type == "brain_error":
            _require_str(data, "message", 1)
        elif event_type == "world_event":
            _require_str(data, "kind", 1)
            if not isinstance(data.get("data"), dict):
                raise TraceError(f"line {lineno}: world_event.data must be an object")
        elif event_type == "observation":
            _require_int(data, "tick")
        elif event_type == "checkpoint":
            _require_int(data, "tick")
            _require_int(data, "decision")
        elif event_type == "reflection":
            _require_str(data, "text", 1)
            _require_str(data, "source", 1)
        elif event_type == "memory_error":
            _require_str(data, "message", 1)
        elif event_type == "mission_finished":
            if expected_calls:
                raise TraceError(f"line {lineno}: mission_finished with unresolved tool calls")
            status = _require_str(data, "status", 1)
            _require_str(data, "reason", 1)
            raw_metrics = data.get("metrics")
            if not isinstance(raw_metrics, dict):
                raise TraceError(f"line {lineno}: mission_finished.metrics must be an object")
            rescued = _optional_int(raw_metrics.get("rescued"), 0)
            expected = _optional_int(raw_metrics.get("expected_victims"), 0)
            finished = True

    if started_events != 1:
        raise TraceError("trace must contain exactly one mission start")
    if not finished or records[-1]["type"] != "mission_finished":
        raise TraceError("trace must end with mission_finished")
    unresolved = [call_id for call_id, state in calls.items() if not state.finished]
    if unresolved:
        raise TraceError(f"unresolved tool call(s): {', '.join(unresolved[:5])}")
    return TraceSummary(
        events=len(records),
        mission_id=mission_id,
        run_id=run_id,
        status=status,
        rescued=rescued,
        expected=expected,
        tool_calls=sum(1 for state in calls.values() if state.requested),
        denied_calls=denied,
    )


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _optional_int(value: Any, default: int) -> int:
    return int(value) if _is_int(value) else default


def _require_int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TraceError(f"{key} must be an integer")
    return value


def _require_str(data: dict[str, Any], key: str, min_len: int) -> str:
    value = data.get(key)
    if not isinstance(value, str) or len(value) < min_len:
        raise TraceError(f"{key} must be a string of length >= {min_len}")
    return value


def _pop_expected(lineno: int, data: dict[str, Any], expected: list[str]) -> str:
    call_id = _require_str(data, "call_id", 1)
    if not expected or expected[0] != call_id:
        wanted = expected[0] if expected else "<none>"
        raise TraceError(
            f"line {lineno}: call_id {call_id!r} does not match next planned call {wanted!r}"
        )
    expected.pop(0)
    return call_id


def _state_for(lineno: int, calls: dict[str, _CallState], call_id: str) -> _CallState:
    state = calls.get(call_id)
    if state is None:
        raise TraceError(
            f"line {lineno}: call_id {call_id!r} was never planned by a brain_decision"
        )
    return state
