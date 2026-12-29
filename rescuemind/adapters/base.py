"""Frozen hardware-facing adapter contract (Stage 1: read-only)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..models import Observation, ToolCall, ToolOutcome, ToolResult


@runtime_checkable
class RobotAdapter(Protocol):
    """Interface between the cognitive/safety layer and a robot backend.

    The shape follows docs/ROBOT_INTEGRATION.md section 2. Stage 1 freezes this
    interface but implements only the read-only path (``observe`` and ``health``).
    Read-only implementations must refuse ``execute`` without actuating anything,
    and ``emergency_stop`` only records a local software request: the physical
    E-stop and brake circuit must stay independent of the main program.
    """

    def observe(self) -> Observation:
        """Return a timestamped, confidence-aware observation; never ground truth."""
        ...

    def execute(self, call: ToolCall) -> ToolResult:
        """Execute a validated action; read-only adapters deny it without side effects."""
        ...

    def emergency_stop(self) -> None:
        """Best-effort software request; the hardware E-stop must remain independent."""
        ...

    def health(self) -> dict[str, object]:
        """Battery BMS, localization confidence, diagnostics and adapter health."""
        ...


def readonly_denial(call: ToolCall, *, tick: int, adapter_name: str) -> ToolResult:
    """Return the uniform denial used by read-only adapters for ``execute``."""

    return ToolResult(
        call_id=call.call_id,
        name=call.name,
        ok=False,
        code="readonly_mode",
        message=f"{adapter_name} is read-only (Stage 1); no actuator command was issued",
        tick=tick,
        outcome=ToolOutcome.DENIED,
    )
