"""RescueMind: a safety-governed rescue-robot agent simulation runtime.

The core package is intentionally dependency-free at runtime.  The C simulator
in ``rescue_agent/`` is retained as a frozen historical reference.  In addition
to the grid simulation runtime, ``rescuemind.adapters`` provides a frozen
``RobotAdapter`` protocol with replay and optional read-only ROS 2 health
adapters (Stage 1 read-only scope only: no motion/control driver, not wired into
``MissionRunner`` and not validated on physical hardware).
"""

from __future__ import annotations

__version__ = "1.2.0"

__all__ = ["__version__"]
