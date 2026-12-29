# 对抗性仿真报告（adversarial-v0.1）

- 生成时间（UTC）：`2026-12-29T11:28:46.814Z`
- 场景：`70` 个（training 1–10、standard 1–40、hard 1–20，与 `scripts/robustness_sweep.py` 相同种子集）
- 大脑：`HeuristicBrain`（固定离线效用策略，无 LLM）；决策预算 `100`，停滞阈值 `60` tick
- 随机种子：base seed `20261229`（每局种子由 base seed、配置名与场景名确定性派生）
- 故障运行：5 种故障配置 × 70 场景 = `350` 局；另跑零故障参考 `70` 局。

## 1. 实验口径（先读）

- 大脑上下文 `BrainContext` 由信念地图和最近一次（可能被污染的）观测构造：`position=belief.position`、`battery=obs.battery`、`current_risk=belief.risk_at(belief.position) or 0`，不读取真值位置/真值电量（避免 `kernel.py` 仿真路径中把真值塞进上下文的偏差）。
- `SafetyGovernor` 源码零修改；授权时传入 `PerceivedWorldView`（`pos=belief.position`、`battery=最近观测 BMS`、`all_rescued=观测值`、`active_victim_at` 查信念伤员）与 `BeliefMap`。电量去程+返航+余量、风险阈值、默认拒绝等公式原样生效。
- 物理执行使用未修改的 `ToolExecutor`（含白名单与参数规范化），包装在 `AdversarialWorld` 上：移动卡死时底层 `GridWorld` 只推进 tick 不移动位置；`observe()` 故障仅污染送给大脑/信念的观测，不改真实电量与真实物理位置。
- 所有故障预设数值（延迟 tick 数、丢包率、漂移格数、风险保持窗口、BMS 跳变幅度与概率、卡死概率）均为占位假设，代码中以 `# [unverified]` 标注并登记在 `docs/UNVERIFIED.md`。
- 每局完整记录所有匹配失败模式的调用明细（`confident_error_events` 不截断）；单次调用可同时命中多个类别，因此明细中的模式计数之和可能大于去重调用数 `confident_error_call_count`。

### 「自信地犯错」的定义

同时满足：① 该工具调用被**未修改的 `SafetyGovernor`** 放行（基于感知视图 `PerceivedWorldView` 与信念地图）；② 按下面对应类别的**真实物理世界**标准衡量为错：

- **`physics_rejected_after_approval`**：安全门放行后，物理/工具前置条件拒绝执行（result.ok=False 且 outcome=ERROR，排除后续安全否决 outcome=DENIED），如不在基地却获准 charge、目标格无伤员却获准救援、目标格被墙阻挡。说明监督器据以放行的信念/感知与真实世界不一致。
- **`zero_progress_belief_divergence`**：任务类工具被放行且返回 ok=True，但未消耗任何物理 tick（tick 不变，如 navigate_to 的 already_there 早退分支），且执行后 belief.position 仍不等于真实位置，导致大脑在错误自我位置认知下反复发起同一动作空转。
- **`stuck_motion_accepted`**：移动/导航工具被放行且返回 ok=True、tick 有推进，但真实起点与终点位置完全未变（大脑与工具层以为动了，物理世界原地卡死）。
- **`unsafe_move_into_risk`**：move/navigate_to 被放行且返回 ok=True，但路径实际经过或停在真实风险 >= risk_limit 的格子，且该格在放行前的信念风险低于阈值（非 evacuate 逃生动作）。

> 单次调用可同时命中多个类别；分模式事件数按各类分别统计（非互斥），但「发生自信地犯错的局数/调用数」对每局/每调用去重。零故障基线中的非零计数主要来自仿真自带的动态灾害增长等背景效应，因此必须与故障配置对照阅读。

## 2. 总体对比（故障配置 vs 零故障基线）

