from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import make_scenario

from rescuemind.adapters import (
    ReplayExhaustedError,
    ReplayRobotAdapter,
    RobotAdapter,
    RosHealthAdapter,
)
from rescuemind.adapters import ros_health as ros_health_module
from rescuemind.belief import BeliefMap
from rescuemind.models import CellObservation, Terrain, ToolCall, ToolOutcome
from rescuemind.sim.world import GridWorld


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value

    def advance(self, delta: float) -> None:
        self.value += delta


def _assert_is_adapter(adapter: RobotAdapter) -> None:
    assert isinstance(adapter, RobotAdapter)


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _recorded_world_observations(count: int = 3) -> list[dict[str, Any]]:
    world = GridWorld(make_scenario())
    rows: list[dict[str, Any]] = []
    for tick in range(count):
        obs = world.observe()
        rows.append(
            {
                **obs.to_dict(),
                "tick": tick,
                "timestamp": 100.0 + tick,
                "expires_at": 100.0 + tick + 5.0,
                "source": "grid_sim",
            }
        )
    return rows


def test_protocol_is_satisfied_by_both_stage1_adapters(tmp_path: Path) -> None:
    replay = ReplayRobotAdapter(_write_jsonl(tmp_path / "ok.jsonl", _recorded_world_observations()))
    ros_adapter = RosHealthAdapter(node=FakeRosNode(), clock=FakeClock())
    _assert_is_adapter(replay)
    _assert_is_adapter(ros_adapter)
    assert isinstance(replay, RobotAdapter)
    assert isinstance(ros_adapter, RobotAdapter)


def test_replay_happy_path_rebases_monotonic_clock_and_exhausts(tmp_path: Path) -> None:
    clock = FakeClock(start=5000.0)
    rows = _recorded_world_observations(2)
    replay = ReplayRobotAdapter(_write_jsonl(tmp_path / "rec.jsonl", rows), clock=clock)

    obs0 = replay.observe()
    assert obs0.timestamp == 5000.0
    assert obs0.expires_at is not None and obs0.expires_at == 5005.0
    assert obs0.source.startswith("replay:")
    clock.advance(1.0)
    obs1 = replay.observe()
    assert obs1.timestamp == 5001.0
    assert obs1.expires_at == 5006.0

    with pytest.raises(ReplayExhaustedError):
        replay.observe()
    health = replay.health()
    assert health["exhausted"] is True
    assert health["readonly"] is True
    assert health["frames_returned"] == 2


def test_replay_expired_observation_rejected_by_belief(tmp_path: Path) -> None:
    clock = FakeClock(start=500.0)
    rows = _recorded_world_observations(2)
    rows[0]["expires_at"] = 100.2
    rows[1]["timestamp"] = 100.1
    rows[1]["expires_at"] = 100.4
    replay = ReplayRobotAdapter(_write_jsonl(tmp_path / "exp.jsonl", rows), clock=clock)
    belief = _belief()

    first = replay.observe()  # anchors frame 0 at local clock 500.0, expires 500.2
    belief.update(first, now=clock())
    assert belief.last_rejection is None
    assert belief.explored_cells() > 0

    clock.advance(0.5)  # second frame was recorded only 0.1s later, so its TTL expired
    obs = replay.observe()
    assert obs.is_expired(clock())
    known_before = dict(belief.cells)
    belief.update(obs, now=clock())
    assert belief.last_rejection == "expired"
    # Footprint overlaps first observation and gets invalidated back to unknown.
    assert belief.cells != known_before or all(
        pos not in {cell.pos for cell in obs.cells} for pos in belief.cells
    )
    assert not belief.safe_passable((0, 0))
    assert replay.health()["expired_frames_returned"] == 1


def test_replay_missing_expires_at_gets_default_ttl(tmp_path: Path) -> None:
    clock = FakeClock(start=2000.0)
    row = _recorded_world_observations(1)[0]
    row["expires_at"] = None
    replay = ReplayRobotAdapter(_write_jsonl(tmp_path / "ttl.jsonl", [row]), clock=clock)
    obs = replay.observe()
    assert obs.expires_at is not None
    assert obs.expires_at - obs.timestamp == pytest.approx(1.0)


