"""Reproducible in-simulation benchmark for decision-policy ablations."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Any

from . import __version__
from .brains import BrainRouter, HeuristicBrain, NearestNeighborBrain
from .config import Settings
from .kernel import MissionRunner
from .memory import MemoryStore
from .models import BrainKind, Scenario, utc_now

POLICY_FACTORIES = {
    "heuristic": lambda: HeuristicBrain(),
    "greedy": lambda: NearestNeighborBrain(),
}


@dataclass(frozen=True)
class BenchmarkCase:
    id: str
    scenario: Scenario
    kind: str


def run_benchmark(
    cases: list[BenchmarkCase],
    settings: Settings,
    *,
    policies: tuple[str, ...] = ("heuristic", "greedy"),
    max_decisions: int | None = None,
) -> dict[str, Any]:
    """Run every policy against the same deterministic scenarios.

    Benchmark memory is in-process only; no production memory database or
    trace files are written.  Safety rules and tools are identical for every
    policy.
    """

    if not cases:
        raise ValueError("benchmark requires at least one case")
    for policy in policies:
        if policy not in POLICY_FACTORIES:
            raise ValueError(f"unknown benchmark policy: {policy}")
    bench_settings = settings.with_overrides(
        memory_path=":memory:",
        brain=BrainKind.HEURISTIC,
        reflect_with_llm=False,
        max_decisions=max_decisions or settings.max_decisions,
    )
    rows: list[dict[str, Any]] = []
    memory = MemoryStore(":memory:")
    try:
        for policy in policies:
            for case in cases:
                factory = POLICY_FACTORIES[policy]
                router = BrainRouter(case.scenario, bench_settings, override=factory())
                runner = MissionRunner(
                    scenario=case.scenario,
                    settings=bench_settings,
                    memory=memory,
                    brain_router=router,
                )
                try:
                    metrics = runner.run()
                    row = {
                        "policy": policy,
                        "case": case.id,
                        "scenario": case.scenario.name,
                        "kind": case.kind,
                        "status": metrics.status,
                        "finish_reason": metrics.finish_reason,
                        "rescued": metrics.rescued,
                        "expected_victims": metrics.expected_victims,
                        "rescue_rate": metrics.rescue_rate,
                        "priority_rescue_rate": metrics.priority_rescue_rate,
                        "ticks": metrics.ticks,
                        "decisions": metrics.decisions,
                        "recharges": metrics.recharges,
                        "hazard_exposures": metrics.hazard_exposures,
                        "safety_denials": metrics.safety_denials,
                        "tool_errors": metrics.tool_errors,
                    }
                except Exception as exc:
                    row = {
                        "policy": policy,
                        "case": case.id,
                        "scenario": case.scenario.name,
                        "kind": case.kind,
                        "status": "error",
                        "finish_reason": type(exc).__name__,
                        "rescued": 0,
                        "expected_victims": case.scenario.expected_victims,
                        "rescue_rate": 0.0,
                        "priority_rescue_rate": 0.0,
                        "ticks": 0,
                        "decisions": 0,
                        "recharges": 0,
                        "hazard_exposures": 0,
                        "safety_denials": 0,
                        "tool_errors": 1,
                    }
                rows.append(row)
    finally:
        memory.close()
    aggregates = {
        policy: _aggregate([row for row in rows if row["policy"] == policy]) for policy in policies
    }
    comparison: dict[str, Any] = {}
    if "heuristic" in policies and "greedy" in policies:
        comparison = _compare(aggregates["heuristic"], aggregates["greedy"])
    return {
        "schema_version": 1,
        "generated_at": utc_now(),
        "rescuemind_version": __version__,
        "method": {
            "simulation_only": True,
            "same_safety_governor": True,
            "same_tools": True,
            "max_decisions": bench_settings.max_decisions,
            "case_count": len(cases),
            "note": "Deterministic in-simulation comparison; not a real-robot or third-party-SOTA claim.",
        },
        "policies": list(policies),
        "aggregates": aggregates,
        "comparison": comparison,
        "cases": rows,
    }


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {}
    completed = [row for row in rows if row["status"] == "completed"]
    return {
        "missions": len(rows),
        "completed_missions": len(completed),
        "mission_success_rate": round(len(completed) / len(rows), 4),
        "mean_rescue_rate": round(statistics.fmean(row["rescue_rate"] for row in rows), 4),
        "mean_priority_rescue_rate": round(
            statistics.fmean(row["priority_rescue_rate"] for row in rows), 4
        ),
        "mean_ticks": round(statistics.fmean(row["ticks"] for row in rows), 2),
        "median_ticks": round(statistics.median(row["ticks"] for row in rows), 2),
        "mean_ticks_on_success": round(statistics.fmean(row["ticks"] for row in completed), 2)
        if completed
        else None,
        "total_rescued": sum(row["rescued"] for row in rows),
        "total_expected": sum(row["expected_victims"] for row in rows),
        "total_hazard_exposures": sum(row["hazard_exposures"] for row in rows),
        "total_safety_denials": sum(row["safety_denials"] for row in rows),
        "total_tool_errors": sum(row["tool_errors"] for row in rows),
    }


def _compare(heuristic: dict[str, Any], greedy: dict[str, Any]) -> dict[str, Any]:
    return {
        "heuristic_minus_greedy": {
            "mission_success_rate": round(
                heuristic["mission_success_rate"] - greedy["mission_success_rate"], 4
            ),
            "mean_rescue_rate": round(
                heuristic["mean_rescue_rate"] - greedy["mean_rescue_rate"], 4
            ),
            "mean_priority_rescue_rate": round(
                heuristic["mean_priority_rescue_rate"] - greedy["mean_priority_rescue_rate"], 4
            ),
            "mean_ticks": round(heuristic["mean_ticks"] - greedy["mean_ticks"], 2),
            "total_safety_denials": heuristic["total_safety_denials"]
            - greedy["total_safety_denials"],
            "total_hazard_exposures": heuristic["total_hazard_exposures"]
            - greedy["total_hazard_exposures"],
        }
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# RescueMind benchmark report")
    lines.append("")
    lines.append(f"- Generated (UTC): {report['generated_at']}")
    lines.append(f"- RescueMind version: {report['rescuemind_version']}")
    lines.append(
        f"- Cases: {report['method']['case_count']} per policy; "
        f"max decisions: {report['method']['max_decisions']}"
    )
    lines.append(
        "- Scope: deterministic in-simulation ablation; identical tools and safety governor "
        "for every policy. Not a real-robot or third-party-SOTA claim."
    )
    lines.append("")
    lines.append("## Aggregate")
    lines.append("")
    lines.append(
        "| Policy | Completed | Mission success | Mean rescue rate | Mean priority rate | "
        "Mean ticks | Mean ticks (completed) | Hazard exposures | Safety denials | Tool errors |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for policy in report["policies"]:
        agg = report["aggregates"][policy]
        lines.append(
            f"| {policy} | {agg['completed_missions']}/{agg['missions']} | "
            f"{agg['mission_success_rate']:.1%} | {agg['mean_rescue_rate']:.3f} | "
            f"{agg['mean_priority_rescue_rate']:.3f} | {agg['mean_ticks']:.2f} | "
            f"{agg['mean_ticks_on_success'] if agg['mean_ticks_on_success'] is not None else 'n/a'} | "
            f"{agg['total_hazard_exposures']} | {agg['total_safety_denials']} | "
            f"{agg['total_tool_errors']} |"
        )
    lines.append("")
    lines.append("## Per case")
    lines.append("")
    lines.append(
        "| Case | Policy | Status | Rescued | Priority rate | Ticks | Decisions | Denials | Exposures |"
    )
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|")
    for row in report["cases"]:
        lines.append(
            f"| {row['case']} | {row['policy']} | {row['status']} | "
            f"{row['rescued']}/{row['expected_victims']} | {row['priority_rescue_rate']:.3f} | "
            f"{row['ticks']} | {row['decisions']} | {row['safety_denials']} | "
            f"{row['hazard_exposures']} |"
        )
    if report.get("comparison"):
        diff = report["comparison"]["heuristic_minus_greedy"]
        lines.append("")
        lines.append("## Heuristic minus greedy")
        lines.append("")
        for key, value in diff.items():
            lines.append(f"- `{key}`: {value:+}")
    lines.append("")
    return "\n".join(lines)
