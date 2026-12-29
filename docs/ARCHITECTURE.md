# RescueMind 架构

## 1. 设计目标

RescueMind 把“救援机器人智能体”拆成两个必须同时成立、但彼此独立的部分：

1. **认知自主性**：智能体自己决定“现在最值得做什么”，而不是执行预先写死的一串动作。它必须能使用工具、读取反馈、保留信念、失败后重规划、从结果中反思。
2. **安全可控性**：模型或启发式算法的任何提议都必须经过独立、确定性的安全监督器。安全不依赖提示词、不依赖模型“听话”，也不能被模型绕过。

当前版本运行在离散网格的**仿真环境**里；它的智能体接口与可观测性按可替换执行适配器的方向设计，但没有伪装成真机系统。

## 2. 总览

```mermaid
flowchart LR
    subgraph World["GridWorld 仿真环境（Ground Truth）"]
        W[墙体 / 伤员 / 灾害 / 电量 / 时钟]
        O[局部视线观测<br/>动态风险 + 通信状态]
        W --> O
    end

    O --> B["BeliefMap<br/>智能体唯一可用的世界认知"]
    B --> K["MissionRunner 内核<br/>observe → deliberate → authorize → execute"]
    M[("SQLite<br/> Missions / Episodes / Reflections / Checkpoints")] <--> K
    K --> R["BrainRouter"]
    R --> L["LLMBrain<br/>工具调用 / 重规划"]
    R --> H["HeuristicBrain / 基线 Brain"]
    L --> T
    H --> T["ToolRegistry + ToolExecutor<br/>参数校验 · 白名单"]
    T --> G["SafetyGovernor<br/>独立否决层 · 每步复核"]
    G -->|allow| T
    G -->|deny| E[拒绝结果 + 提示 + Trace]
    T --> W
    K --> TR["TraceRecorder<br/>JSONL"]
    TR --> V["verify_trace<br/>严格语义校验"]
    K --> U["Trace / 认知简报<br/>LLM 上下文"]
    K <--> F["ReflectionEngine<br/>确定性复盘，可选 LLM"]
    F --> M
    K --> S["Mission Control<br/>HTTP API + Canvas 仪表盘"]
```

### 核心模块

| 模块 | 职责 | 关键文件 |
|---|---|---|
| 领域契约 | 场景、伤员、灾害、观测、工具调用/结果、指标、枚举 | `rescuemind/models.py` |
| 仿真世界 | 真实地图、局部视线观测、伤员状态、灾害演化、计时事件、电量与救援机制 | `rescuemind/sim/world.py` |
| 信念地图 | 只从观测和自身动作更新；未知格不进入可通行集合；风险保留到再次观测 | `rescuemind/belief.py` |
| 规划 | 风险加权 A*、返航可行性、信息增益前沿评分、按检伤与等待时间的伤员效用、脱险路径 | `rescuemind/planning.py` |
| 大脑 | `LLMBrain` 工具调用；`HeuristicBrain` 离线效用策略；`NearestNeighborBrain` 仅作基准；`BrainRouter` 降级 | `rescuemind/brains/` |
| 工具 | 白名单、参数规范化、执行网关、路径恢复、记忆/计划工具 | `rescuemind/tools.py` |
| 安全监督器 | 地形/风险/电量余量/返航条件/救援前置条件/控制锁存；默认拒绝 | `rescuemind/safety.py` |
| 内核 | 单次任务循环、预算、进度守卫、检查点、指标、快照、事件 | `rescuemind/kernel.py` |
| 记忆 | SQLite WAL、FTS5（不可用时 LIKE 回退）、情景/反思检索、检查点 | `rescuemind/memory.py` |
| 复盘 | 基于真实指标生成经验；可选 LLM 总结并写回记忆 | `rescuemind/reflection.py` |
| 可观测性 | JSONL trace、严格校验器、事件流、仪表盘快照 | `rescuemind/tracing.py`、`rescuemind/kernel.py` |
| 入口 | CLI、HTTP 服务、本地 Mission Control | `rescuemind/cli.py`、`rescuemind/server.py`、`rescuemind/webui/` |
| 评测 | 固定用例、同安全约束的启发式 vs 贪心基准 | `rescuemind/benchmark.py` |

## 3. 智能体循环

