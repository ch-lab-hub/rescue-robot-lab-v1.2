"""Decision-context contract shared by brains, prompts and the kernel."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .belief import BeliefMap
from .models import BrainResponse, Coord, Scenario


@dataclass(frozen=True)
class BrainContext:
    """Everything a brain may use for one decision.

    It intentionally contains no ground-truth walls, hidden victims or
    simulator-only hazard state. Those remain in ``GridWorld`` and the safety
    governor; the brain sees only the briefing and observation-derived belief.
    """

    scenario: Scenario
    belief: BeliefMap
    tick: int
    steps_left: int
    battery: int
    kits: int
    position: Coord
    current_risk: int
    command_complete: bool
    comms_up: bool
    plan: tuple[str, ...] = ()
    recent_results: tuple[dict[str, Any], ...] = ()
    memories: tuple[dict[str, Any], ...] = ()


class BaseBrain(Protocol):
    name: str

    def decide(self, context: BrainContext) -> BrainResponse:  # pragma: no cover - protocol
        ...
