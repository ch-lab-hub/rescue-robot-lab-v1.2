"""Hardware-facing adapter interfaces.

Stage 1 is read-only: ``RobotAdapter`` is frozen as a Protocol, while concrete
adapters here only implement observation and health reporting without actuating
hardware or publishing control topics. Runtime dependencies remain zero; ROS 2
imports in ``ros_health`` are optional and guarded by ``ImportError``.
"""

from .base import RobotAdapter
from .replay import DEFAULT_REPLAY_TTL_S, ReplayExhaustedError, ReplayRobotAdapter
from .ros_health import RosHealthAdapter

__all__ = [
    "DEFAULT_REPLAY_TTL_S",
    "ReplayExhaustedError",
    "ReplayRobotAdapter",
    "RobotAdapter",
    "RosHealthAdapter",
]