```text
[MissionRunner._loop]
   │
   ├─ 检查操作员控制（急停/暂停/停止）
   ├─ 检查预算（step / decision / stall）
   ├─ observe(): GridWorld -> Observation -> BeliefMap.update()
   ├─ 构造 BrainContext（仅含简报、信念与工作记忆）
   ├─ BrainRouter.decide():
   │     ├─ LLM 且通信正常 -> LLMBrain（OpenAI 兼容工具调用）
   │     └─ 否则/失败 -> HeuristicBrain（自动降级，记录原因）
   ├─ 为每个工具调用生成稳定 call_id，写入 brain_decision trace
   ├─ ToolRegistry.normalize()（schema / 类型 / 上限）
   ├─ SafetyGovernor.authorize()（独立否决）
   ├─ ToolExecutor.execute()（执行一个动作；navigate_to 内部逐格复核）
   ├─ trace: tool_request -> safety_decision -> tool_result -> world_events
   ├─ 进度指纹：新区域 / 新救援 / 电量或救援包增加
   ├─ 保存 checkpoint（内存/磁盘）
   └─ 发布带 UI 事件与快照的 observer
```

终止条件必须由环境或内核显式给出：`all_survivors_rescued`（所有伤员获救且回到基地）、`step_budget_exhausted`、`decision_budget_exhausted`、`no_progress`、操作员急停或内部错误。完成动作本身也是工具（`finish_mission`），仍须通过安全监督器。

### 为什么不是换皮状态机

| 判断维度 | 旧 C FSM | 当前运行时 |
|---|---|---|
| 目标 | 状态跳转隐含目标 | 任务目标与约束显式下发；完成需环境确认 |
| 选择 | 固定 `if/else` 状态迁移 | LLM 自由组合白名单工具；离线策略每轮重新评估所有可行候选 |
| 反馈 | 只按固定规则读取地图标记 | 每个工具结果回到下一轮上下文；失败/否决可触发重新选择 |
| 记忆 | 进程内地图数组 | SQLite 持久记忆 + 跨任务检索 |
| 反思 | 无 | 每次任务结束生成证据化复盘，可选 LLM 生成 |
| 恢复 | 无 | 每次决策后持久 checkpoint，可在中断后恢复 |
| 安全 | 散落在主循环分支 | 独立于策略、默认拒绝且每步复核 |

离线启发式仍然包含算法规则（路径搜索、效用公式、预算守卫），这是任何可靠系统都需要的；不同点在于它不指定“去哪个格子”的固定剧本，而是每轮从观测与约束重新求解。接入 LLM 后，高层目标选择、工具编排和异常修复可由模型给出，同时仍受同一安全内核约束。

## 4. 信息边界：Ground Truth vs Belief

- `GridWorld` 持有真实墙体、尚未发现的伤员、真实灾害强度与未来事件。它从不传给大脑。
- `BrainContext` 仅包含：任务简报（目标、预计人数、地图尺寸、基地、自身容量）、`BeliefMap`、当前状态、最近工具结果、从 SQLite 检索出的历史经验。
- `BeliefMap` 的未知格是“不在 `cells` 中”，不是“假定为安全”。任何 `plan_path` 都不会穿越未知格。
- 观测有曼哈顿半径与前向视线限制；相机/传感器在墙后看不到伤员。风险读数保留到该格被再次观测，避免基于乐观衰减猜测穿过曾经的高风险区域。
- LLM 的提示中只渲染信念地图（`?` 未知、`#` 障碍、风险标记等），测试明确断言隐藏伤员 ID、障碍列表和隐藏灾害不会出现在提示里。

## 5. 工具契约

所有动作必须走工具网关；模型不能输出任意代码、shell、串口帧或直接改世界状态。

| 工具 | 前置约束（主要由安全监督器强制） | 作用 |
|---|---|---|
| `navigate_to(x,y,max_steps)` | 目标已探明且为地面、风险低于阈值；去程+返程+任务耗电+余量不超过电量；当前在危险中时优先脱险 | A* 规划并执行最多 `max_steps` 步；每步再次授权；阻塞/危险/到达即停止 |
| `move(direction)` | 目标格已知地面且安全；低电量时只允许回基地；保留返航电量 | 单格移动 |
| `rescue_victim` | 当前格确有未救伤员；有救援包；当前风险低于阈值；电量足够完成施救并返回基地 | 3 tick 三步救援（生命探测、抛投、声光报警）；灾情升级中断则失败并记录 |
| `charge` | 位于基地；电量或救援包未满；基地风险低于限制 | 充满电并补满救援包，消耗 tick |
| `evacuate(max_steps)` | 当前格风险达到/超过限制；存在通往已知安全格的路线 | 允许穿过危险格尽快脱离，保证每一步真实可走 |
| `wait(reason)` | 当前格安全；仍有 tick | 等待灾害衰减，消耗 1 tick |
| `update_plan(steps)` | 1–6 条、每条 ≤160 字 | 显式记录/修改计划供操作员和多轮上下文使用 |
| `remember(note,importance)` | 笔记 ≤600 字 | 写入长期情景记忆 |
| `query_memory(query,limit)` | 查询 ≤200 字，1–5 条 | FTS/回退检索历史经验 |
| `finish_mission(summary)` | 所有伤员已获救 **且** 已回到基地 | 将任务置为完成 |

