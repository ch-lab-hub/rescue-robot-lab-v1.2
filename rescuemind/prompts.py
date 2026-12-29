"""Prompt construction for the OpenAI-compatible tool-calling brain."""

from __future__ import annotations

import json
from typing import Any

from .belief import BeliefMap
from .brain_helpers import compact_context
from .brains.base import BrainContext

SYSTEM_PROMPT = """You are RescueMind, the mission commander of a ground rescue robot operating in a collapsed structure. This is a simulation, but the safety constraints are real and enforced externally.

You act ONLY through the provided tools. Every tool call is executed immediately in order, and a deterministic safety governor may veto any action. Facts not present in the supplied context are unknown; never invent coordinates, survivors or map features.

Mission priorities, in order:
1. Do not enter unknown cells, walls, or cells whose known risk is at or above the limit. If your current cell is hazardous, call evacuate() first.
2. Keep enough battery for the trip back to base. Return to base and charge() when battery or rescue kits are low.
3. Rescue every reported survivor, starting with the best reachable combination of triage priority, distance and risk. To rescue: navigate_to the survivor's known cell, then call rescue_victim on the next turn.
4. After every reported survivor is rescued, return to base and call finish_mission. finish_mission is rejected unless all survivors are rescued and the robot is at base.
5. Use update_plan when your short plan changes, remember only evidence-based notes, and query_memory when past lessons could change the decision.

How to act:
- Prefer one high-level navigation call plus optional update_plan/remember, up to three tool calls per response.
- navigate_to only accepts known floor cells and executes up to max_steps ticks. It may stop early if new information makes the next step unsafe.
- If a tool is denied or returns an error, adapt; do not repeat the same rejected call.
- wait() is only sensible when hazards are decaying and no feasible rescue or exploration action exists. Never wait in a hazardous cell.
- Keep reasoning concise in the visible text field. The operator sees it.
"""


def _belief_ascii(belief: BeliefMap, limit: int = 1600) -> list[str] | None:
    if belief.width * belief.height > limit:
        return None
    unrescued = {
        victim.pos: victim.id for victim in belief.victims.values() if victim.status == "detected"
    }
    rescued = {
        victim.pos: victim.id for victim in belief.victims.values() if victim.status == "rescued"
    }
    rows: list[str] = []
    for y in range(belief.height):
        cells: list[str] = []
        for x in range(belief.width):
            point = (x, y)
            memory = belief.cell_at(point)
            if memory is None:
                symbol = "?"
            elif point in unrescued:
                symbol = "V"
            elif point in rescued:
                symbol = "v"
            elif point == belief.base:
                symbol = "B"
            elif point == belief.position:
                symbol = "R"
            elif memory.terrain.value == "wall":
                symbol = "#"
            elif memory.risk >= belief.risk_limit:
                symbol = "!"
            elif memory.risk > 0:
                symbol = "+"
            else:
                symbol = "."
            cells.append(symbol)
        rows.append(f"{y:02d} " + "".join(cells))
    header = "   " + "".join(str(x % 10) for x in range(belief.width))
    return [header, *rows]


def build_user_payload(context: BrainContext) -> dict[str, Any]:
    scenario = context.scenario
    belief = context.belief
    payload = compact_context(context)
    known_hazards = []
    for known in belief.hazards.values():
        hazard = known.sighting
        known_hazards.append(
            {
                "id": hazard.id,
                "kind": hazard.kind.value,
                "x": hazard.x,
                "y": hazard.y,
                "radius": hazard.radius,
                "intensity": hazard.intensity,
                "decay_per_tick": hazard.decay_per_tick,
                "last_seen_tick": known.last_seen_tick,
                "stale_ticks": max(0, belief.tick - known.last_seen_tick),
                "remembered_risk_is_stale": belief.tick > known.last_seen_tick,
            }
        )
    payload["known_hazards"] = known_hazards
    payload["belief_ascii"] = _belief_ascii(belief)
    payload["legend"] = {
        "?": "unknown",
        "#": "known wall",
        ".": "known floor",
        "+": "known floor with non-zero observed risk",
        "!": "known floor at/above risk limit",
        "B": "base",
        "R": "robot",
        "V": "detected survivor",
        "v": "rescued survivor",
        "belief_note": (
            "Risk values are retained conservatively until a cell is observed again. "
            "Unknown cells are never safe to enter."
        ),
    }
    payload["briefing"] = scenario.briefing()
    return payload


def build_llm_messages(context: BrainContext) -> list[dict[str, Any]]:
    payload = build_user_payload(context)
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "Current mission state (JSON):\n"
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]


REFLECTION_SYSTEM_PROMPT = """You are the after-action reviewer for a rescue robot mission. Write one concise, evidence-based lesson (at most 60 words) that would improve a future mission in a similar collapsed-structure scenario. Do not claim facts absent from the metrics. Return only a JSON object with keys "lesson" (string) and "tags" (array of up to five short lowercase tags).
"""


def build_reflection_messages(scenario_name: str, metrics: dict[str, Any]) -> list[dict[str, Any]]:
    payload = {
        "scenario": scenario_name,
        "metrics": metrics,
    }
    return [
        {"role": "system", "content": REFLECTION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "After-action data:\n"
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]
