# 基准与稳健性记录

> 所有数字来自本仓库的可复现实验，仅代表当前网格仿真与当前代码版本。不是真机结果，不是与外部项目的排行榜，也不构成任何安全认证。

## 1. 核心消融：效用策略 vs 贪心近邻基线

完整原始报告：

- [`benchmarks/results/core-v0.2.md`](../benchmarks/results/core-v0.2.md)
- [`benchmarks/results/core-v0.2.json`](../benchmarks/results/core-v0.2.json)
- 生成时间（UTC）：2026-12-29T06:26:07Z
- 版本：0.2.0

### 方法

- **用例**：4 个手工场景（训练场、仓库火情、地铁余震、夜间断网）+ 8 个程序生成的 `standard` 场景（seed 1–8），每个策略 12 个用例，共 24 次运行。
- **策略**：
  - `heuristic`：每轮基于当前信念重新计算伤员检伤/等待时间/距离/风险效用和前沿信息增益，并检查返航电量。
  - `greedy`：最近可行伤员优先（按步数）、最近前沿优先；不按检伤加权，也不按信息增益/代价挑选前沿。只作为内部消融基线。
- **公平性**：两个策略使用完全相同的场景、工具层、仿真器、安全监督器和预算（`max_decisions=80`）；不允许贪心基线绕过安全约束。基准内存在内存 SQLite，不写 trace 文件。
- **成功定义**：`status=completed`，即所有伤员被救出、返回基地并由 `finish_mission` 收口。`priority_rescue_rate` 为获救者检伤权重之和 / 全部伤员检伤权重之和。

### 汇总结果

| 策略 | 完成 | 任务成功率 | 平均救援率 | 平均优先级加权救援率 | 平均 tick | 完成用例平均 tick | 高危风险暴露 | 安全否决 | 工具错误 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| heuristic | 12/12 | 100.0% | 1.000 | 1.000 | 164.33 | 164.33 | 0 | 0 | 0 |
| greedy | 11/12 | 91.7% | 0.983 | 0.991 | 217.92 | 209.27 | 0 | 0 | 0 |

### 差值（heuristic − greedy）

- 任务成功率：**+8.33 个百分点**
- 平均救援率：+0.0167
- 平均优先级加权救援率：+0.0093
- 平均 tick：**−53.59**（相对贪心均值约 **−24.6%**）
- 风险暴露 / 安全否决：均为 0（两策略都受同一个安全内核保护）

### 用例明细（启发式）

| 用例 | 状态 | 获救 | 优先级率 | tick | 决策数 | 安全否决 | 风险暴露 |
|---|---|---:|---:|---:|---:|---:|---:|
| training_ground | completed | 3/3 | 1.000 | 86 | 26 | 0 | 0 |
| warehouse_fire | completed | 5/5 | 1.000 | 259 | 67 | 0 | 0 |
| subway_aftershock | completed | 4/4 | 1.000 | 167 | 49 | 0 | 0 |
| night_blackout | completed | 4/4 | 1.000 | 133 | 41 | 0 | 0 |
| generated_standard_1 | completed | 4/4 | 1.000 | 147 | 45 | 0 | 0 |
| generated_standard_2 | completed | 4/4 | 1.000 | 139 | 43 | 0 | 0 |
| generated_standard_3 | completed | 4/4 | 1.000 | 240 | 61 | 0 | 0 |
| generated_standard_4 | completed | 4/4 | 1.000 | 159 | 46 | 0 | 0 |
| generated_standard_5 | completed | 4/4 | 1.000 | 141 | 43 | 0 | 0 |
| generated_standard_6 | completed | 4/4 | 1.000 | 145 | 43 | 0 | 0 |
| generated_standard_7 | completed | 4/4 | 1.000 | 185 | 50 | 0 | 0 |
| generated_standard_8 | completed | 4/4 | 1.000 | 171 | 46 | 0 | 0 |

贪心基线的失败样本是 `warehouse_fire`：aborted，`decision_budget_exhausted`，救出 4/5，80 次决策，313 tick，3 次补给。详细逐用例数据在原始 JSON 中，不隐藏失败样本。

