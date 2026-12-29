"""Optional ROS 2 read-only health/localization adapter.

Only ``observe`` and ``health`` are implemented for hardware-facing read-only
operation. This adapter creates *subscriptions only*: it never creates a ROS 2
publisher and never publishes to control topics (e.g. ``cmd_vel``). ``execute``
always returns a denial. ``emergency_stop`` only latches a local software flag and
optionally notifies a caller-supplied callback; it is not a substitute for the
independent hardware E-stop or brake circuit.

ROS 2 packages are imported under ``try/except ImportError`` so the core runtime
keeps zero third-party dependencies and unit tests run without ROS 2 installed.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any

from ..models import MissionStatus, Observation, ToolCall, ToolResult
from .base import readonly_denial

__all__ = ["RosHealthAdapter"]

# Placeholder thresholds for read-only health monitoring. None of these have been
# measured on target hardware yet; see docs/UNVERIFIED.md.
DEFAULT_OBSERVATION_TTL_S = 0.5  # [unverified]
DEFAULT_BATTERY_STALE_S = 2.0  # [unverified]
DEFAULT_DIAGNOSTICS_STALE_S = 5.0  # [unverified]
DEFAULT_COVARIANCE_CONFIDENCE_SCALE = 1.0  # [unverified]
DEFAULT_SUBSCRIPTION_QOS_DEPTH = 10  # [unverified]

# Defined by diagnostic_msgs/DiagnosticStatus (level=2 means ERROR), not a measured value.
DIAGNOSTIC_STATUS_ERROR = 2

# Pre-typed as Any so mypy strict passes both with and without ROS 2 installed.
_rclpy: Any = None
_DiagnosticArray: Any = None
_BatteryState: Any = None
_PoseWithCovarianceStamped: Any = None
_sensor_data_qos: Any = None

try:
    import rclpy as _rclpy_mod
    from diagnostic_msgs.msg import DiagnosticArray as _DiagnosticArray_cls
    from geometry_msgs.msg import PoseWithCovarianceStamped as _PoseMsg_cls
    from rclpy.qos import qos_profile_sensor_data as _sensor_qos
    from sensor_msgs.msg import BatteryState as _BatteryState_cls

    _rclpy = _rclpy_mod
    _DiagnosticArray = _DiagnosticArray_cls
    _PoseWithCovarianceStamped = _PoseMsg_cls
    _BatteryState = _BatteryState_cls
    _sensor_data_qos = _sensor_qos
    _ROS_AVAILABLE = True
except ImportError:
    _ROS_AVAILABLE = False


def _clamp_unit(value: float) -> float:
    return max(0.0, min(1.0, value))


class RosHealthAdapter:
    """Read-only subscriber for ``/diagnostics``, battery BMS and localization confidence."""

    def __init__(
        self,
        *,
        node: Any | None = None,
        node_name: str = "rescuemind_health_adapter",
        diagnostics_topic: str = "/diagnostics",
        battery_topic: str = "/battery_state",
        localization_topic: str = "/amcl_pose",
        localization_msg_type: Any | None = None,
        observation_ttl_s: float = DEFAULT_OBSERVATION_TTL_S,
        qos_depth: int = DEFAULT_SUBSCRIPTION_QOS_DEPTH,
        clock: Callable[[], float] = time.monotonic,
        on_emergency_stop: Callable[[], None] | None = None,
    ) -> None:
        if observation_ttl_s <= 0.0:
            raise ValueError("observation_ttl_s must be positive")
        if qos_depth < 1:
            raise ValueError("qos_depth must be >= 1")
        self._clock = clock
        self._observation_ttl_s = float(observation_ttl_s)
        self._on_emergency_stop = on_emergency_stop
        self._owns_node = False

        if node is None:
            if not _ROS_AVAILABLE or _rclpy is None:
                raise RuntimeError(
                    "ROS 2 Python packages (rclpy) are unavailable; install the 'ros' extra "
                    "inside a ROS 2 environment or inject a compatible node"
                )
            if not _rclpy.ok():
                _rclpy.init()
            self._node: Any = _rclpy.create_node(node_name)
            self._owns_node = True
        else:
            self._node = node

        qos_profile = _sensor_data_qos if _sensor_data_qos is not None else qos_depth
        self._subscriptions: list[Any] = []
        self._battery_topic = battery_topic
        self._diagnostics_topic = diagnostics_topic
        self._localization_topic = localization_topic
        self._subscribe(_DiagnosticArray, diagnostics_topic, self._on_diagnostics, qos_profile)
        self._subscribe(_BatteryState, battery_topic, self._on_battery, qos_profile)
        pose_type = (
            localization_msg_type
            if localization_msg_type is not None
            else _PoseWithCovarianceStamped
        )
        self._subscribe(pose_type, localization_topic, self._on_localization, qos_profile)

        self._diagnostics_received_at: float | None = None
        self._diagnostics_max_level: int | None = None
        self._diagnostics_items: list[dict[str, object]] = []

        self._battery_received_at: float | None = None
        self._battery_percentage: float | None = None
        self._battery_voltage: float | None = None

        self._localization_received_at: float | None = None
        self._localization_confidence = 0.0
        self._position: tuple[int, int] = (0, 0)

        self._emergency_stop_requested = False
        self._observation_seq = 0
        self._last_observation_tick = 0

    def _subscribe(self, msg_type: Any, topic: str, callback: Any, qos: Any) -> None:
        self._subscriptions.append(self._node.create_subscription(msg_type, topic, callback, qos))

    # ------------------------------------------------------------- callbacks
    def _on_diagnostics(self, msg: Any) -> None:
        self._diagnostics_received_at = self._clock()
        statuses = getattr(msg, "status", []) or []
        levels: list[int] = []
        items: list[dict[str, object]] = []
        for entry in statuses:
            level = int(getattr(entry, "level", 0))
            levels.append(level)
            items.append(
                {
                    "name": str(getattr(entry, "name", "")),
                    "level": level,
                    "message": str(getattr(entry, "message", "")),
                    "hardware_id": str(getattr(entry, "hardware_id", "")),
                }
            )
        self._diagnostics_max_level = max(levels, default=0)
        self._diagnostics_items = items

    def _on_battery(self, msg: Any) -> None:
        self._battery_received_at = self._clock()
        raw_pct = getattr(msg, "percentage", None)
        self._battery_percentage = (
            _clamp_unit(float(raw_pct))
            if isinstance(raw_pct, (int, float)) and math.isfinite(float(raw_pct))
            else None
        )
        raw_v = getattr(msg, "voltage", None)
        self._battery_voltage = (
            float(raw_v)
            if isinstance(raw_v, (int, float)) and math.isfinite(float(raw_v))
            else None
        )

    def _on_localization(self, msg: Any) -> None:
        now = self._clock()
        pose_container = getattr(msg, "pose", msg)
        pose = getattr(pose_container, "pose", pose_container)
        position = getattr(pose, "position", None)
        if position is not None:
            x = float(getattr(position, "x", 0.0))
            y = float(getattr(position, "y", 0.0))
        elif isinstance(pose_container, dict):
            x = float(pose_container.get("x", 0.0))
            y = float(pose_container.get("y", 0.0))
        else:
            return
        if not (math.isfinite(x) and math.isfinite(y)):
            return
        self._position = (round(x), round(y))
        self._localization_received_at = now

        raw_confidence = getattr(msg, "confidence", None)
        if isinstance(raw_confidence, (int, float)) and math.isfinite(float(raw_confidence)):
            self._localization_confidence = _clamp_unit(float(raw_confidence))
            return

        covariance = getattr(pose_container, "covariance", None)
        if covariance is not None and len(covariance) >= 8:
            var_x = max(0.0, float(covariance[0]))
            var_y = max(0.0, float(covariance[7]))
            scale = DEFAULT_COVARIANCE_CONFIDENCE_SCALE
            self._localization_confidence = _clamp_unit(1.0 / (1.0 + scale * (var_x + var_y)))
        else:
            self._localization_confidence = 0.0

    # ------------------------------------------------------------- adapter API
    def observe(self) -> Observation:
        now = self._clock()
        self._observation_seq += 1
        self._last_observation_tick = self._observation_seq

        if self._localization_received_at is None:
            timestamp = now
            expires_at = now + self._observation_ttl_s
            confidence = 0.0
        else:
            timestamp = self._localization_received_at
            expires_at = timestamp + self._observation_ttl_s
            confidence = self._localization_confidence

        battery_pct = self._battery_percentage
        battery_int = round(battery_pct * 100.0) if battery_pct is not None else 0

        return Observation(
            tick=self._observation_seq,
            position=self._position,
            battery=battery_int,
            kits=0,
            steps_left=0,
            cells=(),
            hazards=(),
            comms_up=self._subscriptions_live(now),
            command_complete=False,
            mission_status=MissionStatus.PAUSED,
            timestamp=timestamp,
            source="ros_health",
            confidence=confidence,
            expires_at=expires_at,
        )

    def execute(self, call: ToolCall) -> ToolResult:
        return readonly_denial(
            call, tick=self._last_observation_tick, adapter_name="RosHealthAdapter"
        )

    def emergency_stop(self) -> None:
        self._emergency_stop_requested = True
        if self._on_emergency_stop is not None:
            self._on_emergency_stop()

    def _battery_fresh(self, now: float) -> bool:
        return (
            self._battery_received_at is not None
            and now - self._battery_received_at <= DEFAULT_BATTERY_STALE_S
        )

    def _localization_fresh(self, now: float) -> bool:
        return (
            self._localization_received_at is not None
            and now - self._localization_received_at < self._observation_ttl_s
        )

    def _diagnostics_fresh(self, now: float) -> bool:
        return (
            self._diagnostics_received_at is not None
            and now - self._diagnostics_received_at <= DEFAULT_DIAGNOSTICS_STALE_S
        )

    def _subscriptions_live(self, now: float) -> bool:
        return self._battery_fresh(now) and self._localization_fresh(now)

    def health(self) -> dict[str, object]:
        now = self._clock()
        battery_age = None if self._battery_received_at is None else now - self._battery_received_at
        loc_age = (
            None if self._localization_received_at is None else now - self._localization_received_at
        )
        diag_age = (
            None if self._diagnostics_received_at is None else now - self._diagnostics_received_at
        )
        battery_fresh = self._battery_fresh(now)
        loc_fresh = self._localization_fresh(now)
        diag_fresh = self._diagnostics_fresh(now)
        max_level = self._diagnostics_max_level
        diagnostics_ok = diag_fresh and (max_level is None or max_level < DIAGNOSTIC_STATUS_ERROR)
        healthy = (
            not self._emergency_stop_requested and battery_fresh and loc_fresh and diagnostics_ok
        )
        return {
            "adapter": "ros_health",
            "readonly": True,
            "ros_available": _ROS_AVAILABLE,
            "healthy": healthy,
            "emergency_stop_requested": self._emergency_stop_requested,
            "comms_up": self._subscriptions_live(now),
            "battery_topic": self._battery_topic,
            "battery_percentage": self._battery_percentage,
            "battery_voltage": self._battery_voltage,
            "battery_age_s": battery_age,
            "battery_fresh": battery_fresh,
            "diagnostics_topic": self._diagnostics_topic,
            "diagnostics_max_level": max_level,
            "diagnostics_age_s": diag_age,
            "diagnostics_fresh": diag_fresh,
            "diagnostics_ok": diagnostics_ok,
            "diagnostics": list(self._diagnostics_items),
            "localization_topic": self._localization_topic,
            "localization_confidence": self._localization_confidence,
            "localization_age_s": loc_age,
            "localization_fresh": loc_fresh,
            "subscribed_topics": [
                self._diagnostics_topic,
                self._battery_topic,
                self._localization_topic,
            ],
        }

    def close(self) -> None:
        if self._owns_node and self._node is not None:
            self._node.destroy_node()
            self._node = None
            self._owns_node = False
