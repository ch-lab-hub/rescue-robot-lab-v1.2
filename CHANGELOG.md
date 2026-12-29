# Changelog

本项目遵循语义化版本（`MAJOR.MINOR.PATCH`）。日期使用 UTC。

## [1.2.0] — 2026-12-29

### Added

- 新的 Python 3.11+ 智能体运行时 `rescuemind`（核心运行时零第三方依赖）：
  - `MissionRunner` 目标—工具—记忆—反思闭环，支持决策/步数/无进展预算与持久检查点恢复；
  - OpenAI 兼容的 `LLMBrain` 工具调用（超时、有限重试、响应上限、key 脱敏、JSON 内容兼容解析、强制工具提醒一次）；
  - 确定性 `HeuristicBrain` 离线效用策略（检伤加权、风险加权 A*、信息增益前沿、返航电量约束、脱险/等待/补给）；
  - `SafetyGovernor` 独立安全内核与默认拒绝；操作员暂停/继续/急停 `ControlChannel`；
  - 10 个白名单工具：`navigate_to`、`move`、`rescue_victim`、`charge`、`evacuate`、`wait`、`update_plan`、`remember`、`query_memory`、`finish_mission`；
  - SQLite WAL 记忆（FTS5，不可用时 LIKE 回退）：missions / episodes / reflections / checkpoints；
  - 严格 JSONL trace 记录与语义校验器 `verify_trace`；
  - 本地 Mission Control 仪表盘（Canvas 战争迷雾、计划、思考、遥测、事件流、复盘、历史、暂停/继续/急停）；
  - CLI：`run`、`resume`、`verify-trace`、`scenarios`、`benchmark`、`memory stats|search|checkpoints`、`doctor`、`serve`；
  - 4 个手工场景 + 确定性程序生成场景（含视线限制、风险、残骸、余震、通信中断与火势增长）。
- 155 项 pytest 测试（本地覆盖 84% 分支）、Ruff/mypy 通过、Playwright+Edge 仪表盘端到端验证。
- 固定基准 `benchmarks/results/core-v0.2.{json,md}`：heuristic 12/12，greedy 11/12；并披露 70 场景稳健性扫描的非完美结果。
- `scripts/robustness_sweep.py` 与 `benchmarks/results/robustness-v0.2.json`：70 场景诊断扫描（70/70 完成、0 次高危暴露、2 个场景各 1 次安全否决）。
- 工程化：`pyproject.toml`、Makefile、Dockerfile/compose、pre-commit、Dependabot、Issue/PR 模板、GitHub Actions CI（Python 3.11–3.13 + 旧 C 构建）。
- 完整文档：架构、原代码审计、基准、运维、LLM 接入、威胁模型、真机路线、上游调研、路线图、安全/贡献/行为准则。

**2026-12-29 增量更新（阶段 1 真机前只读准备，版本号仍为 1.2.0）：**

- 冻结只读接口 `RobotAdapter` Protocol（`rescuemind/adapters/base.py`）；`Observation` 增加 `timestamp`/`source`/`confidence`/`expires_at`。
- `BeliefMap.update()` 对过期、低置信、乱序观测拒收，其覆盖区域退回未知而不填补为安全，保留已知危险与位姿。
- 新增 `ReplayRobotAdapter`（JSONL 回放）与可选导入的只读 `RosHealthAdapter`（订阅 `/diagnostics`、电池、定位，零控制话题发布，`ros` extra）。两者 `execute()` 均拒绝。
- 新增对抗仿真 `AdversarialWorld`（延迟、丢包、±1 格漂移、风险过期、BMS 跳变、运动卡死）与 `scripts/adversarial_sweep.py`，产出 `benchmarks/results/adversarial-v0.1.{json,md}`（70 场景 × 5 故障配置 + 基线，如实披露 4 类自信地犯错模式）。
- 新增 `scripts/list_unverified.py` 与 `docs/UNVERIFIED.md`：15 个未实测占位常量 `# [unverified]` 与登记表双向强校验，接入 CI 与 `make lint`。
- 新增硬件日只读验收清单 `docs/BRINGUP.md`（8 项，硬件专属项标注「硬件日才能验证」）及代码锚点自动校验测试。
- 测试规模由 155 增至 **191 项全部通过**（本地实测分支覆盖率 **85%**，mypy 35 个源文件）；`SafetyGovernor` 不变量、`kernel.py` 主循环、10 工具白名单与冻结 C 基线均未改动。
- 全项目文字简介同步：`README.md` 中英文正文（定位、能力表、升级说明、对抗结果表、目录、快速开始、验证快照、诚实边界、文档导航）、`pyproject.toml` 描述、`rescuemind/__init__.py` docstring、`docs/ARCHITECTURE.md`、`docs/ROADMAP.md`（含 P0 零进展修复项）、`docs/UPSTREAM.md`、`docs/BENCHMARKS.md`、`docs/AUDIT.md`（标注初始快照口径）以及 GitHub 仓库 About 简介与 `v1.2` Release 说明全部更新为最新状态。

### Changed

- 顶层 README 重写：明确“当前是仿真运行时，不是真机/认证”，把 C 工程定位为历史规则基线；不再以旧 C 自检 PASS 冒充救援完成。
- 原 C 目录 README 增加“历史基线，非主程序”提示（不改动其冻结自检逻辑）。

### Removed

- 不再把规则状态机、硬编码灾害演示或旧 Web 演示页的随机数称为“AI 智能体”的主能力。

### Fixed（相对旧实现，由新运行时覆盖）

- 决策不再依赖固定 FSM 分支；按目标、观测、效用与模型工具调用动态选择动作；
- 安全不变量由独立安全监督器逐次重算，不再散落在主循环；
- BFS/A* 零步路径与不可达明确区分；
- 伤员生命周期、完成判定、低电量返航余量、操作员接管与路径失效问题在新运行时中有确定契约与测试；
- 日志校验从表面结构检查升级为严格 JSON + 语义配对校验。

### Limitations

- 仅网格仿真与只读接入；ROS 2 适配器仅订阅健康/定位且未在真机联调，无运动执行驱动、无硬件安全认证。
- LLM 端到端自动化验证使用本地脚本化协议替身；未提供真实供应商的大规模质量/成本榜单。
- 真实 LLM 的文字推理可能包含不准确内容（仅展示，不具安全权限）；trace 无签名/防篡改保证。
- 本地 70 场景生成扫描（非固定 CI 用例）全部完成且 0 次高危暴露，但 `generated_standard_17` 与 `generated_hard_20` 各有 1 次安全否决；尚无真实 LLM 多供应商质量榜单。
- Dashboard 无认证，仅适合本地使用；C 旧工程及其第三方资产作为历史基线保留。

## 原始基线 — e0d60d7

原始仓库为 C99 规则驱动仿真器、Darknet YOLOv3-tiny 视觉演示与 Web 回放页面；本轮审计保留在 `docs/AUDIT.md`。未修改原始基线快照，不将其计入新运行时能力。
