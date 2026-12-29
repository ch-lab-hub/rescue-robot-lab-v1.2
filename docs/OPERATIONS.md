# 运行、观测与运维手册

## 1. 环境要求

- Python **3.11+**（本地验证 3.15；CI 设计覆盖 3.11–3.13）。
- 核心运行时**没有第三方依赖**；开发工具（pytest / ruff / mypy / coverage）通过 `[dev]` 安装。
- 仪表盘只依赖现代浏览器（Canvas 2D、fetch）；不需要 Node 构建步骤（Node 仅用于 CI 的 JS 语法检查）。
- C 旧基线另行需要 MinGW-w64 GCC + make，见 `rescue_agent/README.md`；它不是运行 Python 智能体的前提。

## 2. 安装与第一次运行

```bash
python -m pip install -e ".[dev]"     # 开发安装（可选）
python -m rescuemind doctor           # 检查 Python/SQLite/场景/资源/LLM 配置
python -m rescuemind run --scenario training_ground --brain heuristic --trace traces/demo.jsonl
python -m rescuemind verify-trace traces/demo.jsonl
```

不安装也可在仓库根目录用 `python -m rescuemind ...`（根目录即 Python 搜索路径）；否则先安装或设置 `PYTHONPATH`。

## 3. CLI 速查

```text
rescuemind run [--scenario NAME|--generate training|standard|hard [--seed N]]
               [--brain auto|heuristic|llm] [--trace PATH] [--memory PATH]
               [--max-decisions N] [--stall-ticks N] [--json] [--quiet]
rescuemind resume MISSION_ID [--trace PATH] [--memory PATH] [--brain ...] [--json]
rescuemind verify-trace PATH [--json]
rescuemind scenarios [NAME] [--json]
rescuemind benchmark [--seeds ...] [--builtins/--no-builtins] [--generated/--no-generated]
                     [--difficulty ...] [--policies heuristic greedy]
                     [--json-out PATH] [--markdown-out PATH] [--json]
rescuemind memory stats|search QUERY|checkpoints [--memory PATH] [--json]
rescuemind doctor [--json]
rescuemind serve [--host 127.0.0.1] [--port 8080] [--open]
                 [--auto-start SCENARIO] [--auto-brain auto|heuristic|llm]
                 [--step-delay SECONDS] [--memory PATH] [--model MODEL] [--base-url URL]
```

- **退出码**：`0` 任务完成 / 命令成功；`2` 任务被中止（预算、急停、脑错误等）或配置/输入错误；`130` 中断。
- `--json` 让 `run`/`resume` 只输出一行可解析的完整指标 JSON；`--quiet` 只抑制实时事件输出，最终摘要仍打印。
- Windows PowerShell 5.1 的 `>` 重定向会默认写成 UTF-16（带 BOM）；把 JSON 交给其他工具时请用 PowerShell 7，或改用 `... --json | Out-File -Encoding utf8 result.json`。
- `--step-delay` 仅用于演示/仪表盘节奏；默认 CLI 无人工延时。
- `--brain auto`：配置了 LLM 就用 LLM，否则离线效用规划。未配置却显式 `--brain llm` 会在启动前报错，不会静默退化。
- 未知 CLI 选项由 argparse 拒绝；不存在“忽略未知参数”的旧行为。

## 4. 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RESCUEMIND_BRAIN` | `auto` | `auto` / `heuristic` / `llm` |
| `RESCUEMIND_LLM_BASE_URL` | `https://api.openai.com/v1` | OpenAI 兼容 provider 根地址 |
| `RESCUEMIND_LLM_API_KEY` | 未设置 | API key；只从环境读取，不放入日志或 trace |
| `RESCUEMIND_LLM_MODEL` | 未设置 | 模型名；必须与 key 同时设置才视为已配置 |
| `RESCUEMIND_LLM_TIMEOUT` | `60` | 单次 HTTP 请求超时，1–600 秒 |
| `RESCUEMIND_LLM_TEMPERATURE` | `0.1` | 0–2 |
| `RESCUEMIND_LLM_MAX_RETRIES` | `2` | 0–5；仅可重试错误 |
| `RESCUEMIND_MAX_DECISIONS` | `80` | 1–1000；工具调用批次按一次决策计 |
| `RESCUEMIND_STALL_TICKS` | `50` | 5–500；无新探明格/救援/补给的 tick 上限 |
| `RESCUEMIND_REFLECT_WITH_LLM` | `false` | 结束后是否额外调用 LLM 生成复盘（增加一次模型调用） |
| `RESCUEMIND_TRACE_REASONING` | `true` | 是否把模型/策略的文字说明写入 trace 与快照 |
| `RESCUEMIND_LOG_OBSERVATIONS` | `false` | 是否额外写 observation 事件（排查用，trace 更大） |
| `RESCUEMIND_MEMORY_DB` | `~/.rescuemind/memory.sqlite3` | SQLite 路径；`RESCUEMIND_MEMORY_DB=:memory:` 可用于临时实验 |

PowerShell 示例：

```powershell
$env:RESCUEMIND_BRAIN = "llm"
$env:RESCUEMIND_LLM_BASE_URL = "https://api.deepseek.com"
$env:RESCUEMIND_LLM_MODEL = "deepseek-chat"
$env:RESCUEMIND_LLM_API_KEY = "sk-..."   # 不要提交到仓库
python -m rescuemind run --scenario night_blackout
```

## 5. Trace 与回放证据