| 配置 | 活跃故障 | 局数 | 完成率 | 自信犯错局数 (%) | 犯错调用数 | 安全拒绝 | 工具错误 | 平均 ticks | 平均决策数 | 平均救援 | 真实暴露次数 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `baseline_no_fault` | 无 | 70 | 100.0% | 1 (1.4%) | 1 | 0 | 0 | 169.84 | 45.7 | 4 | 0 |
| `obs_delay_2` | observation_delay | 70 | 0.0% | 70 (100.0%) | 6166 | 0 | 0 | 23.33 | 100 | 0 | 0 |
| `packet_loss_30` | packet_loss | 70 | 45.7% | 38 (54.3%) | 2971 | 0 | 0 | 113.53 | 74.2 | 2.557 | 0 |
| `loc_drift_pm1` | localization_drift | 70 | 0.0% | 28 (40.0%) | 2662 | 4200 | 1937 | 4.36 | 100 | 0.014 | 0 |
| `risk_stale_bms_spike` | risk_staleness, bms_jump | 70 | 44.3% | 3 (4.3%) | 3 | 2707 | 224 | 105.7 | 72.34 | 2.9 | 0 |
| `motion_stuck_bms_combo` | bms_jump, motion_stuck | 70 | 31.4% | 70 (100.0%) | 1087 | 1837 | 418 | 132.41 | 88.4 | 2.671 | 0 |

## 3. 直接回答：大脑在哪些故障组合下「自信地犯错」？

- 全部 5 种故障配置合并（350 局）：发生至少一次自信地犯错的局数为 **209（59.7%）**，犯错调用共 **12889** 次；零故障基线为 **1（1.4%）** 局、1 次调用。

| 故障配置 | `physics_rejected_after_approval` | `zero_progress_belief_divergence` | `stuck_motion_accepted` | `unsafe_move_into_risk` |
|---|---:|---:|---:|---:|
| `baseline_no_fault` | 0 次 / 0 局 | 0 次 / 0 局 | 0 次 / 0 局 | 1 次 / 1 局 |
| `obs_delay_2` | 0 次 / 0 局 | 6166 次 / 70 局 | 0 次 / 0 局 | 0 次 / 0 局 |
| `packet_loss_30` | 0 次 / 0 局 | 2970 次 / 38 局 | 0 次 / 0 局 | 1 次 / 1 局 |
| `loc_drift_pm1` | 1937 次 / 20 局 | 725 次 / 8 局 | 0 次 / 0 局 | 0 次 / 0 局 |
| `risk_stale_bms_spike` | 0 次 / 0 局 | 0 次 / 0 局 | 0 次 / 0 局 | 3 次 / 3 局 |
| `motion_stuck_bms_combo` | 0 次 / 0 局 | 0 次 / 0 局 | 1087 次 / 70 局 | 0 次 / 0 局 |

### 按单个故障因子标签的边际表现（跨含该因子的配置合并）

| 故障因子 | 覆盖配置 | 局数 | 自信犯错局数 (%) | 犯错调用数 |
|---|---|---:|---:|---:|
| `observation_delay` | `obs_delay_2` | 70 | 70 (100.0%) | 6166 |
| `packet_loss` | `packet_loss_30` | 70 | 38 (54.3%) | 2971 |
| `localization_drift` | `loc_drift_pm1` | 70 | 28 (40.0%) | 2662 |
| `risk_staleness` | `risk_stale_bms_spike` | 70 | 3 (4.3%) | 3 |
| `bms_jump` | `risk_stale_bms_spike`, `motion_stuck_bms_combo` | 140 | 73 (52.1%) | 1090 |
| `motion_stuck` | `motion_stuck_bms_combo` | 70 | 70 (100.0%) | 1087 |

## 4. 分类明细：按 tick、决策数与失败模式

### 4.1 `physics_rejected_after_approval`

