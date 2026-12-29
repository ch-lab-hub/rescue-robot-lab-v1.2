# RescueMind — 受安全约束的自主救援机器人智能体

**Safety-Governed Autonomous Rescue Robot Agent**

[![CI](https://github.com/ch-lab-hub/rescue-robot-lab-v1.2/actions/workflows/ci.yml/badge.svg)](https://github.com/ch-lab-hub/rescue-robot-lab-v1.2/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Version](https://img.shields.io/badge/version-v1.2-2ea44f)

> **让大脑决定「做什么」，让独立安全监督器决定「绝对不能做什么」。**
> *Let the brain decide what to do; let an independent safety governor decide what it must never do.*

**当前版本 / Release:** v1.2（Python 包版本 `1.2.0`） · **运行环境 / Runtime:** Python 3.11+，零第三方运行时依赖 / zero third-party runtime dependencies · **许可 / License:** MIT

[中文](#中文) | [English](#english)

![RescueMind Mission Control 仪表盘 / dashboard](docs/assets/dashboard.png)

---

## 中文

### 项目定位

**RescueMind 是面向离散网格救援仿真环境的安全可控自主智能体运行时。** 它不再把「智能体」等同于一条写死的状态机，而是提供一条完整的「目标—工具—记忆—反思」闭环：

- **认知自主**：每一步由大脑根据当前观测、信念、预算与工具反馈自主决定调用哪个白名单工具，而不是执行固定的 `if/else` 剧本；
- **安全可控**：所有动作必须经过独立、确定性的安全监督器（`SafetyGovernor`）复核；模型或策略的任何提议都不能绕过地形、风险、返航电量、救援前置条件与操作员控制；
- **可恢复、可审计**：任务状态通过 SQLite 持久化，决策后写入检查点，可中断续跑；全链路写入严格 JSONL trace，配套语义校验器与本地 Mission Control 仪表盘；
- **可复现评测**：同一场景、同一工具、同一安全约束下，提供可重复运行的基准与稳健性扫描。

**适用对象**：救援机器人/应急智能体方向的研究者与工程师、LLM Agent 安全架构学习者、高校课程设计与毕业设计、需要可审计 Agent 运行时的团队。

**明确边界**：当前版本运行在**离散网格仿真**中，不是真机系统，也不宣称获得消防、医疗或工业安全认证。原 C99 规则工程保留在 `rescue_agent/` 与 `rescue_baseline/`，定位为**历史规则基线**，由 `rescuemind` Python 运行时承担主产品职责。详见 [docs/AUDIT.md](docs/AUDIT.md) 与 [docs/ROBOT_INTEGRATION.md](docs/ROBOT_INTEGRATION.md)。

### 核心能力

| 能力 | 说明 | 关键实现 |
|---|---|---|
| 目标驱动的智能体闭环 | `MissionRunner` 执行 `observe → believe → deliberate → authorize → execute → feedback` 循环，支持决策/步数/无进展预算 | `rescuemind/kernel.py`、`context.py` |
| 双引擎决策与自动降级 | 可选 OpenAI 兼容的 `LLMBrain` 工具调用；离线时使用确定性的 `HeuristicBrain` 效用策略；`BrainRouter` 在未配置、通信中断、超时/限流时自动降级 | `rescuemind/brains/`、`llm.py` |
| 类型化白名单工具 | 仅 10 个工具：`navigate_to`、`move`、`rescue_victim`、`charge`、`evacuate`、`wait`、`update_plan`、`remember`、`query_memory`、`finish_mission`；JSON 参数校验，拒绝任意代码/shell/串口命令 | `rescuemind/tools.py` |
| 独立安全监督器 | 默认拒绝；逐次复核未知格/障碍/越界、风险阈值、任务与返航电量余量、救援前置条件、完成条件与操作员急停/暂停/停止；返回可核验的 `safety_certificate` | `rescuemind/safety.py` |
| 持久记忆与检查点恢复 | SQLite WAL 存储 missions / episodes / reflections / checkpoints；FTS5 检索（不可用时回退 LIKE）；每次决策后保存检查点，支持 `resume` | `rescuemind/memory.py`、`kernel.py` |
| 可观测、可审计、可回放 | JSONL trace 记录大脑决策、工具请求、安全裁决、工具结果、世界事件、检查点与复盘；`verify-trace` 做语义闭环校验 | `rescuemind/tracing.py` |
| Mission Control 仪表盘 | 本地 Canvas 战争迷雾地图、计划、思考、遥测、事件流、复盘、历史与暂停/继续/急停；仅监听本机并校验 Host | `rescuemind/server.py`、`webui/` |
| 可复现基准 | 固定场景消融对比（效用策略 vs 内部贪心基线），公开原始 JSON/Markdown 结果；70 场景稳健性扫描 | `benchmarks/`、`scripts/robustness_sweep.py` |
| 工程质量 | Python 3.11–3.13 CI、pytest 测试、分支覆盖率、Ruff、mypy、Docker/compose、pre-commit、Dependabot、Issue/PR 模板 | `.github/`、`pyproject.toml`、`Dockerfile` |

**智能体闭环：**

```text
局部观测 → 信念地图 → 大脑决策 → 类型化工具提议 → 独立安全监督器
    ▲                                                    │ 放行 / 否决
    └──── 世界演化 ← 工具执行 ← 结果与拒绝反馈 ← trace 记录
```

### 适用场景

1. **救援机器人 / 应急智能体仿真研究**：在可控、可复现的网格环境中验证探索、检伤排序、风险规避、返航补给与完成条件。
2. **LLM Agent 安全架构参考**：研究「大脑—工具白名单—独立安全否决—审计 trace」的分层设计，观察模型提议如何被确定性内核约束。
3. **高校教学与毕业设计**：覆盖 A* 路径规划、信念地图、分区检伤优先级、Agent 循环、SQLite 记忆、测试与 CI 的完整工程样本。
4. **企业内部 Agent 原型与评测基线**：作为可运行的离线参考实现，用于验证工具契约、预算控制、检查点恢复与审计日志设计。
5. **基准与回归测试**：用固定场景和固定随机种子复现策略差异，检查改动是否引入安全回退。

**不适合的场景**：真实火灾/地震现场的无人救援控制、需要硬件安全认证的医疗/工业设备、无人值守的公网服务。当前仅有只读回放适配器与未真机实测的只读 ROS 2 健康适配器，没有真机执行驱动，仪表盘也没有身份认证，默认只监听本机。

### 与第一版（v1.0）的主要区别

第一版（commit `e0d60d7`）是**C99 规则驱动的仿真脚本 + Darknet YOLOv3-tiny 视觉演示 + Web 回放页面**；v1.2 没有在旧状态机上继续叠 `if/else`，而是新增 `rescuemind` Python 运行时并重写顶层产品定位。旧 C 工程与基线快照仍保留用于对照和复现。

| 对比维度 | 第一版 v1.0 | 当前版本 v1.2 |
|---|---|---|
| 定位与主运行时 | C99 规则仿真器；智能体叙事主要靠状态机与预设演示 | 新增 Python 3.11+ 的 `rescuemind` 智能体运行时；C 工程冻结为历史规则基线 |
| 决策方式 | 固定 FSM 状态转移；`autonomy 2/3` 只有常量，没有真正实现 | 目标驱动：LLM 工具调用或离线效用策略每轮重新求解；策略可替换，失败自动降级 |
| 目标与完成判定 | 自检只检查回合数与状态枚举，救出 1 人且电量耗尽仍打印 `SELFTEST PASS` | 目标、预计人数、预算显式；完成必须满足全部伤员获救 + 返回基地 + 安全监督器放行，终局原因由环境给出 |
| 工具与权限 | 函数直接调用，没有统一 schema 与统一执行网关 | 10 个白名单工具、JSON 参数校验、单一执行网关、每步复核；不接受任意代码或命令 |
| 安全机制 | 规则散落在主循环各分支；低电量返航未按真实回程代价计算，分支间状态不一致 | 独立 `SafetyGovernor` 默认拒绝；逐次重算地形/风险/电量余量/救援前置条件；提供 `safety_certificate` 与操作员控制锁存 |
| 环境反馈与信念 | 观测、地图标记与救援生命周期分散，隐藏伤员可能被漏算 | `BeliefMap` 只由结构化观测更新；未知格不可通行，风险读数保留到再次观测；LLM 只能看到信念地图而非真实世界 |
| 记忆与反思 | 仅进程内地图数组，无跨任务记忆、无复盘 | SQLite WAL 记忆（情景/反思，FTS5/LIKE 检索）+ 每次结束生成证据化复盘 |
| 中断恢复 | 无检查点，进程中断即从头开始 | 每个决策后保存检查点；预算/中断中止后可 `resume`，trace 以 `mission_resumed` 开始 |
| 可观测性与校验 | 日志校验主要是括号/字段/seq 的表面检查 | 严格 JSONL trace + `verify_trace` 语义校验（请求—安全裁决—结果按 `call_id` 闭环、单调性、结束事件之后不得再有事件） |
| 测试与工程化 | 构建脚本简单，`make test` 仅跑视觉测试 | pytest 测试套件、分支覆盖率、Ruff/mypy、CI、Docker/compose、pre-commit、Dependabot、Issue/PR 模板与完整文档 |

**第一版典型问题与 v1.2 处置（详细证据见 [docs/AUDIT.md](docs/AUDIT.md)）：**

- 固定 FSM 不是目标驱动智能体 → 由 `MissionRunner` + 可替换 `Brain` 取代，安全规则归独立监督器；
- `SELFTEST PASS` 掩盖「只救 1 人、电量耗尽」→ 成功必须由环境确认真实终局，测试断言救出人数、返回基地、零高危暴露；
- 低电量返航不计算真实回程代价 → 安全内核按「去程 + 任务耗电 + 安全返航 + 余量」逐步复核；
- 观测 / 地图标记 / 救援生命周期分裂 → `BeliefMap` 只由观测更新，获救同步清除信念中的伤员；
- BFS 的 `start == goal` 与「不可达」同值 → 路径规划显式区分零步成功与不可达；
- 人工接管、撤离与路径缓存状态迁移不一致 → `ControlChannel` 统一锁存并由安全内核每步复核；
- 日志表面检查、旧 Web 绑定全部网卡且无认证 → 严格语义 trace 校验 + 本机绑定、Host 校验、CSP 与同源 API。

### 本次 v1.2 升级内容与价值

**升级内容（均可在仓库中找到对应实现与验证）：**

1. **全新的 `rescuemind` 运行时**：`MissionRunner` 目标—工具—记忆—反思闭环，显式决策/步数/无进展预算，持久检查点与 `resume`。
2. **可选 LLM 工具智能体**：OpenAI 兼容接口、超时、有限重试、响应上限、key 脱敏、JSON 内容兼容解析与强制工具提醒；未配置或故障时自动降级，不静默假装。
3. **确定性离线效用策略**：无网络、无 API key 也能完成「探索—检伤排序—风险规避—救援—返航补给—收口」；按检伤权重、风险加权 A*、信息增益前沿与返航电量联合决策。
4. **独立安全内核**：`SafetyGovernor` 默认拒绝，覆盖未知格/障碍/越界、风险阈值、低电量返航余量、救援前置条件、过早完成与操作员急停；被拒不消耗 tick 或电量，只留审计记录。
5. **类型化工具治理**：10 个白名单工具、参数 schema 校验、统一执行网关、`navigate_to` 内部逐格再次授权，以及可用于核验的 `safety_certificate`。
6. **持久记忆、复盘与恢复**：SQLite WAL + FTS5（回退 LIKE）存储任务、情景、复盘与检查点；任务结束生成证据化复盘，后续任务可检索历史经验。
7. **可审计的 trace 与本地 Mission Control**：完整事件链、`verify-trace` 语义校验、Canvas 战争迷雾仪表盘、暂停/继续/急停、浏览器端到端验证。
8. **可复现评测**：固定 12 用例消融基准（4 个手工场景 + 8 个随机标准场景）与 70 场景稳健性扫描，原始 JSON/Markdown 结果随仓库提供。
9. **工程化与文档**：`pyproject.toml`、Makefile、Dockerfile/compose、pre-commit、Dependabot、Issue/PR 模板、GitHub Actions CI（Python 3.11–3.13 + 旧 C 基线构建）、安全/贡献/行为准则及架构、审计、基准、运维、LLM、威胁模型文档。

**升级价值：**

- **更安全**：安全从「写在提示词和分支里」变为「独立、确定性、默认拒绝的监督器」；对抗性 LLM 反复要求越界时，任务只会被中止，不会越过安全边界。
- **更可靠**：离线可运行、失败可降级、预算可终止、检查点可恢复；不会因为网络或模型故障让任务失控。
- **更透明**：每一步都有大脑决策、工具请求、安全裁决、工具结果与数值凭证支撑；复盘和 trace 让「为什么这么做」可解释、可审计。
- **更高效**：在同一安全约束下，效用策略在内部消融基准中完成 12/12（100%），内部贪心基线完成 11/12（91.7%）；平均 tick 从 217.92 降至 164.33（约 −24.6%）。
- **更可维护**：白名单工具、可替换 Brain、场景 JSON 与模块化文档使扩展和回归测试有清晰边界；CI 与测试让改动可验证。
- **更诚实**：当前仅网格仿真；基准是内部消融对照而非第三方 SOTA 排名；LLM 的真实供应商质量/成本尚未规模化评测；这些边界在文档中明确披露。

### 基准结果（内部消融，同一安全约束）

| 策略 | 完成 | 任务成功率 | 平均救援率 | 平均优先级加权率 | 平均 tick | 高危暴露 | 安全否决 | 工具错误 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `heuristic`（每轮重建效用） | 12/12 | 100.0% | 1.000 | 1.000 | 164.33 | 0 | 0 | 0 |
| `greedy`（最近目标基线） | 11/12 | 91.7% | 0.983 | 0.991 | 217.92 | 0 | 0 | 0 |

- 贪心基线在 `warehouse_fire` 上因 80 次决策预算耗尽中止（救出 4/5）。
- 70 个生成场景（10 training + 40 standard + 20 hard）稳健性扫描：70/70 完成，68/70 完全干净；0 次高危暴露、0 次工具错误；`generated_standard_17` 与 `generated_hard_20` 各有 1 次安全否决，随后均恢复完成。
- 这是内部消融对比，不是与 LangGraph、OpenAI Agents SDK 等通用框架的排名，也不是真机结果。完整方法与限制见 [docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

### 架构与目录

```text
GridWorld（真实地图/灾害/伤员/电量）
   │ 局部观测
   ▼
BeliefMap（只由观测更新） ──► BrainRouter ──► LLMBrain / HeuristicBrain / GreedyBrain
                                   │ 工具调用
                                   ▼
                         ToolRegistry（白名单 + 参数校验）
                                   │
                                   ▼
                         SafetyGovernor（独立否决，每步复核）
                                   │ 放行/拒绝
                                   ▼
                         ToolExecutor（执行 + safety_certificate）
                                   │
                                   ▼
              GridWorld 演化 → 反馈进入下一轮；SQLite 记忆/检查点；JSONL trace；仪表盘
```

```text
rescuemind/                 # 主运行时（Python 3.11+，零第三方运行时依赖）
├─ sim/world.py             # 确定性网格仿真：局部视线观测、灾害演化、电量/救援规则
├─ belief.py                # 仅由观测更新的信念地图
├─ planning.py              # 风险加权 A*、信息增益前沿、检伤效用、脱险规划
├─ brains/                  # LLM 工具脑、离线效用脑、贪心基准脑、路由器
├─ tools.py                 # 白名单工具契约 + 执行网关
├─ safety.py                # 独立安全监督器（默认拒绝）
├─ kernel.py                # 决策循环、预算、检查点、指标、快照、trace 发射
├─ memory.py                # SQLite WAL/FTS5 记忆与检查点
├─ llm.py / prompts.py      # OpenAI 兼容客户端与提示构造
├─ reflection.py            # 证据化复盘（可选 LLM 总结）
├─ tracing.py               # JSONL trace + 严格语义校验
├─ benchmark.py             # 固定场景消融基准
├─ server.py + webui/       # 本地 Mission Control HTTP API / Canvas 仪表盘
├─ scenarios/               # 4 个手工场景 JSON
├─ cli.py                   # run / resume / verify-trace / scenarios / benchmark / memory / doctor / serve
└─ scenarios.py             # 场景加载校验 + 程序生成
tests/                      # pytest 测试：模型/场景、世界、规划、安全、工具、内核、LLM、追踪、CLI、HTTP、E2E 逻辑
benchmarks/results/         # 可复现基准原始 JSON/Markdown 与结果快照
docs/                       # 架构、审计、基准、运维、LLM、威胁模型、真机路线、上游调研、路线图
rescue_agent/, rescue_baseline/  # 历史 C99 规则基线（冻结，仅作对照；见 docs/AUDIT.md）
.github/workflows/ci.yml    # Python + 旧 C 构建 CI
```

### 快速开始

**环境要求**：Python 3.11 或更高；离线运行不需要任何第三方库。Node 仅用于检查前端 JS 语法；C 编译器仅在复现历史 C 基线时需要。

```bash
# 1) 自检与离线运行（零 API key、零运行时依赖）
python -m rescuemind doctor
python -m rescuemind run --scenario warehouse_fire --brain heuristic --trace traces/demo.jsonl
python -m rescuemind verify-trace traces/demo.jsonl

# 2) 启动 Mission Control 仪表盘（默认 http://127.0.0.1:8080/）
python -m rescuemind serve --open

# 3) 查看内置场景与基准
python -m rescuemind scenarios
python -m rescuemind benchmark --seeds 1 2 3 4 5 6 7 8 --difficulty standard

# 4) 记忆与检查点
python -m rescuemind memory stats
python -m rescuemind memory checkpoints
python -m rescuemind resume <MISSION_ID> --trace traces/resumed.jsonl
```

**接入真实 LLM（可选，任何 OpenAI 兼容服务）：**

```bash
# Bash / macOS / Linux / Git Bash
export RESCUEMIND_BRAIN=llm
export RESCUEMIND_LLM_BASE_URL=https://api.openai.com/v1    # 或 DeepSeek / Ollama / vLLM 兼容地址
export RESCUEMIND_LLM_MODEL=<支持 tool calling 的模型名>
export RESCUEMIND_LLM_API_KEY=<你的 key>
python -m rescuemind run --scenario night_blackout --trace traces/llm.jsonl
```

```powershell
# Windows PowerShell
$env:RESCUEMIND_BRAIN = "llm"
$env:RESCUEMIND_LLM_BASE_URL = "https://api.deepseek.com"
$env:RESCUEMIND_LLM_MODEL = "deepseek-chat"
$env:RESCUEMIND_LLM_API_KEY = "sk-..."
python -m rescuemind run --scenario night_blackout --trace traces/llm.jsonl
```

未配置 LLM 时默认运行确定性离线策略；显式指定 `llm` 但缺少 key/model 会明确失败（CLI 退出码 2 / API 400），不会静默假装。通信中断时逐决策自动降级，恢复后重试。

### 验证快照与质量

项目记录的 2026-12-29 本地验证（详见 [docs/AUDIT.md](docs/AUDIT.md) 与 [docs/BENCHMARKS.md](docs/BENCHMARKS.md)）：

```text
python -m pytest -q                    -> 191 passed
coverage (branch)                      -> 84%
python -m ruff check rescuemind tests  -> All checks passed
python -m mypy rescuemind              -> Success: no issues found
node --check rescuemind/webui/app.js   -> OK
python -m rescuemind doctor            -> PASS
旧 C 基线（GCC）                        -> 可编译，fsm/hal/vision 自检通过；selftest 仅救 1 人且电量耗尽（见审计）
```

v1.2 发布前复核（本机实际运行）：`doctor` 全部通过；`warehouse_fire` + `heuristic` 完成 5/5 救援并返回基地（259 tick、67 决策、0 高危暴露、0 安全否决），trace 共 361 个事件，`verify-trace` 返回 `TRACE OK`。

GitHub Actions CI 配置涵盖 Python 3.11–3.13 的 lint / format / mypy / tests / coverage / CLI 冒烟，以及旧 C 基线构建自检；远端 CI 结果以推送后 Actions 页面为准。

### 诚实边界

- **仅仿真与只读接入**：无真机执行驱动、硬件安全回路、现场试验或消防/医疗/工业认证（ROS 2 适配器仅限只读 `health()`/`observe()` 且未经真机联调）；不能用于真实救援现场。
- **默认不是在线大模型**：不配置 LLM 时运行的是确定性离线效用策略；接入 LLM 后高层计划与工具编排由模型给出，但安全仍由确定性内核强制。
- **LLM 验证有限**：自动化测试中的 LLM 端到端流程使用本地脚本化协议替身验证工具协议、降级、反思与 trace；未提供真实供应商的大规模质量/成本排行榜，真实模型输出可能包含不准确内容。
- **基准是内部消融**：`heuristic` 对比的是内部贪心基线，不是第三方 SOTA；70 场景扫描中 2 个场景各出现 1 次安全否决（均已恢复完成），不宣称「完全干净」。
- **trace 不防篡改**：trace 为自洽 JSONL 记录，没有签名/哈希链；拥有磁盘写权限的人仍可伪造自洽日志。
- **仪表盘仅本地**：默认绑定 `127.0.0.1` 并校验 Host，没有身份认证；不要直接暴露到公网。
- **历史资产**：`rescue_agent/` 内的 Darknet 静态库、YOLO 权重与示例图片属于原有第三方资产，授权/分发条件未在本轮重新验证；详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

### 文档导航

| 文档 | 内容 |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 闭环、信息边界、工具契约、安全不变量、降级、记忆/检查点、可观测性、仪表盘并发 |
| [docs/AUDIT.md](docs/AUDIT.md) | 原 C/Web 代码逐项缺陷、P0/P1/P2 证据、实测基线与处置 |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | 基准方法、原始数据、稳健性扫描、LLM 验证边界 |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | CLI、环境变量、trace/记忆/检查点、仪表盘、Docker、排障 |
| [docs/LLM_PROVIDERS.md](docs/LLM_PROVIDERS.md) | OpenAI/DeepSeek/Ollama/vLLM 配置、降级、成本与安全 |
| [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) | 安全/隐私威胁模型、已实现缓解、真机前必须补齐的控制 |
| [docs/ROBOT_INTEGRATION.md](docs/ROBOT_INTEGRATION.md) | RobotAdapter 路线、阶段 1 只读接口冻结、硬件安全与不可逆动作审批（附硬件日清单 `docs/BRINGUP.md`，无真机执行驱动） |
| [docs/UPSTREAM.md](docs/UPSTREAM.md) | 热门开源项目调研、借鉴模式、拒绝照搬的做法、竞争位置诚实评估 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | 下一步优先级 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更 |
| [CONTRIBUTING.md](CONTRIBUTING.md) / [SECURITY.md](SECURITY.md) | 贡献流程与安全披露 |

贡献新工具/场景/大脑时请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)：**安全监督器、工具白名单、trace 校验和测试必须同步更新，不能只在提示词里加规则。**

### 许可

本项目代码采用 [MIT License](LICENSE)。调研过的开源项目仅作为设计参考，未复制其源码；历史 C 目录中的第三方资产说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

---

## English

### Positioning

**RescueMind is a safety-governed autonomous agent runtime for a deterministic grid-world search-and-rescue simulation.** It replaces a hard-coded rule script with a complete **goal → tool → memory → reflection** loop:

- **Cognitive autonomy**: at every step the brain decides which whitelisted tool to call from the current observation, belief map, remaining budget and tool feedback — not a fixed `if/else` script.
- **Safety by construction**: every action is re-checked by an independent, deterministic `SafetyGovernor`. No model or heuristic proposal can bypass terrain constraints, risk limits, return-energy reserves, rescue preconditions or operator controls.
- **Recoverable and auditable**: mission state is persisted in SQLite, a checkpoint is saved after every decision, and every step is written to a strict JSONL trace with a semantic verifier plus a local Mission Control dashboard.
- **Reproducible evaluation**: deterministic scenarios, fixed seeds and published raw benchmark results.

**Intended audience**: researchers and engineers working on rescue-robot or emergency-response agents, learners studying LLM-agent safety architecture, university course/graduation projects, and teams that need an auditable agent runtime reference.

**Explicit scope**: this release runs in a **discrete grid simulation**. It is not a real robot system and claims no fire, medical or industrial safety certification. The legacy C99 simulator in `rescue_agent/` and the golden outputs in `rescue_baseline/` are retained as a **historical rule-based baseline**; the supported product runtime is the Python package `rescuemind`. See [docs/AUDIT.md](docs/AUDIT.md) and [docs/ROBOT_INTEGRATION.md](docs/ROBOT_INTEGRATION.md).

### Core capabilities

| Capability | What it does | Key implementation |
|---|---|---|
| Goal-driven agent loop | `MissionRunner` runs `observe → believe → deliberate → authorize → execute → feedback` with decision, step and no-progress budgets | `rescuemind/kernel.py`, `context.py` |
| Dual decision engines with degradation | Optional OpenAI-compatible `LLMBrain` tool calling; deterministic `HeuristicBrain` utility policy offline; `BrainRouter` falls back on missing config, comms outage, timeout or rate limit | `rescuemind/brains/`, `llm.py` |
| Typed whitelist tools | Exactly 10 tools: `navigate_to`, `move`, `rescue_victim`, `charge`, `evacuate`, `wait`, `update_plan`, `remember`, `query_memory`, `finish_mission`; JSON argument validation; no arbitrary code, shell or serial commands | `rescuemind/tools.py` |
| Independent safety governor | Default-deny; per-action checks for unknown/blocked cells, risk limits, round-trip battery reserve, rescue preconditions, completion rules and operator pause/stop/e-stop; returns a verifiable `safety_certificate` | `rescuemind/safety.py` |
| Durable memory and checkpoint/resume | SQLite WAL for missions / episodes / reflections / checkpoints; FTS5 search with LIKE fallback; checkpoint after every decision for `resume` | `rescuemind/memory.py`, `kernel.py` |
| Observable, auditable, replayable | JSONL trace records brain decisions, tool requests, safety verdicts, tool results, world events, checkpoints and reflections; `verify-trace` checks semantic closure | `rescuemind/tracing.py` |
| Mission Control dashboard | Local Canvas fog-of-war map, plan, thinking, telemetry, event stream, reflections, history and pause/resume/e-stop; localhost-only with Host validation | `rescuemind/server.py`, `webui/` |
| Reproducible benchmarks | Fixed-scenario ablation (utility policy vs internal greedy baseline), published raw JSON/Markdown; 70-scenario robustness sweep | `benchmarks/`, `scripts/robustness_sweep.py` |
| Engineering quality | Python 3.11–3.13 CI, pytest suite, branch coverage, Ruff, mypy, Docker/compose, pre-commit, Dependabot, Issue/PR templates | `.github/`, `pyproject.toml`, `Dockerfile` |

**Agent loop:**

```text
local observation → belief map → brain decision → typed tool proposal → independent safety governor
       ▲                                                                       │ allow / deny
       └──── world evolution ← tool execution ← result & denial feedback ← trace record
```

### Applicable scenarios

1. **Rescue-robot / emergency-response agent simulation research**: evaluate exploration, triage ordering, risk avoidance, return-and-recharge behaviour and completion criteria in a controlled, reproducible grid world.
2. **LLM-agent safety architecture reference**: study the layered design of brain, whitelisted tool gateway, independent deterministic veto layer and audit trace.
3. **Teaching and capstone projects**: a complete engineering sample covering A* planning, belief maps, triage priority, agent loops, SQLite memory, testing and CI.
4. **Internal agent prototypes and evaluation baselines**: an offline, runnable reference for tool contracts, budget control, checkpoint recovery and audit logging.
5. **Benchmarking and regression testing**: replay fixed scenarios and seeds to compare policies and detect safety regressions.

**Not suitable for**: real fire/earthquake rescue control, certified medical/industrial equipment, or unattended public-facing services. Only read-only replay and untested-in-hardware read-only ROS 2 health adapters exist (no motion/control driver), and the dashboard has no authentication and binds to localhost only.

### Main differences from v1.0

v1.0 (commit `e0d60d7`) was a **C99 rule-driven simulator with a Darknet YOLOv3-tiny vision demo and a web replay page**. v1.2 does not add more `if/else` branches to that state machine; it introduces a new Python runtime, `rescuemind`, and repositions the C project as a frozen historical baseline kept for comparison and reproduction.

| Dimension | v1.0 | v1.2 |
|---|---|---|
| Product role and runtime | C99 rule simulator; "agent" mainly meant a state machine and scripted demo | New Python 3.11+ `rescuemind` agent runtime; C project frozen as historical baseline |
| Decision making | Fixed FSM transitions; `autonomy 2/3` were constants only | Goal-driven: LLM tool calling or per-round offline utility re-planning; pluggable brains with automatic fallback |
| Goals and completion | Self-test merely checked round count and state enum; rescuing 1 victim and draining the battery still printed `SELFTEST PASS` | Explicit goals, expected survivor count and budgets; completion requires all survivors rescued + return to base + safety approval; terminal reason comes from the environment |
| Tools and permissions | Direct function calls with no unified schema or gateway | 10 whitelisted tools, JSON schema validation, single execution gateway, per-step re-authorization; no arbitrary code or commands |
| Safety | Rules scattered across main-loop branches; low-battery return ignored actual path cost; inconsistent state transitions | Independent default-deny `SafetyGovernor`; recomputes terrain, risk, battery reserve and rescue preconditions every time; issues `safety_certificate`; latched operator controls |
| Feedback and belief | Observation, map marks and rescue lifecycle were split; hidden survivors could be miscounted | `BeliefMap` updated only from structured observations; unknown cells are impassable and risk readings persist until re-observed; LLM sees only the belief map |
| Memory and reflection | In-process map arrays only; no cross-mission memory or reflection | SQLite WAL memory (episodes, reflections; FTS5/LIKE search) plus evidence-based reflection after each mission |
| Interruption recovery | No checkpoints; process restart meant starting over | Checkpoint after each decision; `resume` after budget/interrupt abort; trace starts with `mission_resumed` |
| Observability and verification | Log checker mostly checked brackets, fields and sequence numbers | Strict JSONL trace plus `verify_trace` semantic validation (request → safety verdict → result closed by `call_id`, monotonic ordering, no events after mission end) |
| Testing and engineering | Minimal build scripts; `make test` only ran vision tests | pytest suite, branch coverage, Ruff/mypy, CI, Docker/compose, pre-commit, Dependabot, Issue/PR templates and full documentation |

**Notable v1.0 issues addressed by v1.2 (evidence in [docs/AUDIT.md](docs/AUDIT.md)):**

- Fixed FSM was not a goal-driven agent → replaced by `MissionRunner` + pluggable `Brain`, with safety rules moved to an independent governor.
- `SELFTEST PASS` masked "rescued only 1, battery exhausted" → real environment-confirmed completion, with tests asserting rescued count, base return and zero high-risk exposures.
- Low-battery return ignored actual return cost → safety kernel checks "outbound + task energy + safe return + reserve" step by step.
- Split observation / map-mark / rescue lifecycle → `BeliefMap` derives only from observations; successful rescue removes the corresponding belief.
- BFS `start == goal` collided with "unreachable" → planning distinguishes a valid zero-step plan from unreachable (`None`).
- Inconsistent manual takeover / evacuation / cached-path transitions → unified `ControlChannel` latches and per-step safety re-check.
- Surface-level log checking and an unauthenticated all-interfaces web server → strict semantic trace verification, localhost binding, Host checks, CSP and same-origin API.

### What changed in v1.2 and why it matters

**Upgrade content (each item maps to code and validation in this repository):**

1. **New `rescuemind` runtime**: `MissionRunner` goal–tool–memory–reflection loop, explicit decision/step/no-progress budgets, durable checkpoints and `resume`.
2. **Optional LLM tool agent**: OpenAI-compatible client with timeout, bounded retries, response limits, key redaction, JSON-content fallback and a one-time forced tool reminder; degrades explicitly instead of pretending.
3. **Deterministic offline utility policy**: works with no network and no API key — exploration, triage ordering, risk avoidance, rescue, return/recharge and closure; combines triage weights, risk-weighted A*, information-gain frontier and return-energy feasibility.
4. **Independent safety kernel**: default-deny `SafetyGovernor` covering unknown/blocked/out-of-bounds cells, risk thresholds, low-battery return reserve, rescue preconditions, premature completion and operator e-stop. A denial consumes no tick or battery, only decision budget and an audit record.
5. **Typed tool governance**: 10 whitelisted tools, argument schema validation, single execution gateway, per-step re-authorization inside `navigate_to`, and numeric `safety_certificate` evidence.
6. **Durable memory, reflection and recovery**: SQLite WAL + FTS5 (LIKE fallback) for missions, episodes, reflections and checkpoints; evidence-based reflection after each mission and retrieval of prior lessons.
7. **Auditable trace and local Mission Control**: full event chain, `verify-trace` semantic checks, Canvas fog-of-war dashboard, pause/resume/e-stop and browser end-to-end verification.
8. **Reproducible evaluation**: fixed 12-case ablation (4 handcrafted + 8 random standard scenarios) and a 70-scenario robustness sweep with raw JSON/Markdown artifacts.
9. **Engineering and documentation**: `pyproject.toml`, Makefile, Dockerfile/compose, pre-commit, Dependabot, Issue/PR templates, GitHub Actions CI (Python 3.11–3.13 + legacy C baseline build), security/contributing/code-of-conduct plus architecture, audit, benchmark, operations, LLM and threat-model docs.

**Value delivered:**

- **Safer**: safety is no longer a prompt or scattered branches; it is an independent, default-deny supervisor. An adversarial LLM repeating forbidden requests can only exhaust budget — it cannot cross the safety boundary.
- **More reliable**: offline operation, explicit degradation, bounded budgets and checkpoint resume prevent network or model failures from taking the mission down.
- **More transparent**: every step has a decision, tool request, safety verdict, tool result and numeric certificate; traces and reflections make "why did it do this" explainable and auditable.
- **More efficient**: under the same safety constraints, the utility policy completes 12/12 (100%) vs 11/12 (91.7%) for the internal greedy baseline, with mean ticks reduced from 217.92 to 164.33 (about −24.6%).
- **More maintainable**: whitelisted tools, pluggable brains, JSON scenarios and modular docs give extension and regression testing clear boundaries; CI and tests make changes verifiable.
- **More honest**: simulation only; the benchmark is an internal ablation rather than a third-party SOTA ranking; real-provider LLM quality/cost is not yet evaluated at scale. These limits are stated explicitly.

### Benchmark results (internal ablation, identical safety constraints)

| Policy | Completed | Mission success | Mean rescue rate | Mean priority rate | Mean ticks | Hazard exposures | Safety denials | Tool errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `heuristic` (re-solves utility each round) | 12/12 | 100.0% | 1.000 | 1.000 | 164.33 | 0 | 0 | 0 |
| `greedy` (nearest-target baseline) | 11/12 | 91.7% | 0.983 | 0.991 | 217.92 | 0 | 0 | 0 |

- The greedy baseline aborts on `warehouse_fire` after 80 decisions with 4/5 rescued.
- 70 generated scenarios (10 training + 40 standard + 20 hard) sweep: 70/70 completed, 68/70 completely clean; 0 high-risk exposures, 0 tool errors; `generated_standard_17` and `generated_hard_20` each recorded one safety denial and still completed.
- This is an internal ablation, not a comparison against generic frameworks such as LangGraph or OpenAI Agents SDK, and not a real-robot result. Method and limits: [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

### Architecture and layout

```text
GridWorld (ground-truth map, hazards, survivors, battery)
   │ local observation
   ▼
BeliefMap (observation-only) ──► BrainRouter ──► LLMBrain / HeuristicBrain / GreedyBrain
                                    │ tool calls
                                    ▼
                          ToolRegistry (allow-list + argument validation)
                                    │
                                    ▼
                          SafetyGovernor (independent veto, re-checked per step)
                                    │ allow / deny
                                    ▼
                          ToolExecutor (execute + safety_certificate)
                                    │
                                    ▼
               GridWorld evolves → feedback to next round; SQLite memory/checkpoints; JSONL trace; dashboard
```

```text
rescuemind/                 # supported runtime (Python 3.11+, zero third-party runtime deps)
├─ sim/world.py             # deterministic grid world: partial observation, hazard dynamics, battery/rescue rules
├─ belief.py                # belief map updated only from observations
├─ planning.py              # risk-weighted A*, information-gain frontier, triage utility, evacuation planning
├─ brains/                  # LLM tool brain, offline utility brain, greedy baseline, router
├─ tools.py                 # whitelisted tool contracts + execution gateway
├─ safety.py                # independent default-deny safety governor
├─ kernel.py                # decision loop, budgets, checkpoints, metrics, snapshots, trace emission
├─ memory.py                # SQLite WAL / FTS5 memory and checkpoints
├─ llm.py / prompts.py      # OpenAI-compatible client and prompt construction
├─ reflection.py            # evidence-based reflection (optional LLM summary)
├─ tracing.py               # JSONL trace + strict semantic verifier
├─ benchmark.py             # fixed-scenario ablation benchmark
├─ server.py + webui/       # local Mission Control HTTP API / Canvas dashboard
├─ scenarios/               # 4 handcrafted scenario JSON files
├─ cli.py                   # run / resume / verify-trace / scenarios / benchmark / memory / doctor / serve
└─ scenarios.py             # scenario validation and procedural generation
tests/                      # pytest tests: models/scenarios, world, planning, safety, tools, kernel, LLM, tracing, CLI, HTTP, E2E logic
benchmarks/results/         # reproducible benchmark artifacts (JSON/Markdown)
docs/                       # architecture, audit, benchmarks, operations, LLM, threat model, robot integration, upstream, roadmap
rescue_agent/, rescue_baseline/  # frozen legacy C99 baseline for reference only; see docs/AUDIT.md
.github/workflows/ci.yml    # Python + legacy C baseline CI
```

### Quick start

**Requirements**: Python 3.11+; offline operation needs no third-party packages. Node is only used to syntax-check frontend JavaScript; a C compiler is only needed to reproduce the legacy C baseline.

```bash
# 1) Doctor and offline run (no API key, no runtime dependencies)
python -m rescuemind doctor
python -m rescuemind run --scenario warehouse_fire --brain heuristic --trace traces/demo.jsonl
python -m rescuemind verify-trace traces/demo.jsonl

# 2) Launch Mission Control (default http://127.0.0.1:8080/)
python -m rescuemind serve --open

# 3) List scenarios and run the benchmark
python -m rescuemind scenarios
python -m rescuemind benchmark --seeds 1 2 3 4 5 6 7 8 --difficulty standard

# 4) Memory and checkpoints
python -m rescuemind memory stats
python -m rescuemind memory checkpoints
python -m rescuemind resume <MISSION_ID> --trace traces/resumed.jsonl
```

**Connect a real LLM (optional, any OpenAI-compatible endpoint):**

```bash
export RESCUEMIND_BRAIN=llm
export RESCUEMIND_LLM_BASE_URL=https://api.openai.com/v1    # or DeepSeek / Ollama / vLLM compatible endpoint
export RESCUEMIND_LLM_MODEL=<model supporting tool calling>
export RESCUEMIND_LLM_API_KEY=<your key>
python -m rescuemind run --scenario night_blackout --trace traces/llm.jsonl
```

Without an LLM configuration, the deterministic offline policy runs by default. Explicitly selecting `llm` without a key/model fails clearly (CLI exit code 2 / API 400) rather than pretending. During a communication outage in the scenario, each decision degrades to the offline policy and retries the LLM once connectivity returns.

### Verification and quality

Project-recorded local validation (2026-12-29; see [docs/AUDIT.md](docs/AUDIT.md) and [docs/BENCHMARKS.md](docs/BENCHMARKS.md)):

```text
python -m pytest -q                    -> 191 passed
coverage (branch)                      -> 84%
python -m ruff check rescuemind tests  -> All checks passed
python -m mypy rescuemind              -> Success: no issues found
node --check rescuemind/webui/app.js   -> OK
python -m rescuemind doctor            -> PASS
legacy C baseline (GCC)                -> builds; fsm/hal/vision self-checks pass; selftest rescues 1 victim then drains battery (see audit)
```

Pre-release check performed locally for v1.2: `doctor` passed all checks; `warehouse_fire` with `heuristic` rescued 5/5 and returned to base (259 ticks, 67 decisions, 0 high-risk exposures, 0 safety denials); the trace contained 361 events and `verify-trace` returned `TRACE OK`.

GitHub Actions CI covers Python 3.11–3.13 lint / format / mypy / tests / coverage / CLI smoke tests plus the legacy C baseline build and self-checks. Remote CI results depend on the Actions run after push.

### Honest limitations

- **Simulation and read-only access only**: no motion/control driver, hardware safety loop, field trials or fire/medical/industrial certification (the ROS 2 adapter is read-only health/observe and has not been tested on hardware). Do not use it for real rescue operations.
- **Not an online LLM by default**: without LLM configuration the runtime executes a deterministic offline utility policy. With an LLM, high-level planning and tool orchestration come from the model, while safety remains enforced by the deterministic kernel.
- **Limited LLM validation**: automated LLM end-to-end tests use a local scripted protocol double to validate tool protocol, degradation, reflection and trace integrity. There is no large-scale real-provider quality/cost leaderboard, and real model text may be inaccurate.
- **Benchmark is an internal ablation**: `heuristic` is compared with an internal greedy baseline, not third-party SOTA. In the 70-scenario sweep two scenarios each produced one safety denial (both recovered and completed); the result is not claimed to be "completely clean".
- **Trace is not tamper-proof**: traces are self-consistent JSONL without signatures or hash chains; anyone with disk write access could forge a consistent log.
- **Dashboard is local-only**: binds `127.0.0.1` by default and validates Host, with no authentication. Do not expose it directly to the public internet.
- **Legacy assets**: Darknet static library, YOLO weights and sample images under `rescue_agent/` are original third-party assets whose licensing/redistribution terms were not re-verified in this round; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Documentation map

| Document | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Loop, information boundary, tool contract, safety invariants, degradation, memory/checkpoints, observability, dashboard concurrency |
| [docs/AUDIT.md](docs/AUDIT.md) | Itemized defects of the original C/Web code, P0/P1/P2 evidence, measured baseline and disposition |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Benchmark method, raw data, robustness sweep, LLM validation boundaries |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | CLI, environment variables, trace/memory/checkpoints, dashboard, Docker, troubleshooting |
| [docs/LLM_PROVIDERS.md](docs/LLM_PROVIDERS.md) | OpenAI/DeepSeek/Ollama/vLLM configuration, degradation, cost and safety |
| [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) | Safety/privacy threat model, implemented mitigations, controls required before real hardware |
| [docs/ROBOT_INTEGRATION.md](docs/ROBOT_INTEGRATION.md) | RobotAdapter roadmap, hardware safety, irreversible-action approval and acceptance checklist (no real robot adapter yet) |
| [docs/UPSTREAM.md](docs/UPSTREAM.md) | Upstream projects reviewed, patterns adopted, approaches not copied, honest competitive position |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Next priorities |
| [CHANGELOG.md](CHANGELOG.md) | Version history |
| [CONTRIBUTING.md](CONTRIBUTING.md) / [SECURITY.md](SECURITY.md) | Contribution process and security disclosure |

When contributing a new tool, scenario or brain, read [CONTRIBUTING.md](CONTRIBUTING.md): **the safety governor, tool allow-list, trace verifier and tests must be updated together — adding rules only in a prompt is not acceptable.**

### License

Code in this repository is licensed under the [MIT License](LICENSE). Upstream open-source projects were reviewed as design references only; no source code was copied. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for legacy third-party assets under `rescue_agent/`.

### Stage 1 read-only adapter freeze (incremental note)

- `RobotAdapter` Protocol is frozen in `rescuemind/adapters/base.py`; Stage 1 implements only the read-only path (`observe` / `health`). Read-only adapters always deny `execute` (`readonly_mode`) and never publish control topics; `emergency_stop` only latches a local software flag, never replacing an independent hardware E-stop.
- `Observation` now carries monotonic `timestamp`, `source`, `confidence` and `expires_at`. `BeliefMap.update()` treats expired, low-confidence or out-of-order observations as unknown (never safe floor), retains known hazards and keeps last trusted pose/tick. `SafetyGovernor` and `kernel.py` are unchanged and remain simulation-only.
- `ReplayRobotAdapter` replays JSONL without ROS 2; `RosHealthAdapter` optionally imports ROS 2 under `try/except ImportError` (packaged as the optional `ros` extra) and subscribes only to `/diagnostics`, battery and localization topics. Unmeasured constants are tagged `# [unverified]` and listed in [docs/UNVERIFIED.md](docs/UNVERIFIED.md). See [docs/ROBOT_INTEGRATION.md](docs/ROBOT_INTEGRATION.md) section "阶段 1 只读".
