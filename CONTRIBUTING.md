# Contributing to RescueMind

感谢你愿意改进这个项目。我们欢迎 bug 修复、测试、场景、安全审查、仪表盘可用性、文档与真机适配研究；但**安全边界、可追溯性与诚实表述**优先于功能数量。

## 开发环境

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python -m ruff check rescuemind tests
python -m ruff format --check rescuemind tests
python -m mypy rescuemind
node --check rescuemind/webui/app.js
python -m rescuemind doctor
```

可选：`pre-commit install` 使用仓库根 `.pre-commit-config.yaml`；浏览器端验证可以安装 Playwright 并使用本机 Edge/Chromium（不是运行时依赖）。

## 必须遵守的设计约束

1. **安全必须由代码强制，不能只写在提示词里。** 新动作/新工具必须同时更新：
   - `ToolRegistry` 的 schema 与参数校验；
   - `SafetyGovernor` 的独立前置条件与每步复核；
   - `ToolExecutor` 的环境前置检查；
   - 测试（包括拒绝路径与对抗性输入）。
2. **大脑不得读取 `GridWorld` 真值。** 新策略只能拿到 `BrainContext`/`BeliefMap`；不要为了“让模型更聪明”把隐藏伤员、真实墙体或未来事件塞进提示。
3. **不允许任意代码/命令执行作为工具。** 不要添加 `shell`、`eval`、任意 HTTP/文件写入类工具；模型只能调用明确的白名单动作。
4. **所有状态迁移与外部动作必须可追溯。** 新事件类型需加入 `TRACE_TYPES`、严格校验器、UI 格式化与测试；不得破坏“计划—请求—安全裁决—结果”的配对。
5. **检查点/恢复不能绕过预算。** 新状态字段要进 `checkpoint_state()` 与 `_init_from_checkpoint()`，并测试 resume 后指标/预算/安全约束仍正确。
6. **文档声明必须匹配事实。** 未在真机验证就不能写“真机可用/已认证”；基准对比要说明基线、样本数、预算与限制，保留失败样本。

## 提交前检查清单

- [ ] 新增/修改行为有成功与失败路径测试；总测试与覆盖率不倒退。
- [ ] `ruff check`、`ruff format --check`、`mypy`、pytest 全通过（必要时运行 `make check`）。
- [ ] 修改仪表盘时：用浏览器实际打开并检查控制台错误、桌面与窄屏布局、CSP 下无内联脚本；不要用 `innerHTML` 渲染任何来自服务端/模型的文本。
- [ ] 修改 C 基线时请明确它是冻结历史基线；不要改动 `rescue_baseline/` 快照而不更新审计说明，也不要复制旧 C 的缺陷。
- [ ] 新依赖：运行时默认零依赖原则；若确需依赖，请先开 issue 讨论并更新许可证/安全说明。
- [ ] PR 描述写清风险、测试证据与回滚方式；涉及安全内核变更时请单独标出并请维护者重点审查。

## 新增场景

- 手工场景放在 `rescuemind/scenarios/`，使用已有 JSON schema；`Scenario.validate()` 会检查坐标、重复 ID/位置、基地安全、静态可达性以及计划坍塌后的可达性。
- 程序生成场景要保持确定性（同 seed 同输出）并验证可达性；不要通过移除验证规则让不可解场景通过。

## 新增大脑/策略

- 实现 `BaseBrain` 协议（`name` + `decide(context) -> BrainResponse`），只返回工具调用/计划文本。
- 在 `BrainRouter` 中纳入降级与明确配置；不要把安全逻辑复制到大脑里，否则它仍会被 `SafetyGovernor` 重算，造成规则漂移。
- 补充基准或评测脚本时，不要伪造外部 SOTA 对比；先固定可复现环境与预算。

## 安全披露

发现安全漏洞请勿开公开 issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## 社区行为

参与本项目即表示同意遵守 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。