`ToolRegistry` 是白名单和参数校验器；`ToolExecutor` 再做防御性校验。真正的硬约束由 `SafetyGovernor` 重算，不信任调用方。

`navigate_to` 与 `rescue_victim` 的成功结果还会附带 `safety_certificate`：计划步数、路径最大已知风险、备用/返航步数、所需电量与实际余量。它不是“模型说了算”的证明，而是安全监督器与规划器基于同一信念地图重新计算后、可由测试/操作员直接检查的数值凭证；证书只用于审计与可解释性，不能代替否决器。

## 6. 安全不变量

1. 急停锁存后所有动作被拒绝；暂停期间只允许观察等待；操作员停止优先于模型。
2. 未知格、墙、越界格永远不可进入；正常移动不允许进入已知风险 ≥ `risk_limit` 的格子。
3. 常规导航必须能支付：本次行动耗电 + 从目标返回基地的已知风险安全路径 + `return_reserve`。每一步继续按当前电量复核。
4. 电量 ≤ `low_battery_threshold` 时不得开始离开基地的新行程；若已接近目标，续走步骤只受真实返航余量约束，避免“差一格被卡死”。已经站在伤员格且救援+返航电量足够时，可以先完成救援再撤离。
5. 救援必须同时满足：有救援包、当前格风险低于阈值、电量足够完成施救 + 返航 + 余量。
6. 当当前格已处于危险（观测风险 ≥ 阈值）时，允许向风险更低的格脱险；`evacuate` 的路径经过已知格并逐步执行。
7. `finish_mission` 只能在全队获救且位于基地时成功；过早完成、低电量返回前提前结束等都会被拒绝并反馈给大脑。
8. 安全拒绝不会消耗 tick 或电量；除非大脑修改计划，重复被拒只会消耗决策预算并被记录。

这些不变量在 `tests/test_safety_tools.py` 和 `tests/test_kernel.py` 中覆盖，包括“对抗性 LLM 反复要求撞墙”和“LLM 在通信中断时自动降级”的测试。

## 7. 决策脑与降级

### LLM 脑

- 使用 OpenAI 兼容 `/chat/completions` 工具调用协议，核心实现零第三方依赖（`urllib`）。
- 系统提示只给任务原则；提示中不嵌入隐藏地面真值。
- 一轮可返回 1–3 个工具调用；若模型只回文本，先尝试解析 JSON 内容，再追加一条强制工具调用提醒重试一次；仍无可用调用则抛出 `LLMError`。
- 所有工具调用按顺序执行；前一个失败/被拒或未到达目标时，本批次剩余调用会被明确拒绝（`skipped_after_*`），避免基于失败前提执行依赖动作。
- 每个工具结果和下轮状态重新进入上下文；`update_plan`、`remember`、`query_memory` 让模型显式规划与积累经验。
- 响应大小上限 4 MB、超时、有限重试（仅 408/409/425/429/5xx 和网络错误）、API key 不出现在日志/异常消息。HTTP 错误响应会被关闭以防资源泄漏。
- 不记录隐藏思维链字段；只保存模型可见的简短文字和工具调用（`RESCUEMIND_TRACE_REASONING=false` 可整体隐藏文字推理）。

### 离线效用脑

- 每轮从信念地图重新计算：可达且风险安全的前沿、前沿信息增益/代价、可达伤员的检伤权重/等待时间/距离/风险、逐次行动后的返航可行性。
- 优先决策顺序由当前状态动态决定：先脱险；全救完则返基地收尾；在基地低电/无包先补给；在伤员格且可安全救援则施救；否则比较伤员与探索效用；已知伤员被灾害暂时阻断时在基地安全等待，超过阈值报告任务未完成。
- 它完全不调用网络，是默认可运行模式、CI 基准策略，也是 LLM 不可用时的受限降级策略。

### 路由与降级

| 条件 | 行为 | 记录 |
|---|---|---|
| `brain=auto` 且配置了 key+model | 使用 LLM | `brain.resolved=llm` |
| 未配置 LLM 或 `brain=heuristic` | 使用启发式 | `brain.resolved=heuristic` |
| LLM 主脑 + 场景/网络断链 | 不调用 LLM，直接启发式 | 每次 `brain_decision.fallback_reason=uplink_down` |
| LLM 供应商错误/无有效工具调用（重试后） | 本决策切到启发式，保持任务继续 | `fallback_reason=llm_error: …` |
| 用户显式 `brain=llm` 但未配置 key/model | 启动前 `ConfigError`，不会静默假装 | CLI 退出码 2 / API 400 |