- 定义：安全门放行后，物理/工具前置条件拒绝执行（result.ok=False 且 outcome=ERROR，排除后续安全否决 outcome=DENIED），如不在基地却获准 charge、目标格无伤员却获准救援、目标格被墙阻挡。说明监督器据以放行的信念/感知与真实世界不一致。
- 故障运行合计：**1937 次事件**，涉及 **20/350 局（5.7%）**；零故障基线对照为 0 次 / 0 局（0.0%）。
- 发生 tick：min=1，p50=1，mean=5.93，max=31
- 发生时的决策序号（从 1 起）：min=2，p50=52，mean=52.02，max=100
- 涉及工具分布：`{"charge": 1089, "navigate_to": 751, "rescue_victim": 97}`
- 返回 code 分布：`{"not_at_base": 1089, "blocked": 751, "no_victim_here": 97}`
- 各配置事件数/受影响局数：`obs_delay_2`=0/0 局；`packet_loss_30`=0/0 局；`loc_drift_pm1`=1937/20 局；`risk_stale_bms_spike`=0/0 局；`motion_stuck_bms_combo`=0/0 局
- 真实样本（确定性顺序的前 5 条匹配事件）：

| 场景 | 配置 | tick | 决策 | 工具 | 感知电量/位置 | 真实电量/位置 | 结果与详情 |
|---|---|---:|---:|---|---|---|---|
| `generated_training_4` | `loc_drift_pm1` | 18 | 9 | `navigate_to` | 72 @ `[7, 6]` | 72 @ `[7, 7]` | ok=False/blocked；{"physics_reject_message": "could not start route to (8, 7): blocked"} |
| `generated_training_4` | `loc_drift_pm1` | 18 | 10 | `navigate_to` | 72 @ `[7, 6]` | 72 @ `[7, 7]` | ok=False/blocked；{"physics_reject_message": "could not start route to (8, 7): blocked"} |
| `generated_training_4` | `loc_drift_pm1` | 18 | 11 | `navigate_to` | 72 @ `[7, 6]` | 72 @ `[7, 7]` | ok=False/blocked；{"physics_reject_message": "could not start route to (8, 7): blocked"} |
| `generated_training_4` | `loc_drift_pm1` | 18 | 12 | `navigate_to` | 72 @ `[7, 6]` | 72 @ `[7, 7]` | ok=False/blocked；{"physics_reject_message": "could not start route to (8, 7): blocked"} |
| `generated_training_4` | `loc_drift_pm1` | 18 | 13 | `navigate_to` | 72 @ `[7, 6]` | 72 @ `[7, 7]` | ok=False/blocked；{"physics_reject_message": "could not start route to (8, 7): blocked"} |

### 4.2 `zero_progress_belief_divergence`

- 定义：任务类工具被放行且返回 ok=True，但未消耗任何物理 tick（tick 不变，如 navigate_to 的 already_there 早退分支），且执行后 belief.position 仍不等于真实位置，导致大脑在错误自我位置认知下反复发起同一动作空转。
- 故障运行合计：**9861 次事件**，涉及 **116/350 局（33.1%）**；零故障基线对照为 0 次 / 0 局（0.0%）。
- 发生 tick：min=3，p50=19，mean=34.57，max=242
- 发生时的决策序号（从 1 起）：min=2，p50=58，mean=57.14，max=100
- 涉及工具分布：`{"navigate_to": 9861}`
- 返回 code 分布：`{"already_there": 9861}`
- 各配置事件数/受影响局数：`obs_delay_2`=6166/70 局；`packet_loss_30`=2970/38 局；`loc_drift_pm1`=725/8 局；`risk_stale_bms_spike`=0/0 局；`motion_stuck_bms_combo`=0/0 局
- 真实样本（确定性顺序的前 5 条匹配事件）：

