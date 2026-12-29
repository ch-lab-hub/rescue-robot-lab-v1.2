# Roadmap

本路线图按“可验证的下一步”排序；没有承诺日期，也不把未实现能力写成已支持。

## P0 — 让当前仿真智能体更可信

- [ ] **修复对抗仿真暴露的最高优先级失效**：`navigate_to` 在信念位置等于目标时走 `already_there` 早退分支，返回 `ok=True` 且 0 tick 不刷新信念位置，在观测延迟/丢包/定位漂移下导致 9,861 次 `zero_progress_belief_divergence`（`obs_delay_2` 与 `loc_drift_pm1` 完成率均 0%）。需要在工具层增加零进展计数/强制重观测/位置校验机制（保持 `SafetyGovernor` 不变量不变），并用 `scripts/adversarial_sweep.py` 回归验证。
- [ ] 降低运动卡死下的误报：修复 `stuck_motion_accepted`（1,087 次卡死位置不动但 `navigate_to` 报 `ok=True`），并评估定位漂移导致的 `physics_rejected_after_approval`（1,937 次）。
- [ ] 把已可复现的 70 场景扫描（`scripts/robustness_sweep.py`）接入非阻断的夜间/手动任务；查清 `generated_standard_17`、`generated_hard_20` 各 1 次安全否决的触发边界并消除。
- [ ] 为安全监督器加入属性测试/模糊测试（随机地图、随机灾害事件、随机恶意工具参数），验证“未知格/墙/越界/危险格不可进入”与“finish 前置条件”始终成立。
- [ ] 让 trace 支持可签名/哈希链与外部存证选项，明确区分“结构自洽”与“防篡改证据”。
- [ ] 为真实 LLM 供应商建立可选的多模型、多种子评测脚本（不计入默认 CI，避免密钥依赖），记录成功率、预算耗尽率、Token 成本和安全否决率。

## P1 — 真机接口与操作员流程

- [x] 冻结 `RobotAdapter` Protocol 并实现只读适配器软件原型：`ReplayRobotAdapter` 与可选 `RosHealthAdapter`（订阅 `/diagnostics`、电池、定位置信度，不执行移动、零控制发布）。（2026-12-29 完成）
- [ ] 在真实 ROS 2 环境与硬件上对联 `RosHealthAdapter`（核对真实话题名、消息类型、QoS 与协方差→置信度映射），并完成硬件在环影子模式对比与 `docs/BRINGUP.md` 验收。
- [ ] 设计不可逆动作的 intent→commit→sensor-confirm 协议、幂等键和人工审批终端（当前只在威胁模型/真机路线中声明要求）。
- [x] 将 `Observation` 增加单调时钟 `timestamp`、`source`、`confidence`、`expires_at`，并让 `BeliefMap.update()` 对过期/低置信/乱序观测按未知处理（2026-12-29 完成，阈值均标 `[unverified]`）。
- [ ] 在观测侧增加显式的定位丢失/传感器冲突状态位，并让适配器把定位丢失、急停回路状态、传感器冲突映射进只读健康与观测语义；接入 `MissionRunner` 的安全包线转换仍属后续阶段。
- [ ] 实现操作员审批中断 (`interrupt`) 与审批后恢复；当前 Dashboard 只有暂停/继续/急停。

## P2 — 深度与生态

- [ ] 复用历史 Darknet 资产做真正的视觉/生命探测输入适配（需先复核第三方资产授权与模型兼容性），而不是继续用场景内结构化发现。
- [ ] 多机器人协作与通信受限下的任务分配（需要可信通信与更丰富世界模型，当前未设计为多智能体系统）。
- [ ] 可选的外部评估接入（例如按 Inspect AI/OpenAI-compatible eval 思路导出任务与轨迹）和公开第三方对比。
- [ ] 生产级反向代理 + 认证部署示例；把本地 stdlib 服务替换/前置为成熟 ASGI 服务（当前定位本地演示）。

## 已完成（v1.2 基线）

- [x] 目标—工具—记忆—反思闭环运行时，零第三方运行时依赖；
- [x] LLM 工具脑 + 离线效用脑 + 路由降级；
- [x] 独立安全监督器、Operation ControlChannel、每步导航复核；
- [x] SQLite 记忆/检查点/恢复；
- [x] 严格 trace 校验、JSONL、Mission Control 仪表盘；
- [x] 固定消融基准与结果文件；
- [x] 原 C/Web 审计、冻结与处置说明；
- [x] Python 3.11–3.13 CI 配置 + 旧 C 基线构建自检作业。

## 已完成（v1.2 内 2026-12-29 阶段 1 只读增量）

- [x] `RobotAdapter` Protocol（`@runtime_checkable`）与 `ReplayRobotAdapter`、可选只读 `RosHealthAdapter`（核心运行时保持零第三方依赖，`ros` 为可选 extra）；
- [x] `Observation` 新鲜度元数据与 `BeliefMap` 过期/低置信/乱序拒收（退回未知、不填安全、保留已知危险）；
- [x] `AdversarialWorld` 6 类故障注入与 70 场景 × 5 故障配置证伪扫描（公开原始 JSON/Markdown，如实披露 4 类失败模式与未高于基线的项目）；
- [x] `scripts/list_unverified.py` 与 `docs/UNVERIFIED.md` 双向校验接入 CI 和 `make lint`（15 个常量）；
- [x] `docs/BRINGUP.md` 硬件日只读验收清单（8 项）与 AST 代码锚点测试；
- [x] pytest 测试规模 155 → **191**（全绿），mypy strict 35 个源文件零问题。