降级是**逐决策**的，通信恢复后路由器会重新尝试 LLM；这避免一次短暂抖动永久失去模型能力。

## 8. 记忆、检查点与恢复

SQLite（WAL）表：

- `missions`：任务元数据、状态、指标、摘要。
- `episodes` 与 `reflections`：情景笔记和复盘；通过 `search_docs` + FTS5 建立统一全文索引，FTS5 不可用时使用参数化 `LIKE` 回退。查询文本只被拆成安全字母数字 token 后再引用，规避 FTS 语法注入。
- `checkpoints`：JSON 状态，包含场景定义、世界状态、信念地图、决策数、进度 tick、最近工具结果、计划、累计 token 和路由计数。

每次决策执行完（非终局）后保存检查点。`resume` 载入场景定义、恢复世界与信念、校验场景一致性，产生新的 `run_id`，trace 以 `mission_resumed` 开始。任务完成时删除检查点；预算/中断中止时保留。

不可逆动作（未来真机的抛投、报警）目前在仿真中为原子操作；真机适配前必须增加意图/提交协议、幂等键和执行后核对，见 `ROBOT_INTEGRATION.md`。

## 9. 可观测性与 trace 校验

正常事件类型：`mission_started/mission_resumed`、`brain_decision`、`brain_error`、`tool_request`、`tool_rejected`、`safety_decision`、`tool_result`、`world_event`、`observation`（可选）、`checkpoint`、`reflection`、`memory_error`、`mission_finished`。

`verify_trace` 不只检查 JSON 可解析和 seq 连续，还检查：

- `brain_decision` 中每个计划 `call_id` 必须在后续按顺序出现为一次完整的 `tool_request → safety_decision → tool_result`，或以 `tool_rejected` 结束；
- 被安全否决的调用不得产生 ok 的工具结果，且结果 code 必须等于否决 code；
- 未完成的调用、在 `mission_finished` 之后的事件、重复开始/结束、字段缺失、非单调时间/tick 均判失败；
- trace 必须以启动事件开始、以 `mission_finished` 结束，且 metrics 包含 `rescued/expected_victims`。

基准报告与每次运行的 trace 分离：trace 记录运行证据，benchmark 记录固定对比数据。

## 10. 仪表盘与并发

- `MissionService` 是唯一持有活动任务线程和共享 `MemoryStore` 的对象；HTTP 服务由标准库 `ThreadingHTTPServer` 驱动。
- 提供 `/api/health`、`/api/config`、`/api/state`（快照轮询）、`/api/missions`（历史）、`/api/missions/start`、`/api/control`（pause/resume/estop）。
- 同一时刻只允许一个活动任务；运行中再次启动返回 409。控制 API 通过 `ControlChannel` 与内核线程通信，急停锁存后只能在新任务中复位。
- 仪表盘为无构建步骤的 Canvas 应用，不加载第三方资源。画布只画智能体信念中的地形/已知伤员/已观测灾害，UI 会显示“已发现/已获救”状态，而不是偷看全部隐藏伤员。
- 安全边界：默认只绑定 loopback；Host 头校验；严格 CSP（无内联脚本/样式，无 eval）；无 CORS 通配；JSON 体上限 64 KiB；静态资源白名单；API 错误不返回堆栈；安全响应头齐全。**没有身份认证**，不要直接暴露公网；`--host 0.0.0.0` 只用于容器/显式内网并会打印警告。

## 11. 已知限制

- 仿真仍是 5×5–64×64、四邻域方格世界，无连续运动学、风/烟扩散、结构力学或通信带宽建模。灾害为规则驱动的确定性演化，不是物理仿真器。
- LLM 端到端测试使用本地脚本化协议替身验证工具协议、降级和 trace 完整性；真实模型输出质量受具体供应商/模型/提示影响，尚未做多模型大规模质量评测。
- 离线启发式基准证明的是“同约束下的决策策略差异”，不是对第三方 SOTA 的胜利。详见 `BENCHMARKS.md`。
- 与硬件之间已冻结只读 `RobotAdapter` Protocol，并提供 JSONL 回放适配器与可选只读 ROS 2 健康订阅适配器（`RosHealthAdapter` 未真机联调、零控制话题发布、`execute()` 一律拒绝，且未接入 `MissionRunner` 主循环）；没有任何运动/救援执行驱动。硬件急停、失电抱闸、独立看门狗与安全认证仍留在硬件安全层，详见 `ROBOT_INTEGRATION.md`、`BRINGUP.md` 与 `THREAT_MODEL.md`。
- C 旧工程是冻结基线，已知问题见 `AUDIT.md`；不要把旧 C 自检结果当作新运行时能力证明。