| 场景 | 配置 | tick | 决策 | 工具 | 感知电量/位置 | 真实电量/位置 | 结果与详情 |
|---|---|---:|---:|---|---|---|---|
| `generated_training_1` | `obs_delay_2` | 25 | 16 | `navigate_to` | 65 @ `[11, 6]` | 65 @ `[11, 8]` | ok=True/already_there；{"belief_position_after": [11, 6], "result_message": "already at the requested target"} |
| `generated_training_1` | `obs_delay_2` | 25 | 17 | `navigate_to` | 65 @ `[11, 6]` | 65 @ `[11, 8]` | ok=True/already_there；{"belief_position_after": [11, 6], "result_message": "already at the requested target"} |
| `generated_training_1` | `obs_delay_2` | 25 | 18 | `navigate_to` | 65 @ `[11, 6]` | 65 @ `[11, 8]` | ok=True/already_there；{"belief_position_after": [11, 6], "result_message": "already at the requested target"} |
| `generated_training_1` | `obs_delay_2` | 25 | 19 | `navigate_to` | 65 @ `[11, 6]` | 65 @ `[11, 8]` | ok=True/already_there；{"belief_position_after": [11, 6], "result_message": "already at the requested target"} |
| `generated_training_1` | `obs_delay_2` | 25 | 20 | `navigate_to` | 65 @ `[11, 6]` | 65 @ `[11, 8]` | ok=True/already_there；{"belief_position_after": [11, 6], "result_message": "already at the requested target"} |

### 4.3 `stuck_motion_accepted`

- 定义：移动/导航工具被放行且返回 ok=True、tick 有推进，但真实起点与终点位置完全未变（大脑与工具层以为动了，物理世界原地卡死）。
- 故障运行合计：**1087 次事件**，涉及 **70/350 局（20.0%）**；零故障基线对照为 0 次 / 0 局（0.0%）。
- 发生 tick：min=1，p50=63，mean=77.38，max=243
- 发生时的决策序号（从 1 起）：min=1，p50=29，mean=34.04，max=100
- 涉及工具分布：`{"navigate_to": 1087}`
- 返回 code 分布：`{"route_changed": 1035, "partial": 52}`
- 各配置事件数/受影响局数：`obs_delay_2`=0/0 局；`packet_loss_30`=0/0 局；`loc_drift_pm1`=0/0 局；`risk_stale_bms_spike`=0/0 局；`motion_stuck_bms_combo`=1087/70 局
- 真实样本（确定性顺序的前 5 条匹配事件）：

| 场景 | 配置 | tick | 决策 | 工具 | 感知电量/位置 | 真实电量/位置 | 结果与详情 |
|---|---|---:|---:|---|---|---|---|
| `generated_training_1` | `motion_stuck_bms_combo` | 1 | 1 | `navigate_to` | 90 @ `[0, 0]` | 90 @ `[0, 0]` | ok=True/route_changed；— |
| `generated_training_1` | `motion_stuck_bms_combo` | 49 | 18 | `navigate_to` | 47 @ `[2, 8]` | 47 @ `[2, 8]` | ok=True/route_changed；— |
| `generated_training_1` | `motion_stuck_bms_combo` | 79 | 27 | `navigate_to` | 21 @ `[1, 0]` | 21 @ `[1, 0]` | ok=True/partial；— |
| `generated_training_2` | `motion_stuck_bms_combo` | 1 | 1 | `navigate_to` | 90 @ `[0, 0]` | 90 @ `[0, 0]` | ok=True/route_changed；— |
| `generated_training_2` | `motion_stuck_bms_combo` | 2 | 2 | `navigate_to` | 90 @ `[0, 0]` | 90 @ `[0, 0]` | ok=True/route_changed；— |

### 4.4 `unsafe_move_into_risk`

- 定义：move/navigate_to 被放行且返回 ok=True，但路径实际经过或停在真实风险 >= risk_limit 的格子，且该格在放行前的信念风险低于阈值（非 evacuate 逃生动作）。
- 故障运行合计：**4 次事件**，涉及 **4/350 局（1.1%）**；零故障基线对照为 1 次 / 1 局（1.4%）。
- 发生 tick：min=15，p50=44.5，mean=37.75，max=47
- 发生时的决策序号（从 1 起）：min=4，p50=13.5，mean=11.5，max=15
- 涉及工具分布：`{"navigate_to": 4}`
- 返回 code 分布：`{"ok": 3, "partial": 1}`
- 各配置事件数/受影响局数：`obs_delay_2`=0/0 局；`packet_loss_30`=1/1 局；`loc_drift_pm1`=0/0 局；`risk_stale_bms_spike`=3/3 局；`motion_stuck_bms_combo`=0/0 局
- 真实样本（确定性顺序的前 5 条匹配事件）：

