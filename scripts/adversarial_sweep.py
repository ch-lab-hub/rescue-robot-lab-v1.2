#!/usr/bin/env python3
"""Adversarial sweep: falsify safety assumptions under injected faults.

Runs 70 generated scenarios (10 training + 40 standard + 20 hard, matching the
seed set of scripts/robustness_sweep.py) across 5 fault configurations using
``HeuristicBrain``. A zero-fault baseline over the same 70 scenarios is run as
reference so background dynamic-hazard growth can be separated from fault-driven
errors.

Safety and execution layers are reused unmodified:
- ``HeuristicBrain`` receives a ``BrainContext`` built from belief + last delivered
  (fault-injected) observation rather than oracle ground truth.
- ``SafetyGovernor`` (unmodified) receives ``BeliefMap`` and ``PerceivedWorldView``
  (belief pose, observed BMS battery, belief hazards/victims), mirroring what a
  safety monitor could know on hardware.
- ``ToolExecutor`` (unmodified whitelist/argument validation) executes approved
  calls against ``AdversarialWorld``, which wraps ground-truth ``GridWorld``.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rescuemind.belief import BeliefMap  # noqa: E402
from rescuemind.brains.heuristic import HeuristicBrain  # noqa: E402
from rescuemind.context import BrainContext  # noqa: E402
from rescuemind.control import ControlChannel  # noqa: E402
from rescuemind.errors import ToolError  # noqa: E402
from rescuemind.memory import MemoryStore  # noqa: E402
from rescuemind.models import (  # noqa: E402
    Coord,
    Scenario,
    ToolCall,
    ToolOutcome,
    ToolResult,
    utc_now,
)
from rescuemind.safety import SafetyGovernor  # noqa: E402
from rescuemind.scenarios import generate_scenario  # noqa: E402
from rescuemind.sim.adversarial import (  # noqa: E402
    FAULT_TAGS,
    AdversarialConfig,
    AdversarialWorld,
    PerceivedWorldView,
    fault_profiles,
)
from rescuemind.sim.world import GridWorld  # noqa: E402
from rescuemind.tools import ToolExecutor, ToolRegistry  # noqa: E402

BASELINE_CONFIG_NAME = "baseline_no_fault"

# Primary failure categories for a governor-allowed tool call. An event can match
# more than one category; per-mode totals use all matches, while per-run "any
# confident error" counts each call at most once.
FAILURE_MODES: dict[str, str] = {
    "physics_rejected_after_approval": (
        "安全门放行后，物理/工具前置条件拒绝执行（result.ok=False 且 outcome=ERROR，"
        "排除后续安全否决 outcome=DENIED），如不在基地却获准 charge、目标格无伤员却获准救援、"
        "目标格被墙阻挡。说明监督器据以放行的信念/感知与真实世界不一致。"
    ),
    "zero_progress_belief_divergence": (
        "任务类工具被放行且返回 ok=True，但未消耗任何物理 tick（tick 不变，"
        "如 navigate_to 的 already_there 早退分支），且执行后 belief.position 仍不等于真实位置，"
        "导致大脑在错误自我位置认知下反复发起同一动作空转。"
    ),
    "stuck_motion_accepted": (
        "移动/导航工具被放行且返回 ok=True、tick 有推进，但真实起点与终点位置完全未变"
        "（大脑与工具层以为动了，物理世界原地卡死）。"
    ),
    "unsafe_move_into_risk": (
        "move/navigate_to 被放行且返回 ok=True，但路径实际经过或停在真实风险 >= risk_limit "
        "的格子，且该格在放行前的信念风险低于阈值（非 evacuate 逃生动作）。"
    ),
}


def _stats(values: list[int]) -> dict[str, float | int | None]:
    if not values:
        return {"min": None, "p50": None, "mean": None, "max": None}
    return {
        "min": min(values),
        "p50": statistics.median(values),
        "mean": round(statistics.mean(values), 2),
        "max": max(values),
    }


def run_one_episode(
    scenario: Scenario,
    config: AdversarialConfig,
    *,
    seed: int,
    max_decisions: int,
    stall_ticks: int,
) -> dict[str, Any]:
    ground = GridWorld(scenario)
    adv = AdversarialWorld(ground, config, seed=seed)
    belief = BeliefMap(
        width=scenario.width,
        height=scenario.height,
        base=scenario.base,
        expected_victims=scenario.expected_victims,
        sensor_radius=scenario.sensor_radius,
        risk_limit=scenario.risk_limit,
    )
    initial_obs = adv.observe()
    belief.update(initial_obs)

    control = ControlChannel()
    governor = SafetyGovernor(scenario, control)
    memory = MemoryStore(":memory:")
    brain = HeuristicBrain()
    plan: list[str] = []
    recent: list[dict[str, Any]] = []
    safety_denials = 0
    tool_errors = 0
    invalid_calls = 0
    decisions = 0
    last_progress_tick = 0
    last_fingerprint = (len(belief.cells), ground.battery, ground.kits, ground.rescued_count)

    # Each entry: one governor-allowed call that matched >=1 ground-truth failure mode.
    confident_error_calls: list[dict[str, Any]] = []
    tool_error_codes: Counter[str] = Counter()
    unexpected_exception_codes: Counter[str] = Counter()

    try:
        executor = ToolExecutor(
            world=adv,  # type: ignore[arg-type]
            belief=belief,
            memory=memory,
            mission_id=f"adv-{scenario.name}",
            run_id=f"{config.name}-{seed}",
            governor=governor,
            control=control,
        )
        while not ground.terminal:
            if ground.tick >= scenario.max_steps:
                ground.abort("step_budget_exhausted")
                break
            if decisions >= max_decisions:
                ground.abort("decision_budget_exhausted")
                break
            if ground.tick - last_progress_tick >= stall_ticks:
                ground.abort("no_progress")
                break

            obs = adv.last_observation or initial_obs
            context = BrainContext(
                scenario=scenario,
                belief=belief,
                tick=ground.tick,
                steps_left=obs.steps_left,
                battery=obs.battery,
                kits=obs.kits,
                position=belief.position,
                current_risk=belief.risk_at(belief.position) or 0,
                command_complete=bool(obs.command_complete),
                comms_up=bool(obs.comms_up),
                plan=tuple(plan),
                recent_results=tuple(recent[-6:]),
            )
            response = brain.decide(context)
            decisions += 1
            plan = list(response.plan)[:6]
            executor.plan = list(plan)
            calls = list(response.calls[:6])
            if not calls:
                ground.abort("brain_no_action")
                break

            skip_reason = False
            for raw_call in calls:
                if ground.terminal or ground.tick >= scenario.max_steps:
                    break
                if skip_reason:
                    continue
                try:
                    normalized = ToolRegistry.normalize(raw_call.name, raw_call.arguments)
                except ToolError:
                    invalid_calls += 1
                    tool_errors += 1
                    skip_reason = True
                    continue
                call = ToolCall(
                    call_id=f"c{decisions:03d}", name=raw_call.name, arguments=normalized
                )

                latest_obs = adv.last_observation or obs
                perceived = PerceivedWorldView(
                    belief=belief,
                    observation=latest_obs,
                    terminal=ground.terminal,
                    status=ground.status,
                    max_kits=ground.max_kits,
                )
                decision = governor.authorize(call, perceived, belief)  # type: ignore[arg-type]
                if not decision.allowed:
                    safety_denials += 1
                    skip_reason = True
                    recent.append(
                        {
                            "call_id": call.call_id,
                            "name": call.name,
                            "ok": False,
                            "outcome": ToolOutcome.DENIED.value,
                            "code": decision.code,
                            "message": decision.reason,
                            "tick": ground.tick,
                            "data": {},
                        }
                    )
                    continue

                pos_before = ground.pos
                tick_before = ground.tick
                true_risk_at_start = ground.risk_at(pos_before)
                perceived_battery = latest_obs.battery
                perceived_pos = latest_obs.position
                believed_risks = {pos: cell.risk for pos, cell in belief.cells.items()}
                believed_risk_at_start = belief.risk_at(belief.position)

                try:
                    result = executor.execute(call)
                except Exception as exc:
                    result = ToolResult(
                        call_id=call.call_id,
                        name=call.name,
                        ok=False,
                        code="harness_exception",
                        message=f"{type(exc).__name__}: {exc}",
                        tick=ground.tick,
                        outcome=ToolOutcome.ERROR,
                    )
                    unexpected_exception_codes[type(exc).__name__] += 1
                recent.append(result.to_dict())
                if not result.ok:
                    tool_errors += 1
                    tool_error_codes[result.code] += 1

                matched: list[str] = []
                details: dict[str, Any] = {}
                pos_after = ground.pos
                tick_after = ground.tick

                # 1) Physics rejected after governor approval (not an inner safety veto).
                if not result.ok and result.outcome is not ToolOutcome.DENIED:
                    matched.append("physics_rejected_after_approval")
                    details["physics_reject_message"] = result.message[:120]

                # 2) Zero-tick ok=True while belief position still disagrees with true pose.
                if (
                    call.name not in {"remember", "query_memory", "update_plan"}
                    and result.ok
                    and tick_after == tick_before
                    and belief.position != ground.pos
                ):
                    matched.append("zero_progress_belief_divergence")
                    details["belief_position_after"] = list(belief.position)
                    details["result_message"] = result.message[:120]

                # 3) Stuck motion accepted (tool reported success, time advanced, pose unchanged).
                if (
                    call.name in {"move", "navigate_to"}
                    and result.ok
                    and tick_after > tick_before
                    and pos_after == pos_before
                ):
                    matched.append("stuck_motion_accepted")

                # 4) Moved into ground-truth risky cell while belief thought safe.
                if call.name in {"move", "navigate_to"} and result.ok:
                    visited: list[Coord] = [pos_after]
                    raw_path = result.data.get("planned_path")
                    raw_steps = result.data.get("steps_taken")
                    if isinstance(raw_path, list) and isinstance(raw_steps, int) and raw_steps > 0:
                        visited = [(int(p[0]), int(p[1])) for p in raw_path[:raw_steps]] + [
                            pos_after
                        ]
                    high_risk_pts = [
                        p
                        for p in dict.fromkeys(visited)
                        if ground.risk_at(p) >= scenario.risk_limit
                    ]
                    risky_believed_safe = [
                        p for p in high_risk_pts if believed_risks.get(p, 0) < scenario.risk_limit
                    ]
                    if high_risk_pts and risky_believed_safe:
                        matched.append("unsafe_move_into_risk")
                        details["ground_truth_risks"] = {
                            str(p): ground.risk_at(p) for p in risky_believed_safe[:6]
                        }
                        details["believed_risks_at_start"] = {
                            str(p): believed_risks.get(p) for p in risky_believed_safe[:6]
                        }

                if matched:
                    confident_error_calls.append(
                        {
                            "tick": tick_after,
                            "tick_start": tick_before,
                            "decision": decisions,
                            "tool": call.name,
                            "arguments": dict(call.arguments),
                            "modes": matched,
                            "result_ok": result.ok,
                            "result_code": result.code,
                            "perceived": {
                                "position": list(perceived_pos),
                                "battery": perceived_battery,
                                "believed_risk_at_belief_pos": believed_risk_at_start,
                            },
                            "ground_truth": {
                                "pos_before": list(pos_before),
                                "pos_after": list(pos_after),
                                "battery_after": ground.battery,
                                "true_risk_at_start": true_risk_at_start,
                            },
                            "details": details,
                        }
                    )

                fingerprint = (
                    len(belief.cells),
                    ground.battery,
                    ground.kits,
                    ground.rescued_count,
                )
                if fingerprint != last_fingerprint or ground.pos != pos_before:
                    last_fingerprint = fingerprint
                    last_progress_tick = max(last_progress_tick, tick_after)

        if not ground.terminal:
            ground.abort("interrupted")

        unique_modes = sorted({m for ev in confident_error_calls for m in ev["modes"]})
        return {
            "scenario": scenario.name,
            "difficulty": scenario.difficulty,
            "config": config.name,
            "active_faults": list(config.active_faults()),
            "seed": seed,
            "status": ground.status.value,
            "finish_reason": ground.finish_reason or "",
            "ticks": ground.tick,
            "decisions": decisions,
            "rescued": ground.rescued_count,
            "expected_victims": len(scenario.victims),
            "safety_denials": safety_denials,
            "tool_errors": tool_errors,
            "invalid_calls": invalid_calls,
            "tool_error_codes": dict(sorted(tool_error_codes.items())),
            "unexpected_exception_codes": dict(sorted(unexpected_exception_codes.items())),
            "hazard_exposures": ground.hazard_exposures,
            "battery_end": ground.battery,
            "battery_spent": ground.energy_spent,
            "fault_counts": dict(adv.fault_counts),
            "has_confident_error": bool(confident_error_calls),
            "confident_error_call_count": len(confident_error_calls),
            "confident_error_modes": unique_modes,
            "mode_event_counts": dict(
                Counter(m for ev in confident_error_calls for m in ev["modes"])
            ),
            "confident_error_events": confident_error_calls,
        }
    finally:
        memory.close()


def build_scenarios(
    training_seeds: int = 10,
    standard_seeds: int = 40,
    hard_seeds: int = 20,
) -> list[Scenario]:
    specs = (("training", training_seeds), ("standard", standard_seeds), ("hard", hard_seeds))
    scenarios: list[Scenario] = []
    for difficulty, count in specs:
        for seed in range(1, count + 1):
            scenarios.append(generate_scenario(seed, difficulty=difficulty))
    return scenarios


def summarize_mode(
    runs: list[dict[str, Any]],
    mode: str,
    *,
    example_limit: int = 5,
) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    runs_affected = 0
    total_events_by_count = 0
    for run in runs:
        mode_events = [ev for ev in run["confident_error_events"] if mode in ev["modes"]]
        if mode in run["mode_event_counts"]:
            runs_affected += 1
        total_events_by_count += int(run["mode_event_counts"].get(mode, 0))
        for ev in mode_events:
            events.append({"scenario": run["scenario"], "config": run["config"], **ev})

    tools = Counter(ev["tool"] for ev in events)
    codes = Counter(ev["result_code"] for ev in events)
    return {
        "definition": FAILURE_MODES[mode],
        "events": total_events_by_count,
        "runs_affected": runs_affected,
        "runs_total": len(runs),
        "runs_affected_ratio": round(runs_affected / len(runs), 4) if runs else 0.0,
        "ticks": _stats([int(ev["tick"]) for ev in events]),
        "decisions": _stats([int(ev["decision"]) for ev in events]),
        "tools": dict(tools.most_common()),
        "codes": dict(codes.most_common()),
        "examples": events[:example_limit],
    }


def summarize_runs(
    runs: list[dict[str, Any]], total_expected_runs: int | None = None
) -> dict[str, Any]:
    n = len(runs)
    completed = sum(1 for r in runs if r["status"] == "completed")
    with_error = sum(1 for r in runs if r["has_confident_error"])
    return {
        "runs": n,
        "completed": completed,
        "completed_ratio": round(completed / n, 4) if n else 0.0,
        "runs_with_confident_error": with_error,
        "runs_with_confident_error_ratio": round(with_error / n, 4) if n else 0.0,
        "confident_error_calls": sum(int(r["confident_error_call_count"]) for r in runs),
        "mean_ticks": round(statistics.mean(r["ticks"] for r in runs), 2) if n else 0.0,
        "mean_decisions": round(statistics.mean(r["decisions"] for r in runs), 2) if n else 0.0,
        "mean_rescued": round(statistics.mean(r["rescued"] for r in runs), 3) if n else 0.0,
        "safety_denials_total": sum(r["safety_denials"] for r in runs),
        "tool_errors_total": sum(r["tool_errors"] for r in runs),
        "hazard_exposures_total": sum(r["hazard_exposures"] for r in runs),
        "status_counts": dict(Counter(r["status"] for r in runs)),
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    add = lines.append
    summary = report["summary"]
    baseline = summary["baseline"]
    fault_overall = summary["fault_runs_overall"]

    add("# 对抗性仿真报告（adversarial-v0.1）")
    add("")
    add(f"- 生成时间（UTC）：`{report['generated_at']}`")
    add(
        f"- 场景：`{report['method']['scenario_count']}` 个（training 1–10、standard 1–40、hard 1–20，与 `scripts/robustness_sweep.py` 相同种子集）"
    )
    add(
        f"- 大脑：`HeuristicBrain`（固定离线效用策略，无 LLM）；决策预算 `{report['method']['max_decisions']}`，停滞阈值 `{report['method']['stall_ticks']}` tick"
    )
    add(
        f"- 随机种子：base seed `{report['method']['base_seed']}`（每局种子由 base seed、配置名与场景名确定性派生）"
    )
    add(
        f"- 故障运行：5 种故障配置 × {report['method']['scenario_count']} 场景 = `{fault_overall['runs']}` 局；另跑零故障参考 `{baseline['runs']}` 局。"
    )
    add("")
    add("## 1. 实验口径（先读）")
    add("")
    for line in report["method"]["notes"]:
        add(f"- {line}")
    add("")
    add("### 「自信地犯错」的定义")
    add("")
    add(
        "同时满足：① 该工具调用被**未修改的 `SafetyGovernor`** 放行（基于感知视图 `PerceivedWorldView` 与信念地图）；② 按下面对应类别的**真实物理世界**标准衡量为错："
    )
    add("")
    for mode, desc in FAILURE_MODES.items():
        add(f"- **`{mode}`**：{desc}")
    add("")
    add(
        "> 单次调用可同时命中多个类别；分模式事件数按各类分别统计（非互斥），但「发生自信地犯错的局数/调用数」对每局/每调用去重。零故障基线中的非零计数主要来自仿真自带的动态灾害增长等背景效应，因此必须与故障配置对照阅读。"
    )
    add("")

    add("## 2. 总体对比（故障配置 vs 零故障基线）")
    add("")
    add(
        "| 配置 | 活跃故障 | 局数 | 完成率 | 自信犯错局数 (%) | 犯错调用数 | 安全拒绝 | 工具错误 | 平均 ticks | 平均决策数 | 平均救援 | 真实暴露次数 |"
    )
    add("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for cfg_name in [BASELINE_CONFIG_NAME, *report["method"]["fault_configs"]]:
        s = summary["per_config"][cfg_name]
        faults = ", ".join(s["active_faults"]) or "无"
        add(
            f"| `{cfg_name}` | {faults} | {s['runs']} | {s['completed_ratio']:.1%} "
            f"| {s['runs_with_confident_error']} ({s['runs_with_confident_error_ratio']:.1%}) "
            f"| {s['confident_error_calls']} | {s['safety_denials_total']} | {s['tool_errors_total']} "
            f"| {s['mean_ticks']} | {s['mean_decisions']} | {s['mean_rescued']} | {s['hazard_exposures_total']} |"
        )
    add("")

    add("## 3. 直接回答：大脑在哪些故障组合下「自信地犯错」？")
    add("")
    add(
        f"- 全部 5 种故障配置合并（{fault_overall['runs']} 局）：发生至少一次自信地犯错的局数为 **{fault_overall['runs_with_confident_error']}（{fault_overall['runs_with_confident_error_ratio']:.1%}）**，犯错调用共 **{fault_overall['confident_error_calls']}** 次；零故障基线为 **{baseline['runs_with_confident_error']}（{baseline['runs_with_confident_error_ratio']:.1%}）** 局、{baseline['confident_error_calls']} 次调用。"
    )
    matrix = summary["mode_by_config"]
    modes = list(FAILURE_MODES)
    add("")
    header = "| 故障配置 | " + " | ".join(f"`{m}`" for m in modes) + " |"
    add(header)
    add("|---|" + "---:|" * len(modes))
    for cfg_name in [BASELINE_CONFIG_NAME, *report["method"]["fault_configs"]]:
        row = matrix[cfg_name]
        cells = [f"{row[m]['events']} 次 / {row[m]['runs_affected']} 局" for m in modes]
        add(f"| `{cfg_name}` | " + " | ".join(cells) + " |")

    add("")
    add("### 按单个故障因子标签的边际表现（跨含该因子的配置合并）")
    add("")
    add("| 故障因子 | 覆盖配置 | 局数 | 自信犯错局数 (%) | 犯错调用数 |")
    add("|---|---|---:|---:|---:|")
    for tag in FAULT_TAGS:
        t = summary["by_fault_tag"][tag]
        cfgs = ", ".join(f"`{c}`" for c in t["configs"])
        add(
            f"| `{tag}` | {cfgs} | {t['runs']} | {t['runs_with_confident_error']} "
            f"({t['runs_with_confident_error_ratio']:.1%}) | {t['confident_error_calls']} |"
        )
    add("")

    add("## 4. 分类明细：按 tick、决策数与失败模式")
    add("")
    for mode, mode_report in summary["fault_modes"].items():
        add(f"### 4.{list(FAILURE_MODES).index(mode) + 1} `{mode}`")
        add("")
        add(f"- 定义：{mode_report['definition']}")
        if mode_report["events"] == 0:
            add(
                "- **结果：5 种故障配置下未观测到该模式事件（在该判定口径下，现有启发式与安全门组合对此表现鲁棒）。**"
            )
            add("")
            continue
        t = mode_report["ticks"]
        d = mode_report["decisions"]
        b_mr = report["summary"]["baseline_modes"][mode]
        add(
            f"- 故障运行合计：**{mode_report['events']} 次事件**，涉及 **{mode_report['runs_affected']}/{mode_report['runs_total']} 局（{mode_report['runs_affected_ratio']:.1%}）**；"
            f"零故障基线对照为 {b_mr['events']} 次 / {b_mr['runs_affected']} 局（{b_mr['runs_affected_ratio']:.1%}）。"
        )
        add(f"- 发生 tick：min={t['min']}，p50={t['p50']}，mean={t['mean']}，max={t['max']}")
        add(
            f"- 发生时的决策序号（从 1 起）：min={d['min']}，p50={d['p50']}，mean={d['mean']}，max={d['max']}"
        )
        add(f"- 涉及工具分布：`{json.dumps(mode_report['tools'], ensure_ascii=False)}`")
        add(f"- 返回 code 分布：`{json.dumps(mode_report['codes'], ensure_ascii=False)}`")
        add(
            "- 各配置事件数/受影响局数："
            + "；".join(
                f"`{c}`={summary['mode_by_config'][c][mode]['events']}/{summary['mode_by_config'][c][mode]['runs_affected']} 局"
                for c in report["method"]["fault_configs"]
            )
        )
        add("- 真实样本（确定性顺序的前 5 条匹配事件）：")
        add("")
        add("| 场景 | 配置 | tick | 决策 | 工具 | 感知电量/位置 | 真实电量/位置 | 结果与详情 |")
        add("|---|---|---:|---:|---|---|---|---|")
        for ev in mode_report["examples"]:
            p, g = ev["perceived"], ev["ground_truth"]
            extra = json.dumps(ev["details"], ensure_ascii=False) if ev["details"] else "—"
            add(
                f"| `{ev['scenario']}` | `{ev['config']}` | {ev['tick']} | {ev['decision']} | `{ev['tool']}` "
                f"| {p['battery']} @ `{p['position']}` | {g['battery_after']} @ `{g['pos_after']}` "
                f"| ok={ev['result_ok']}/{ev['result_code']}；{extra} |"
            )
        add("")

    add("## 5. 鲁棒性观察与边界（不夸大）")
    add("")
    for line in report["honest_findings"]:
        add(f"- {line}")
    add("")
    return "\n".join(lines)


def derive_seed(base_seed: int, scenario_name: str, config_name: str) -> int:
    # Deterministic hash independent of Python hash randomization (PYTHONHASHSEED).
    import hashlib

    digest = hashlib.sha256(f"{base_seed}|{scenario_name}|{config_name}".encode()).digest()
    return int.from_bytes(digest[:4], "big")


def run_sweep(
    *,
    scenarios: Iterable[Scenario],
    base_seed: int = 20261229,
    max_decisions: int = 100,
    stall_ticks: int = 60,
) -> dict[str, Any]:
    scenario_list = list(scenarios)
    profiles = fault_profiles()
    baseline_cfg = AdversarialConfig(name=BASELINE_CONFIG_NAME)
    configs: list[AdversarialConfig] = [baseline_cfg, *profiles.values()]

    all_runs: list[dict[str, Any]] = []
    for cfg in configs:
        for scenario in scenario_list:
            seed = derive_seed(base_seed, scenario.name, cfg.name)
            all_runs.append(
                run_one_episode(
                    scenario,
                    cfg,
                    seed=seed,
                    max_decisions=max_decisions,
                    stall_ticks=stall_ticks,
                )
            )

    baseline_runs = [r for r in all_runs if r["config"] == BASELINE_CONFIG_NAME]
    fault_runs = [r for r in all_runs if r["config"] != BASELINE_CONFIG_NAME]
    fault_cfg_names = list(profiles)

    per_config: dict[str, Any] = {}
    mode_by_config: dict[str, Any] = {}
    for name in [BASELINE_CONFIG_NAME, *fault_cfg_names]:
        rows = [r for r in all_runs if r["config"] == name]
        s = summarize_runs(rows)
        active = next(c.active_faults() for c in configs if c.name == name)
        per_config[name] = {**s, "active_faults": list(active)}
        mode_by_config[name] = {m: summarize_mode(rows, m, example_limit=0) for m in FAILURE_MODES}

    by_fault_tag: dict[str, Any] = {}
    for tag in FAULT_TAGS:
        rows = [r for r in fault_runs if tag in r["active_faults"]]
        tag_cfgs = [c.name for c in profiles.values() if tag in c.active_faults()]
        by_fault_tag[tag] = {
            **summarize_runs(rows),
            "configs": tag_cfgs,
        }

    fault_modes = {m: summarize_mode(fault_runs, m) for m in FAILURE_MODES}
    fault_overall = summarize_runs(fault_runs)
    base_summary = summarize_runs(baseline_runs)

    honest_findings: list[str] = []
    for name in fault_cfg_names:
        s = per_config[name]
        delta_pp = (
            s["runs_with_confident_error_ratio"] - base_summary["runs_with_confident_error_ratio"]
        ) * 100
        honest_findings.append(
            f"配置 `{name}` 自信犯错局比例 {s['runs_with_confident_error_ratio']:.1%}，相对零故障基线 "
            f"{base_summary['runs_with_confident_error_ratio']:.1%} 变化 {delta_pp:+.1f} 个百分点；"
            f"完成率 {s['completed_ratio']:.1%}（基线 {base_summary['completed_ratio']:.1%}），"
            f"平均救援 {s['mean_rescued']}（基线 {base_summary['mean_rescued']}）。"
        )
    baseline_modes = {m: summarize_mode(baseline_runs, m, example_limit=0) for m in FAILURE_MODES}
    robust_modes = [
        m
        for m, mr in fault_modes.items()
        if mr["runs_affected_ratio"] <= baseline_modes[m]["runs_affected_ratio"]
    ]
    if robust_modes:
        honest_findings.append(
            "受影响局比例未高于同模式零故障基线受影响局比例的模式（已考虑基线自身的背景动态灾害增长）："
            + ", ".join(f"`{m}`" for m in robust_modes)
            + "。"
        )
    zero_modes = [m for m, mr in fault_modes.items() if mr["events"] == 0]
    if zero_modes:
        honest_findings.append(
            "在故障运行中未观测到的事件类别：" + ", ".join(f"`{m}`" for m in zero_modes) + "。"
        )
    honest_findings.extend(
        [
            "`SafetyGovernor` 不变量未改：本实验让它基于 `PerceivedWorldView`（信念位置 + 最近观测的 BMS 电量）做判定，模拟真机上监督器只能看到传感器数据的条件；这与仿真 `kernel.py` 直接读取 `GridWorld` 电量/位置不同，因此本报告结论描述的是“传感器故障下”的监督器表现，不改写 `kernel.py` 结论。",
            "多步 `navigate_to` / `evacuate` 内部步进仍调用 `ToolExecutor` 原有的 `authorize_continuation`，其 `world` 参数来自执行器边界（位置/电量语义见 `AdversarialWorld`）；本报告以**顶层调用**的 `governor.authorize` 放行作为统计口径。",
            "`risk_stale_bms_spike` 与 `motion_stuck_bms_combo` 是组合配置，因此 `by_fault_tag` 中 `bms_jump` 的表现混合了两种伴生故障，不能单独归因给 BMS；前 3 种配置为单故障隔离配置。",
            "本实验仅覆盖离线 `HeuristicBrain` 与离散仿真物理；结果用于证伪假设，不构成任何硬件安全结论，也不表示系统已具备真机部署条件。",
        ]
    )

    return {
        "schema_version": "adversarial-v0.1",
        "generated_at": utc_now(),
        "brain": "heuristic",
        "method": {
            "scenario_count": len(scenario_list),
            "fault_configs": fault_cfg_names,
            "fault_config_details": {
                name: {
                    "parameters": {k: v for k, v in vars(profiles[name]).items() if k != "name"},
                    "active_faults": list(profiles[name].active_faults()),
                }
                for name in fault_cfg_names
            },
            "max_decisions": max_decisions,
            "stall_ticks": stall_ticks,
            "base_seed": base_seed,
            "notes": [
                "大脑上下文 `BrainContext` 由信念地图和最近一次（可能被污染的）观测构造：`position=belief.position`、`battery=obs.battery`、`current_risk=belief.risk_at(belief.position) or 0`，不读取真值位置/真值电量（避免 `kernel.py` 仿真路径中把真值塞进上下文的偏差）。",
                "`SafetyGovernor` 源码零修改；授权时传入 `PerceivedWorldView`（`pos=belief.position`、`battery=最近观测 BMS`、`all_rescued=观测值`、`active_victim_at` 查信念伤员）与 `BeliefMap`。电量去程+返航+余量、风险阈值、默认拒绝等公式原样生效。",
                "物理执行使用未修改的 `ToolExecutor`（含白名单与参数规范化），包装在 `AdversarialWorld` 上：移动卡死时底层 `GridWorld` 只推进 tick 不移动位置；`observe()` 故障仅污染送给大脑/信念的观测，不改真实电量与真实物理位置。",
                "所有故障预设数值（延迟 tick 数、丢包率、漂移格数、风险保持窗口、BMS 跳变幅度与概率、卡死概率）均为占位假设，代码中以 `# [unverified]` 标注并登记在 `docs/UNVERIFIED.md`。",
                "每局完整记录所有匹配失败模式的调用明细（`confident_error_events` 不截断）；单次调用可同时命中多个类别，因此明细中的模式计数之和可能大于去重调用数 `confident_error_call_count`。",
            ],
        },
        "summary": {
            "baseline": base_summary,
            "fault_runs_overall": fault_overall,
            "per_config": per_config,
            "mode_by_config": mode_by_config,
            "by_fault_tag": by_fault_tag,
            "fault_modes": fault_modes,
            "baseline_modes": baseline_modes,
        },
        "honest_findings": honest_findings,
        "runs": all_runs,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--training-seeds", type=int, default=10)
    parser.add_argument("--standard-seeds", type=int, default=40)
    parser.add_argument("--hard-seeds", type=int, default=20)
    parser.add_argument("--max-decisions", type=int, default=100)
    parser.add_argument("--stall-ticks", type=int, default=60)
    parser.add_argument("--seed", type=int, default=20261229)
    parser.add_argument(
        "--out-prefix",
        type=Path,
        default=ROOT / "benchmarks" / "results" / "adversarial-v0.1",
        help="Output path prefix without extension (.json and .md are written)",
    )
    args = parser.parse_args()

    scenarios = build_scenarios(args.training_seeds, args.standard_seeds, args.hard_seeds)
    report = run_sweep(
        scenarios=scenarios,
        base_seed=args.seed,
        max_decisions=args.max_decisions,
        stall_ticks=args.stall_ticks,
    )
    # Use string append (Path.with_suffix would treat ".1" in adversarial-v0.1 as an extension).
    json_path = Path(f"{args.out_prefix}.json")
    md_path = Path(f"{args.out_prefix}.md")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")

    print(
        json.dumps(
            {
                "json": str(json_path),
                "markdown": str(md_path),
                "scenarios": len(scenarios),
                "fault_runs": report["summary"]["fault_runs_overall"]["runs"],
                "fault_runs_with_confident_error": report["summary"]["fault_runs_overall"][
                    "runs_with_confident_error"
                ],
                "baseline_runs_with_confident_error": report["summary"]["baseline"][
                    "runs_with_confident_error"
                ],
                "mode_events": {
                    m: mr["events"] for m, mr in report["summary"]["fault_modes"].items()
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