def test_replay_out_of_order_lines_reported_and_rejected_by_belief(tmp_path: Path) -> None:
    clock = FakeClock(start=3000.0)
    all_rows = _recorded_world_observations(3)
    # Frame order: tick 0, then tick 2, then out-of-order tick 1 (older monotonic ts).
    late_row = dict(all_rows[1])
    late_row["tick"] = 1
    late_row["timestamp"] = 100.5
    late_row["position"] = [5, 5]
    rows = [all_rows[0], all_rows[2], late_row]
    replay = ReplayRobotAdapter(_write_jsonl(tmp_path / "ooo.jsonl", rows), clock=clock)
    belief = _belief()

    belief.update(replay.observe(), now=clock())
    belief.update(replay.observe(), now=clock())
    assert belief.tick == 2
    position_before = belief.position

    stale_frame = replay.observe()
    belief.update(stale_frame, now=clock())
    assert belief.last_rejection == "out_of_order"
    assert belief.tick == 2
    assert belief.position == position_before != (5, 5)
    assert all(cell.pos not in belief.cells for cell in stale_frame.cells)
    assert replay.health()["out_of_order_frames"] == 1


def test_replay_low_confidence_frame_rejected_by_belief(tmp_path: Path) -> None:
    clock = FakeClock(start=7000.0)
    row = _recorded_world_observations(1)[0]
    row["confidence"] = 0.1
    replay = ReplayRobotAdapter(_write_jsonl(tmp_path / "low.jsonl", [row]), clock=clock)
    belief = _belief()

    obs = replay.observe()
    assert obs.confidence == 0.1
    belief.update(obs, now=clock())
    assert belief.last_rejection == "low_confidence"
    assert belief.explored_cells() == 0


def test_replay_readonly_execute_and_emergency_stop_and_bad_lines(tmp_path: Path) -> None:
    replay = ReplayRobotAdapter(
        _write_jsonl(tmp_path / "ro.jsonl", _recorded_world_observations(1))
    )
    replay.observe()
    result = replay.execute(ToolCall(call_id="c1", name="move", arguments={"direction": "east"}))
    assert not result.ok
    assert result.code == "readonly_mode"
    assert result.outcome is ToolOutcome.DENIED
    assert replay.health()["frames_returned"] == 1

    assert replay.health()["emergency_stop_requested"] is False
    replay.emergency_stop()
    assert replay.health()["emergency_stop_requested"] is True
    assert replay.health()["healthy"] is False

    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON on line 1"):
        ReplayRobotAdapter(bad)


def _belief() -> BeliefMap:
    return BeliefMap(
        width=8,
        height=8,
        base=(0, 0),
        expected_victims=1,
        sensor_radius=3,
        risk_limit=40,
    )


