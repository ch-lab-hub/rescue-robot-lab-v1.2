# 原仓库代码审计与处置报告

> 审计对象：原始 `ch-lab-hub/rescue-robot-lab` 的 C99 仿真器与 Web 附件（commit `e0d60d7`）。
> 审计日期：2026-12-29。审计方式：源码逐行阅读 + 本地 MinGW-w64（GCC 16.2 / GNU Make 4.4.1）实际编译与运行。
> 处置结论：**不继续把 C 工程当作“AI 智能体”修补**。它保留为可复现的规则驱动基线；新的 `rescuemind` Python 运行时从零实现真正的目标—工具—记忆—反思闭环，并逐项覆盖下表中的根因。

## 1. 原基线实测结果

原始 C 工程在当前环境可以编译并通过它自己的自检，但“PASS”不等于完成救援：

```text
$ make
gcc ... -o build/rescue_agent.exe
gcc ... -o build/vision_test.exe

$ build/rescue_agent.exe --fsm-test      -> FSMTEST PASS cases=7
$ build/rescue_agent.exe --hal-test      -> HALTEST PASS actions=5 init=0 estop=0
$ build/vision_test.exe                  -> 3 个用例，通过 3 个
$ build/rescue_agent.exe --selftest --report build/run-baseline.jsonl
  ...
  已探索比例：83%  |  剩余被困人员：0 名  |  还有未知区域待探索
  运行回合：103
  成功获救：1 人
  退出原因：电量耗尽
  最终电量：0
  SELFTEST PASS rounds=103 rescued=1 battery=0
$ build/rescue_agent.exe --report-check build/run-baseline.jsonl
  REPORTCHECK PASS records=112
```

关键事实：`SELFTEST PASS` 只检查了“没有超过 1000 回合、状态在枚举范围内”，所以**电量耗尽、只救出 1 人、仍有未知区域时也打印 PASS**。这正是原项目最需要被指出的问题：测试把“程序没崩”伪装成了“任务成功”。

## 2. P0 问题（阻断“自主救援”与“真实智能体”定位）

