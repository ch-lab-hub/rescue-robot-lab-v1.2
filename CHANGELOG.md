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

- 仅网格仿真；没有 ROS 2/真机适配器或硬件安全认证。
- LLM 端到端自动化验证使用本地脚本化协议替身；未提供真实供应商的大规模质量/成本榜单。
- 真实 LLM 的文字推理可能包含不准确内容（仅展示，不具安全权限）；trace 无签名/防篡改保证。
- 本地 70 场景生成扫描（非固定 CI 用例）全部完成且 0 次高危暴露，但 `generated_standard_17` 与 `generated_hard_20` 各有 1 次安全否决；尚无真实 LLM 多供应商质量榜单。
- Dashboard 无认证，仅适合本地使用；C 旧工程及其第三方资产作为历史基线保留。

## 原始基线 — e0d60d7

原始仓库为 C99 规则驱动仿真器、Darknet YOLOv3-tiny 视觉演示与 Web 回放页面；本轮审计保留在 `docs/AUDIT.md`。未修改原始基线快照，不将其计入新运行时能力。
