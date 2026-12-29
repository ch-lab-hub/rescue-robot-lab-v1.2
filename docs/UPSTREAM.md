# 开源 Agent 生态调研与设计蒸馏

> 调研时间：2026-12-29（北京时间）。Star/License 来自各 GitHub 仓库当时信息，数值会变化，仅作为选型时热度的快照，不代表质量排名。
> 原则：**蒸馏架构模式与失效教训，不搬运框架代码**。当前仓库没有复制或 vendor 这些项目的源码；所有实现为本项目原创、零运行时第三方依赖。C 旧工程自带的 Darknet 资产属于历史遗留，单独见 `THIRD_PARTY_NOTICES.md`。

## 1. 调研范围

| 类别 | 项目 | License（当时） | 热度快照（当时） | 主要借鉴点 | 明确不照搬的部分 |
|---|---|---|---:|---|---|
| Agent 运行时 | [openai/openai-agents-python](https://github.com/openai/openai-agents-python) | MIT | 31,641★ | Agent = 指令 + 工具 + 护栏；Runner 循环；会话与 tracing；HITL | 不做通用多 Agent handoff；不把护栏当硬实时安全 |
| Agent 运行时 | [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) | MIT | 46,933★ | 有状态执行、持久检查点、interrupt/恢复、长短期记忆分离 | 不依赖图运行时；检查点不等于副作用幂等 |
| Agent 运行时 | [huggingface/smolagents](https://github.com/huggingface/smolagents) | Apache-2.0 | 31,028★ | Code Agent 与 ToolCalling Agent 的取舍、Docker/Modal 沙箱思路 | 默认不允许模型生成代码或执行任意动作；本地 Python 执行器不是物理安全边界 |
| Agent 运行时 | [pydantic/pydantic-ai](https://github.com/pydantic/pydantic-ai) | MIT | 21,996★ | 类型化输出、工具参数前校验、依赖注入、轨迹评测 | 不引入重量依赖；类型合法不等于动作安全 |
| 记忆 | [letta-ai/letta](https://github.com/letta-ai/letta) | Apache-2.0 | 25,857★ | 可编辑工作记忆 + 上下文外归档检索的分层思想 | 不让模型直接改写安全规则或事实；保留结构化可审计事件 |
| 反思 | [noahshinn/reflexion](https://github.com/noahshinn/reflexion) | MIT | 3,475★ | 评估—语言反思—写入记忆—重试；失败需要确定性信号 | 不依赖模型“自评即真理”；反思有界、先看指标 |
| 技能库 | [MineDojo/Voyager](https://github.com/MineDojo/Voyager) | MIT | 7,402★ | 技能作为可复用资产、环境反馈闭环、错误/结果驱动迭代 | 当前不开放在线代码生成技能；工具为固定、可测试契约 |
| 机器人 Agent | [nasa-jpl/rosa](https://github.com/nasa-jpl/rosa) | Apache-2.0 | 1,716★ | 机器人运维助手的工具化；先开放诊断，再分级审批写操作 | 研究原型不是安全认证；不照搬其“对话式主控”定位到安全关键闭环 |
| 机器人 Agent | [RobotecAI/rai](https://github.com/RobotecAI/rai) | Apache-2.0 | 655★ | 具身 Agent 的能力清单、仿真与评测一体、开放集感知方向 | 依赖 ROS 2/Ubuntu 的重栈不适合当前零依赖运行时；自带 benchmark 不等于救援认证 |
| 安全护栏 | [guardrails-ai/guardrails](https://github.com/guardrails-ai/guardrails) | Apache-2.0 | 7,727★ | 确定性校验优先、验证失败可阻止或转人工 | 文本/结构校验不等于物理安全；不把概率验证器当联锁 |
| 评测 | [UKGovernmentBEIS/inspect_ai](https://github.com/UKGovernmentBEIS/inspect_ai) | MIT | 3,700★ | 任务=数据集+求解器+评分器；轨迹可评分、可复现、可回放 | 不做多模型学术榜单；沙箱不保护真实动作 |
| 评测 | [EleutherAI/lm-evaluation-harness](https://github.com/EleutherAI/lm-evaluation-harness) | MIT | 14,775★ | 固定任务版本、统一指标、原始样本记录 | 静态语言基准不能代替闭环具身评测 |

辅助参考：[ROS-LLM](https://github.com/Auromix/ROS-LLM)（Apache-2.0，835★，最后 push 2023-07-10）当时仍把 Agent 机制、反馈、导航与传感器接口列为待办，这提醒我们“机器人+LLM 概念项目”不等于可依赖组件；[Reflexion 论文/代码](https://github.com/noahshinn/reflexion) 的复现高度依赖模型访问与成本，因此我们把确定性指标与可选 LLM 总结解耦。

## 2. 我们真正吸收到代码里的原则

| 来源模式 | 落地位置 | 具体做法 |
|---|---|---|
| 护栏与工具白名单（Agents SDK / Guardrails） | `tools.py`、`safety.py` | 所有动作经过 allow-list；参数先规范化；`SafetyGovernor` 独立重算地形/风险/电量；被拒动作不碰世界状态；拒绝原因返回大脑 |
| 类型化工具契约（PydanticAI） | `ToolRegistry`、`models.py` | 固定 JSON Schema、严格键集合、整数/字符串长度/区间校验、工具结果统一结构；模型无法提交任意代码或 shell |
| 持久执行与检查点（LangGraph） | `kernel.py`、`memory.py` | 每个决策后写 checkpoint；恢复校验场景版本；simulator 硬约束保证重放不跳步；预算中止的任务可继续 |
| 轨迹与可观测性（Agents SDK / Inspect） | `tracing.py`、`kernel.py`、`server.py` | 完整决策/动作/世界事件链、稳定 call_id、严格语义验证器、实时仪表盘、可回放快照 |
| 分层记忆（Letta） | `memory.py`、`prompts.py` | 当前任务工作记忆（上下文）+ 情景笔记 + 反思检索；检索按场景/任务相关性进入提示；安全规则不进可写记忆 |
| 证据触发反思（Reflexion） | `reflection.py` | 复盘由真实 metrics 与终局原因驱动，写清楚成功/失败条件；可选 LLM 只做总结，不替代确定性事实 |
| 机器人工具化思路（ROSA / RAI） | `server.py`、`ROBOT_INTEGRATION.md` | 动作级语义接口、操作员控制通道、仿真与评测一体、先仿真后硬件；明确没有真机认证 |
| 评测任务化（Inspect / lm-eval） | `benchmark.py`、`tests` | 固定场景定义、同安全约束下对比策略、原始明细 JSON + Markdown + 可重复命令；不报未经验证的“SOTA” |

## 3. 明确拒绝的做法

1. **让模型直接生成并执行代码来控机器人**：smolagents 的代码 Agent 在通用环境很有效，但本地 Python 执行器不是安全边界；本项目把模型输出限定为类型化工具调用。
2. **让模型自己改安全规则/地图真值**：Letta 式可编辑记忆适合通用助手，但在救援场景中安全不变量和世界真值必须只由确定性层维护。
3. **把 LangGraph/检查点当作副作用幂等**：检查点可以恢复状态，但不能自动保证真实世界“已经抛投过”不被重复执行；真机前必须增加 intent/commit 与状态核对，当前只在文档中注明。
4. **把 Guardrails 的文本校验当作急停**：安全护栏是针对文本/结构的，独立硬件联锁不能用概率模型替代。
5. **在没有外部评测的情况下宣称超越所有项目**：我们不把内部贪心基准对比包装成行业 SOTA；当前定位是“在工程完整度、安全边界、可验证性与可展示性上具备与热门 Agent 项目同台展示的能力”，真实影响力需要社区使用、外部评测与真机验证来证明。

## 4. 竞争位置判断（诚实版）

与通用 Agent 框架相比，本项目的**强项**：

- 端到端可跑：同一仓库含模拟环境、可替换大脑、工具/安全内核、持久记忆、CLI、HTTP API、Canvas 仪表盘、严格 trace 校验和评测；
- 安全边界不是系统提示词：安全监督器独立于 LLM，且有对抗性测试、默认离线回退与操作员急停；
- 可复现：核心运行时零第三方依赖、确定性启发式策略与场景、固定基准与对抗扫描全量原始数据、191 项 pytest 测试（本地实测 85% 分支覆盖率）；
- 领域聚焦：检伤优先级、风险规避、返航电量余量、信息增益探索、灾情事件和救援包补给，而非泛化聊天 Agent。

与热门项目的**差距**：

- 生态、社区、集成数量、模型兼容性与真实用户规模远不及 LangGraph、Agents SDK、smolagents 等；
- 核心运行仍只有网格仿真：虽然已有只读 `RobotAdapter` 接口、回放适配器和可选只读 ROS 2 健康适配器（未真机联调、无控制发布），但没有运动/救援执行驱动、没有接入主循环，也没有真实硬件验证和消防/医疗认证；且对抗基准显示当前启发式对观测延迟与定位漂移高度敏感；
- LLM 端到端只用本地脚本化协议替身验证，没有公开的多供应商评测分数与大规模成本数据；
- 内部基准是对自身贪心策略的消融，不是与外部热门项目的横向排名。

因此“可与其他热门代码同台展示的工程完成度”是当前可追求并可验证的目标；“超越现在所有智能体项目”不是本仓库能诚实承诺的结论。

## 5. 参考链接

- [openai-agents-python](https://github.com/openai/openai-agents-python)、[langgraph](https://github.com/langchain-ai/langgraph)、[smolagents](https://github.com/huggingface/smolagents)、[pydantic-ai](https://github.com/pydantic/pydantic-ai)
- [letta](https://github.com/letta-ai/letta)、[reflexion](https://github.com/noahshinn/reflexion)、[Voyager](https://github.com/MineDojo/Voyager)
- [ROSA](https://github.com/nasa-jpl/rosa)、[RAI](https://github.com/RobotecAI/rai)、[ROS-LLM](https://github.com/Auromix/ROS-LLM)
- [guardrails](https://github.com/guardrails-ai/guardrails)、[inspect_ai](https://github.com/UKGovernmentBEIS/inspect_ai)、[lm-evaluation-harness](https://github.com/EleutherAI/lm-evaluation-harness)