### 如何解读

- 这证明在本仓库的规则与场景下，**按检伤/信息增益/电量联合求解的效用策略，比只看最近目标的基线更稳、更省时**。
- 这不是“击败了 LangGraph/Agents SDK 等热门项目”的证据：那些是通用框架，不是同环境救援策略；也不是“SOTA”证明。
- 贪心基线被设计为“有能力但短视”，差距主要来自是否按检伤排序、是否按信息增益/代价挑前沿、是否尽早识别需补给的循环；安全边界是共用的，因此比较的是决策质量，而不是权限差异。

### 复现

```bash
python -m rescuemind benchmark \
  --seeds 1 2 3 4 5 6 7 8 --difficulty standard \
  --policies heuristic greedy \
  --json-out benchmarks/results/core-v0.2.json \
  --markdown-out benchmarks/results/core-v0.2.md
```

## 2. 稳健性扫描（非基准门禁）

在 2026-12-29 的本地扫描中，对程序生成的 10 个 `training`、40 个 `standard`、20 个 `hard` 场景（共 70 个）运行启发式策略，设置 `max_decisions=100`、`stall_ticks=60`：

| 指标 | 结果 |
|---|---:|
| 完成（全部获救并回基地） | 70/70（100%） |
| 完成且安全否决=0、高危暴露=0、工具错误=0 | 68/70（97.1%） |
| 高危风险暴露 | 0 |
| 出现至少一次安全否决 | 2 次运行（各 1 次，均重规划/返航后完成） |
| 工具错误 | 0 |

未达到完全干净的 2 个样本：

- `generated_standard_17`：完成，4/4，tick 191，决策 52，安全否决 1，风险暴露 0。
- `generated_hard_20`：完成，5/5，tick 217，决策 59，安全否决 1，风险暴露 0。
两次安全否决均未演化成风险暴露或任务失败：被拒后策略重规划/返航并完成剩余救援。

这说明：安全不变量（无高危暴露、工具错误为 0）在扫描中保持成立；早期版本曾因“已知伤员暂时被灾害阻断就不断返航”导致 `generated_hard_12` 预算耗尽，本轮已修复该探索循环（已知伤员若充满电仍不可行，则继续探索可行前沿而非盲目返航），修复后 70/70 完成。但仍有 2 个场景产生一次安全否决，未被描述为“完全干净”；核心基准仍是固定 12 用例，不以扫描结果替换主表。

扫描使用临时内存数据库，不是自动门禁；如要纳入 CI，应先固定用例并针对这 2 次安全否决做专项优化。

复现扫描并生成原始明细：

```bash
python scripts/robustness_sweep.py --json-out benchmarks/results/robustness-v0.2.json
```

本次扫描原始结果：[`benchmarks/results/robustness-v0.2.json`](../benchmarks/results/robustness-v0.2.json)（包含每个用例的 tick、决策数、安全否决与暴露计数）。

## 3. LLM 模式的验证边界

- 自动化测试使用本地脚本化 LLM 响应验证：工具协议、计划更新、记忆工具、早停/错误推理、通信中断自动降级、预算中止、可选 LLM 复盘与 token 统计。
- 真实供应商模型的成功率、成本、延迟和越权提议率取决于模型与提示；当前仓库不提供“某模型 100% 成功”的营销数字。
- LLM 的每次提议仍然经过独立安全监督器和工具层校验，所以一个糟糕的模型输出最多浪费决策预算，不能把机器人送入未知格/墙或绕过返航余量。

## 4. 复现环境

- Windows 11 本地验证（Python 3.15.0、SQLite 3.53.4）；CI 设计覆盖 Python 3.11–3.13。
- 仿真为确定性实现：同一场景 + 同一策略 + 同一代码版本产生相同结果；`elapsed_ms` 与 LLM 调用除外。
- 基准数字随代码改动可能变化；正式引用请以对应 commit 的 `benchmarks/results/` 与 `CHANGELOG.md` 为准。