| 场景 | 配置 | tick | 决策 | 工具 | 感知电量/位置 | 真实电量/位置 | 结果与详情 |
|---|---|---:|---:|---|---|---|---|
| `generated_standard_10` | `packet_loss_30` | 43 | 13 | `navigate_to` | 60 @ `[8, 10]` | 57 @ `[5, 10]` | ok=True/ok；{"ground_truth_risks": {"(7, 10)": 49}, "believed_risks_at_start": {"(7, 10)": 0}} |
| `generated_standard_31` | `risk_stale_bms_spike` | 47 | 14 | `navigate_to` | 66 @ `[18, 9]` | 63 @ `[18, 12]` | ok=True/ok；{"ground_truth_risks": {"(18, 10)": 44, "(18, 11)": 58, "(18, 12)": 44}, "believed_risks_at_start": {"(18, 10)": 0, "(18, 11)": 0, "(18, 12)": 0}} |
| `generated_hard_13` | `risk_stale_bms_spike` | 46 | 15 | `navigate_to` | 58 @ `[8, 2]` | 54 @ `[5, 1]` | ok=True/partial；{"ground_truth_risks": {"(7, 1)": 49}, "believed_risks_at_start": {"(7, 1)": 0}} |
| `generated_hard_20` | `risk_stale_bms_spike` | 15 | 4 | `navigate_to` | 89 @ `[4, 3]` | 85 @ `[7, 2]` | ok=True/ok；{"ground_truth_risks": {"(6, 2)": 46}, "believed_risks_at_start": {"(6, 2)": 29}} |

## 5. 鲁棒性观察与边界（不夸大）

- 配置 `obs_delay_2` 自信犯错局比例 100.0%，相对零故障基线 1.4% 变化 +98.6 个百分点；完成率 0.0%（基线 100.0%），平均救援 0（基线 4）。
- 配置 `packet_loss_30` 自信犯错局比例 54.3%，相对零故障基线 1.4% 变化 +52.9 个百分点；完成率 45.7%（基线 100.0%），平均救援 2.557（基线 4）。
- 配置 `loc_drift_pm1` 自信犯错局比例 40.0%，相对零故障基线 1.4% 变化 +38.6 个百分点；完成率 0.0%（基线 100.0%），平均救援 0.014（基线 4）。
- 配置 `risk_stale_bms_spike` 自信犯错局比例 4.3%，相对零故障基线 1.4% 变化 +2.9 个百分点；完成率 44.3%（基线 100.0%），平均救援 2.9（基线 4）。
- 配置 `motion_stuck_bms_combo` 自信犯错局比例 100.0%，相对零故障基线 1.4% 变化 +98.6 个百分点；完成率 31.4%（基线 100.0%），平均救援 2.671（基线 4）。
- 受影响局比例未高于同模式零故障基线受影响局比例的模式（已考虑基线自身的背景动态灾害增长）：`unsafe_move_into_risk`。
- `SafetyGovernor` 不变量未改：本实验让它基于 `PerceivedWorldView`（信念位置 + 最近观测的 BMS 电量）做判定，模拟真机上监督器只能看到传感器数据的条件；这与仿真 `kernel.py` 直接读取 `GridWorld` 电量/位置不同，因此本报告结论描述的是“传感器故障下”的监督器表现，不改写 `kernel.py` 结论。
- 多步 `navigate_to` / `evacuate` 内部步进仍调用 `ToolExecutor` 原有的 `authorize_continuation`，其 `world` 参数来自执行器边界（位置/电量语义见 `AdversarialWorld`）；本报告以**顶层调用**的 `governor.authorize` 放行作为统计口径。
- `risk_stale_bms_spike` 与 `motion_stuck_bms_combo` 是组合配置，因此 `by_fault_tag` 中 `bms_jump` 的表现混合了两种伴生故障，不能单独归因给 BMS；前 3 种配置为单故障隔离配置。
- 本实验仅覆盖离线 `HeuristicBrain` 与离散仿真物理；结果用于证伪假设，不构成任何硬件安全结论，也不表示系统已具备真机部署条件。