| 编号 | 问题 | 证据 | 影响 | 新运行时处置 |
|---|---|---|---|---|
| P0-1 | 决策本质是写死状态机：巡逻→继续去前沿，发现人→前往→施救→回巡逻，`AUTONOMY_SMART/ARCH` 只有常量 | [`main.c:273-278`](../rescue_agent/main.c#L273-L278)、[`decision.c:331-491`](../rescue_agent/decision.c#L331-L491)、[`autonomy.h:22-32`](../rescue_agent/autonomy.h#L22-L32) | 不是目标驱动规划，没有规划/反思/记忆，不能算“真正的 AI 智能体” | 由 `MissionRunner` + 可替换 `Brain` 取代：LLM 工具调用或离线效用规划；安全规则只留在独立 `SafetyGovernor`，不再冒充智能 |
| P0-2 | 自检成功条件过弱，且完成条件写错 | [`main.c:466-475`](../rescue_agent/main.c#L466-L475)、[`main.c:783-830`](../rescue_agent/main.c#L783-L830)；`rescued > 0 && remaining_victims() == 0` 对“0 伤员”任务会判失败 | PASS 掩盖失败；无法据此做回归门禁 | `RunMetrics.status/reason` 必须由环境真实终局产生；测试断言 rescued==expected、返回基地、零风险暴露、trace 可验证 |
| P0-3 | 视觉发现、地图标记与“已救出”生命周期分裂；场景照片只有走到当前格才会推理 | [`perception.c:360-444`](../rescue_agent/perception.c#L360-L444)；`data/scene_5_5.jpg`、`data/scene_12_12.jpg` 在基线中未被救出；当前格被刻意跳过以免 `BFS(start==goal)` 误判 | 隐藏伤员显示“剩余 0”；离开 >3 格可能漏救；成功不可验证 | 观测与信念分离；`BeliefMap` 只由 `Observation` 更新；获救必须满足环境前置条件并同步消除信念中的伤员；目标是否完成由环境确认 |
| P0-4 | 低电量规则不看回程实际代价，BFS 寻路失败时返航无降级 | [`decision.c:333-354`](../rescue_agent/decision.c#L333-L354)、[`main.c:655-721`](../rescue_agent/main.c#L655-L721)；基线 0 电停在 (7,7) | 能回到基地靠运气；电量/路线稍变即困死 | 安全内核按“目标去程 + 任务耗电 + 安全返程 + 余量”逐步复核；`navigate_to` 每步重新授权，保留返航余量；无法返航时提前拒绝 |
| P0-5 | 人工接管、撤离和路径缓存缺少统一状态迁移：PATROL 下启动撤离时 state 不变，旧路径不清；撤离/命令/watchdog 触发的状态变化不一定写 `state_change`；`RETURN` 忽略新发现伤员 | [`main.c:556-580`](../rescue_agent/main.c#L556-L580)、[`decision.c:369-394`](../rescue_agent/decision.c#L369-L394)、[`decision.c:452-475`](../rescue_agent/decision.c#L452-L475) | 操作员接管后旧路径继续执行；日志与真实状态不一致；二次灾害/救援中可能执行过期计划 | 控制信道为单一锁存状态源；暂停/急停/停止由安全内核每一步复核；路线在每次宏观调用中重算；操作员事件和工具调用全部进 trace |
| P0-6 | BFS 的 `start == goal` 返回 0，与“不可达”同值；头文件却称路径含起点 | [`decision.c:114-165`](../rescue_agent/decision.c#L114-L165)、[`decision.h:27-35`](../rescue_agent/decision.h#L27-L35) | 调用方需要靠“跳过脚下目标”等补丁规避，产生漏检/循环 | `PathPlan | None` 明确区分“零步成功”与“不可达”；A* 对零长度路径返回空路径计划；有专门单测 |

## 3. P1 问题（安全、可靠性与可验证性）

| 编号 | 问题 | 证据 | 新运行时对应处置 |
|---|---|---|---|
| P1-1 | 连续失败/看门狗只比较模型坐标，不能代表轮速/里程计；自检和按键测试模式也可能被 watchdog 自动急停或无限循环 | [`main.c:443-444`](../rescue_agent/main.c#L443-L444)、[`main.c:750-774`](../rescue_agent/main.c#L750-L774) | 显式的 step/decision/no-progress 预算与终局原因；真实硬件看门狗留在适配层（尚未实现），文档不夸大 |
| P1-2 | 视觉加载/打开失败返回 0 且写入已检查表；`person` 类别缺失后只警告一次并永久按无人处理 | [`perception.c:242-263`](../rescue_agent/perception.c#L242-L263)、[`perception.c:379-415`](../rescue_agent/perception.c#L379-L415) | 观测有明确 `terrain/risk/victim` 类型与可见范围；失败不伪装成“观察成功”；LLM 只能使用结构化观测 |
| P1-3 | `report_init` 第二次调用前不关闭旧文件；写入失败时 `seq` 已自增；校验器只做括号/关键字段/seq 的表面检查，允许 `payload:null` 或字段藏在 payload 里；样本 `r.jsonl` 自身不合规 | [`report.c:127-145`](../rescue_agent/report.c#L127-L145)、[`report.c:158-201`](../rescue_agent/report.c#L158-L201)、[`report.c:212-364`](../rescue_agent/report.c#L212-L364)、[`docs/samples/r.jsonl`](../rescue_agent/docs/samples/r.jsonl) | 新 trace 用严格 JSON + schema 校验 + 事件配对状态机；`verify_trace` 检查 seq/t_ms/tick/动作三阶段/安全否决一致性/tool_id 绑定 |
| P1-4 | `mission_begin` 是进程级单例，ID 只取开机毫秒低 32 位；无 reset；手动模式不进入暂停态；结束条件依赖 `rescued>0` | [`mission.c:18-39`](../rescue_agent/mission.c#L18-L39)、[`main.c:508-512`](../rescue_agent/main.c#L508-L512) | 任务 ID 为 UUID 后缀；`MissionRunner` 可实例化、可 checkpoint 恢复；控制状态显式建模 |
| P1-5 | 前沿/安全格寻路缺起点越界校验；静态 BFS 缓冲区不可重入；全局地图/状态不能并行测试 | [`decision.c:200-276`](../rescue_agent/decision.c#L200-L276)、[`decision.c:287-329`](../rescue_agent/decision.c#L287-L329) | 纯函数规划；Belief/World/安全内核可独立测试；`tests` 中覆盖边界、未知格、风险权重与 BFS/A* 特例 |
| P1-6 | 后端挂载保存调用方裸指针；切换时先关闭旧后端再初始化新后端，失败不回滚；`shutdown` 重复调用并不幂等；`action_stop` 未真正使用 | [`execution.c:85-111`](../rescue_agent/execution.c#L85-L111)、[`execution.c:194-221`](../rescue_agent/execution.c#L194-L221)、[`execution.h:51-59`](../rescue_agent/execution.h#L51-L59) | 新工具层为纯值接口 + 环境硬约束；硬件适配需要另行实现并单独审计（见 `ROBOT_INTEGRATION.md`） |
| P1-7 | 旧 Web SSE 桥只按 `size < offset` 判断日志重写，快速重跑且新文件更大时会丢前缀；半行会先推给客户端并推进 offset；桥接允许 `Access-Control-Allow-Origin: *` | [`tools/log_bridge.py:45-73`](../rescue_agent/tools/log_bridge.py#L45-L73)、[`tools/log_bridge.py:76-80`](../rescue_agent/tools/log_bridge.py#L76-L80) | 新仪表盘为同源轮询 API，`connect-src 'self'`，无 CORS 通配；JSON API 不暴露任意文件路径 |
| P1-8 | 旧 Web 启动脚本用默认 `http.server`，绑定全部网卡并提供整个 `rescue_agent` 目录；日志解析/状态存储对缺失字段缺少防护，只覆盖部分事件；演示页含随机数伪装 AI | [`web/start_web.bat:20-21`](../rescue_agent/web/start_web.bat#L20-L21)、[`web/js/state-store.js:78-100`](../rescue_agent/web/js/state-store.js#L78-L100)、[`web/demo.html:277`](../rescue_agent/web/demo.html#L277) | 新服务默认只绑定 `127.0.0.1`，做 Host 校验、CSP、静态白名单、请求体上限；所有 DOM 文本用 `textContent`；删除了“随机假 AI”叙事 |

## 4. P2 与工程化问题

- 构建系统的 `make test` 只运行视觉检测，不运行 FSM/HAL/日志校验；`PLATFORM=linux` 仍使用 cmd 语法与 x86 静态库，不能当作真正的跨平台构建（[`build/Makefile:21-69`](../rescue_agent/build/Makefile#L21-L69)）。
- `platform_linux.c` 仅注册 `atexit` 恢复终端，收到 `SIGINT` 等信号时可能不恢复终端状态。
- 视觉权重、示例照片与 Darknet 静态库是历史第三方资产；本轮没有重新分发新模型，也没有声称已清理这些资产的授权链。见 `THIRD_PARTY_NOTICES.md`。
- 旧文档把 103 回合电量耗尽视为基线预期，把“未实现级别 2/3”写进 README；这会误导读者。顶层 README 已重写，C 目录 README 顶部已加“历史基线”提示。

## 5. 保留与弃用决定

**保留**

- `rescue_agent/` 的 C99 代码与 `rescue_baseline/` 黄金输出，作为历史对照与可复现实验材料；CI 中保留独立构建与原自检作业。
- C 工程中值得肯定的工程思路：模块化分层、HAL 后端抽象方向、JSON Lines 事件风格、离线自检/日志反证测试思想。

**不再承担主产品职责**

- 不继续在 C 状态机上叠加“智能体”叙事，也不通过新增 `if/else` 假装 LLM 自主性。所有智能化、工具调用、记忆、反思、评测、安全否决与仪表盘由 `rescuemind/` 提供。
- 旧 C Web 前端不再作为主仪表盘文档入口；新入口是 `python -m rescuemind serve`（见 `OPERATIONS.md`）。

## 6. 回归门禁

v1.2 初始发布快照的可执行验证（2026-12-29、阶段 1 只读接口增量之前的历史记录；当前 191 项测试 / 85% 分支覆盖率见根目录 `README.md`）：

```text
python -m pytest -q                     -> 155 passed
coverage                                 -> 84% (branch coverage)
python -m ruff check rescuemind tests   -> All checks passed
python -m mypy rescuemind               -> Success: no issues found in 30 source files
node --check rescuemind/webui/app.js    -> exit 0
python -m rescuemind doctor             -> PASS
Playwright + Edge 浏览器控制测试          -> 自动任务完成、暂停冻结、恢复、急停、移动端无横向溢出、控制台零错误
```

任何把旧 C 代码重新描述为“真正 AI 智能体”“真机可用”的修改都应先通过本审计的整改项与新增回归测试，而不是只改 README。