class FakeRosNode:
    """Read-only test double for an rclpy Node. Publishing is a test failure."""

    def __init__(self) -> None:
        self.subscriptions: list[tuple[Any, str, Any, Any]] = []

    def create_subscription(self, msg_type: Any, topic: str, cb: Any, qos: Any) -> object:
        self.subscriptions.append((msg_type, topic, cb, qos))
        return object()

    def create_publisher(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("RosHealthAdapter must never create a publisher")

    def get_topic_names_and_types(self) -> list[tuple[str, list[str]]]:
        return []


def _deliver(node: FakeRosNode, topic: str, msg: Any) -> None:
    for _, sub_topic, cb, _ in node.subscriptions:
        if sub_topic == topic:
            cb(msg)


def _diagnostics(level: int = 0) -> SimpleNamespace:
    entry = SimpleNamespace(level=level, name="bms", message="nominal", hardware_id="sim")
    return SimpleNamespace(status=[entry])


def _battery(pct: float = 0.82, voltage: float = 24.6) -> SimpleNamespace:
    return SimpleNamespace(percentage=pct, voltage=voltage)


def _pose(x: float = 1.4, y: float = -2.3, confidence: float | None = 0.92) -> SimpleNamespace:
    position = SimpleNamespace(x=x, y=y, z=0.0)
    pose = SimpleNamespace(position=position, orientation=SimpleNamespace(), covariance=[0.01] * 36)
    msg = SimpleNamespace(pose=pose)
    if confidence is not None:
        msg.confidence = confidence
    return msg


def test_ros_health_adapter_readonly_subscriptions_and_health_mapping() -> None:
    clock = FakeClock(start=10.0)
    node = FakeRosNode()
    estop_calls: list[str] = []
    adapter = RosHealthAdapter(
        node=node,
        clock=clock,
        on_emergency_stop=lambda: estop_calls.append("estop"),
    )
    assert [sub[1] for sub in node.subscriptions] == [
        "/diagnostics",
        "/battery_state",
        "/amcl_pose",
    ]

    # Before localization arrives, confidence must be 0 so belief never assumes base/pose.
    initial_obs = adapter.observe()
    assert initial_obs.confidence == 0.0
    assert initial_obs.cells == ()
    belief = _belief()
    belief.update(initial_obs, now=clock())
    assert belief.last_rejection == "low_confidence"
    assert belief.explored_cells() == 0  # no fabricated free-floor cells

    _deliver(node, "/diagnostics", _diagnostics(level=0))
    _deliver(node, "/battery_state", _battery(pct=0.76, voltage=25.1))
    _deliver(node, "/amcl_pose", _pose(x=1.6, y=-2.2, confidence=0.91))
    health = adapter.health()
    assert health["healthy"] is True
    assert health["battery_percentage"] == pytest.approx(0.76)
    assert health["battery_voltage"] == pytest.approx(25.1)
    assert health["localization_confidence"] == pytest.approx(0.91)
    assert health["diagnostics_ok"] is True

    obs = adapter.observe()
    assert obs.position == (2, -2)
    assert obs.battery == 76
    assert obs.cells == ()
    assert obs.confidence == pytest.approx(0.91)
    assert obs.expires_at is not None and obs.expires_at > obs.timestamp
    belief.update(obs, now=clock())
    assert belief.last_rejection is None
    assert belief.explored_cells() == 0  # read-only adapter never claims free terrain

    call = ToolCall(call_id="c2", name="move", arguments={"direction": "north"})
    denied = adapter.execute(call)
    assert not denied.ok and denied.code == "readonly_mode"

    adapter.emergency_stop()
    assert estop_calls == ["estop"]
    assert adapter.health()["emergency_stop_requested"] is True
    assert adapter.health()["healthy"] is False


def test_ros_health_stale_data_expires_observation_and_health() -> None:
    clock = FakeClock(start=50.0)
    node = FakeRosNode()
    adapter = RosHealthAdapter(node=node, clock=clock, observation_ttl_s=0.5)
    _deliver(node, "/diagnostics", _diagnostics())
    _deliver(node, "/battery_state", _battery())
    _deliver(node, "/amcl_pose", _pose())

    clock.advance(0.6)  # past observation TTL, within battery TTL
    obs = adapter.observe()
    assert obs.is_expired(clock())
    belief = _belief()
    belief.update(obs, now=clock())
    assert belief.last_rejection == "expired"
    assert adapter.health()["localization_fresh"] is False

    clock.advance(2.5)  # now battery is also stale
    health = adapter.health()
    assert health["battery_fresh"] is False
    assert health["healthy"] is False


def test_ros_health_localization_covariance_fallback_and_error_level() -> None:
    clock = FakeClock(start=1.0)
    node = FakeRosNode()
    adapter = RosHealthAdapter(node=node, clock=clock)
    _deliver(node, "/diagnostics", _diagnostics(level=2))
    _deliver(node, "/battery_state", _battery())
    _deliver(node, "/amcl_pose", _pose(confidence=None))
    obs = adapter.observe()
    assert 0.0 < obs.confidence <= 1.0
    health = adapter.health()
    assert health["diagnostics_ok"] is False
    assert health["healthy"] is False


def test_ros_health_optional_import_and_lazy_node_creation(monkeypatch: pytest.MonkeyPatch) -> None:
    # Importing the module and constructing with an injected node works without rclpy.
    monkeypatch.setattr(ros_health_module, "_ROS_AVAILABLE", False)
    monkeypatch.setattr(ros_health_module, "_rclpy", None)
    with pytest.raises(RuntimeError, match="ROS 2 Python packages"):
        RosHealthAdapter(node=None)


def test_pyproject_core_zero_dependencies_and_ros_extra() -> None:
    import tomllib

    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["dependencies"] == []
    assert any(req.startswith("rclpy") for req in data["project"]["optional-dependencies"]["ros"])


def test_gridworld_cells_type_preserved_for_replay_parser(tmp_path: Path) -> None:
    row = _recorded_world_observations(1)[0]
    replay = ReplayRobotAdapter(_write_jsonl(tmp_path / "t.jsonl", [row]))
    obs = replay.observe()
    assert obs.cells
    assert all(isinstance(cell, CellObservation) for cell in obs.cells)
    assert all(isinstance(cell.terrain, Terrain) for cell in obs.cells)