- `--trace PATH` 每次以新文件写入（`w`，每次运行自包含）；事件包含 `schema/seq/t_ms/timestamp/tick/type/mission_id/run_id/data`。
- `rescuemind verify-trace PATH` 做严格结构 + 配对校验，不是只看 JSON 是否合法。常见失败原因：seq 不连续、事件在 `mission_finished` 后、被安全拒绝却 ok=true、call_id 与计划不匹配、时间/tick 倒退。
- trace 可能包含模型生成的文字说明（`thought`）和完整决策上下文；分享前请检查是否包含敏感内容。设置 `RESCUEMIND_TRACE_REASONING=false` 可隐藏文字推理。
- 内存中的 UI 事件只保留最近 180 条，用于实时展示；完整审计以 trace 文件为准。

## 6. 记忆与检查点

- 默认 SQLite 文件：`~/.rescuemind/memory.sqlite3`（Windows 为 `C:\Users\<you>\.rescuemind\memory.sqlite3`）。启用 WAL 与 `busy_timeout`，支持服务线程与 HTTP API 并发访问。
- 每任务结束写入 `missions` 指标与 `reflections` 经验；`remember` 工具写入 `episodes`；`query_memory`/内核上下文构造时检索相关经验。
- `memory checkpoints` 列出可恢复任务。中止的任务保留最近一次决策后的检查点；完成的会删除。
- 备份：最稳妥是先停止写入（停止服务/等待任务结束），再复制 `memory.sqlite3`（如存在 `-wal`/`-shm` 一并复制）或使用 SQLite 在线备份 API。不要只复制主文件而不含 WAL 却声称是完整备份。
- 清理检查点：`sqlite3` 手动删除对应 `checkpoints` 行，或通过 Python 调用 `MemoryStore.delete_checkpoint()`；没有提供危险的“一键清空”CLI。
- 检查点格式有 `version`；损坏或版本不兼容会被拒绝，不会静默当作新任务。

## 7. 反例：预算中止后恢复

```bash
python -m rescuemind run --scenario training_ground --max-decisions 4 --json --trace traces/part1.jsonl
# 退出码 2，输出 status=aborted / finish_reason=decision_budget_exhausted
python -m rescuemind memory checkpoints
python -m rescuemind resume <MISSION_ID> --trace traces/part2.jsonl --json
python -m rescuemind verify-trace traces/part2.jsonl
```

恢复后的 trace 以 `mission_resumed` 开始，`mission_id` 不变、`run_id` 为新值；恢复前会校验场景定义一致。

## 8. 本地 Mission Control

```bash
python -m rescuemind serve --open
# 或指定内存数据库/自动启动：
python -m rescuemind serve --port 8080 --auto-start warehouse_fire --auto-brain heuristic --step-delay 0.25
```

- 默认只监听 `127.0.0.1:8080`。页面提供场景/大脑选择、启动、暂停、继续、急停、实时地图/信念、计划与思考、遥测、事件流、复盘、历史任务。
- `--auto-start` 只接受内置场景名；也可在页面选择程序生成的 `generated_standard_1..4`。API 支持 `generated_<difficulty>_<seed>`。
- `--step-delay` 只影响每个决策批次之间的演示停顿，不改变安全/预算判定。
- API 摘要：
  - `GET /api/health`、`/api/config`、`/api/state`、`/api/missions?limit=20`
  - `POST /api/missions/start`：`{"scenario": "...", "brain": "auto|heuristic|llm", "max_decisions": 可选}`
  - `POST /api/control`：`{"action": "pause|resume|estop"}`
- **无身份认证**：默认 loopback + Host 校验；如果 `--host 0.0.0.0`，仅应放在带认证/TLS 的反向代理后。不要将 8080 直接映射到公网。
- 无 CORS 通配；POST 只接受 `application/json`，请求体上限 64 KiB。浏览器端严格 CSP，无内联脚本/样式。
- `Dockerfile`/`compose.yaml` 可容器化运行；`compose` 只映射到 `127.0.0.1:8080`，数据卷 `/data`。不要把 API key 写进镜像或 compose 文件，使用环境变量/宿主 secret 管理。
- Windows 上如遇端口占用，用 `--port 8081`；仪表盘连接失败时不会影响后台正在运行的任务（观察者异常被隔离）。

## 9. 开发质量门禁

```bash
python -m pytest -q
python -m pytest --cov=rescuemind --cov-report=term-missing
python -m ruff check rescuemind tests
python -m ruff format --check rescuemind tests
python -m mypy rescuemind
node --check rescuemind/webui/app.js
```

`make check` 等价于 lint + typecheck + coverage。CI 另运行 CLI 冒烟测试、严格 trace 校验与旧 C 工程构建自检。

## 10. 常见问题

| 现象 | 处理 |
|---|---|
| `No module named rescuemind` | 在仓库根目录运行，或 `pip install -e .` / 设置 `PYTHONPATH` |
| 显式 `--brain llm` 报缺少 key/model | 同时设置 `RESCUEMIND_LLM_API_KEY` 与 `RESCUEMIND_LLM_MODEL`，或改用 `auto`/`heuristic` |
| Provider 报 HTTP 400/401 | 检查 base URL、模型名、额度与 key；只有可重试状态会重试，错误消息已脱敏 |
| 任务在 `decision_budget_exhausted` 中止 | 查看 trace 中的 `safety_decision`/`tool_rejected`；必要时调高预算或修复策略，不要关闭安全内核 |
| `verify_trace` 失败 | 读出报错行号；常见是手改了 trace 或合并了两个运行文件；每次 run 要用独立 trace 路径 |
| `memory` 的 FTS5 不可用 | `doctor` 会显示 `FTS5=no (LIKE fallback)`；功能仍可用，只是检索为子串匹配 |
| 旧 Web 页面/旧 C 程序问题 | 参考 `AUDIT.md`；主产品已迁移到 Python 运行时，旧 C 仅作冻结基线 |
