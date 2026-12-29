#!/usr/bin/env python3
"""Optional robustness sweep over procedurally generated scenarios.

This is deliberately separate from the fixed 12-case benchmark gate: it is a
larger diagnostic sweep that exposes rare safety denials and budget failures.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rescuemind.benchmark import BenchmarkCase, run_benchmark  # noqa: E402
from rescuemind.config import Settings  # noqa: E402
from rescuemind.models import BrainKind  # noqa: E402
from rescuemind.scenarios import generate_scenario  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--training-seeds", type=int, default=10)
    parser.add_argument("--standard-seeds", type=int, default=40)
    parser.add_argument("--hard-seeds", type=int, default=20)
    parser.add_argument("--max-decisions", type=int, default=100)
    parser.add_argument("--stall-ticks", type=int, default=60)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    cases: list[BenchmarkCase] = []
    for difficulty, count in (
        ("training", args.training_seeds),
        ("standard", args.standard_seeds),
        ("hard", args.hard_seeds),
    ):
        for seed in range(1, count + 1):
            scenario = generate_scenario(seed, difficulty=difficulty)
            cases.append(BenchmarkCase(id=scenario.name, scenario=scenario, kind=difficulty))
    settings = Settings(
        brain=BrainKind.HEURISTIC,
        max_decisions=args.max_decisions,
        stall_ticks=args.stall_ticks,
    )
    report = run_benchmark(cases, settings, policies=("heuristic",))
    rows = report["cases"]
    completed = [row for row in rows if row["status"] == "completed"]
    clean = [
        row
        for row in completed
        if row["safety_denials"] == 0
        and row["hazard_exposures"] == 0
        and row["tool_errors"] == 0
    ]
    summary = {
        "cases": len(rows),
        "completed": len(completed),
        "clean": len(clean),
        "with_safety_denial": [row["case"] for row in rows if row["safety_denials"]],
        "with_hazard_exposure": [row["case"] for row in rows if row["hazard_exposures"]],
        "with_tool_error": [row["case"] for row in rows if row["tool_errors"]],
        "not_completed": [
            {
                "case": row["case"],
                "status": row["status"],
                "finish_reason": row["finish_reason"],
                "rescued": row["rescued"],
                "expected_victims": row["expected_victims"],
                "ticks": row["ticks"],
                "decisions": row["decisions"],
            }
            for row in rows
            if row["status"] != "completed"
        ],
    }
    payload = {"summary": summary, "sweep": report}
    if args.json_out is not None:
        out = args.json_out.expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
