"""Thread-safe operator controls shared by the CLI, tests and dashboard."""

from __future__ import annotations

import threading


class ControlChannel:
    """Pause/resume plus a latching emergency stop and a graceful stop flag."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paused = False
        self._pause_reason = ""
        self._estop = False
        self._stop_requested = False
        self._stop_reason = ""

    def pause(self, reason: str = "operator") -> bool:
        with self._lock:
            if self._estop or self._stop_requested:
                return False
            self._paused = True
            self._pause_reason = reason
            return True

    def resume(self) -> bool:
        with self._lock:
            if self._estop or self._stop_requested:
                return False
            self._paused = False
            self._pause_reason = ""
            return True

    def emergency_stop(self, reason: str = "operator_estop") -> None:
        with self._lock:
            self._estop = True
            self._paused = False
            self._pause_reason = ""
            self._stop_reason = reason

    def request_stop(self, reason: str = "service_shutdown") -> None:
        with self._lock:
            self._stop_requested = True
            if not self._stop_reason:
                self._stop_reason = reason

    def reset(self) -> None:
        """Clear all latches; callers must only do this between missions."""

        with self._lock:
            self._paused = False
            self._pause_reason = ""
            self._estop = False
            self._stop_requested = False
            self._stop_reason = ""

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def pause_reason(self) -> str:
        return self._pause_reason

    @property
    def estop(self) -> bool:
        return self._estop

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested

    @property
    def stop_reason(self) -> str:
        return self._stop_reason

    def should_stop(self) -> bool:
        return self._estop or self._stop_requested

    def snapshot(self) -> dict[str, object]:
        return {
            "paused": self._paused,
            "pause_reason": self._pause_reason,
            "estop_latched": self._estop,
            "stop_requested": self._stop_requested,
            "stop_reason": self._stop_reason,
        }
