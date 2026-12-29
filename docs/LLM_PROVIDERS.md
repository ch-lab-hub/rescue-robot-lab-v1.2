# 接入真实 LLM（OpenAI 兼容协议）

RescueMind 只需要 provider 支持 **Chat Completions + tool calling**。请求由标准库 `urllib` 发出，不绑定任何厂商 SDK。

## 1. 最小配置

```bash
export RESCUEMIND_BRAIN=llm
export RESCUEMIND_LLM_BASE_URL=https://api.openai.com/v1
export RESCUEMIND_LLM_MODEL=<你的模型名>
export RESCUEMIND_LLM_API_KEY=<你的 key>
python -m rescuemind run --scenario warehouse_fire --trace traces/llm-run.jsonl
```

PowerShell：

```powershell
$env:RESCUEMIND_BRAIN = "llm"
$env:RESCUEMIND_LLM_BASE_URL = "https://api.openai.com/v1"
$env:RESCUEMIND_LLM_MODEL = "gpt-4.1-mini"   # 示例，换成账户可用模型
$env:RESCUEMIND_LLM_API_KEY = "sk-..."
python -m rescuemind run --scenario warehouse_fire --trace traces/llm-run.jsonl
```

也可以不改 `RESCUEMIND_BRAIN`，在命令行加 `--brain llm --model <model>`；key 仍只从环境变量读取，避免进入 shell 历史或进程列表。

### 常见 provider 的 base URL / 模型名

| Provider | `RESCUEMIND_LLM_BASE_URL` | 说明 |
|---|---|---|
| OpenAI | `https://api.openai.com/v1` | 模型名以账户可用列表为准；请求 `/v1/chat/completions` |
| DeepSeek | `https://api.deepseek.com` 或 `https://api.deepseek.com/v1` | 模型名以 DeepSeek 文档为准（如 `deepseek-chat`）；必须支持 function/tool calling |
| Ollama（本地） | `http://127.0.0.1:11434/v1` | 任意非空 key 即可；模型需具备工具调用能力；本地吞吐/显存需实测 |
| vLLM / SGLang / LM Studio 等 | 其 OpenAI 兼容根地址（通常以 `/v1` 结尾） | 需打开 tool calling/parser；不同实现兼容性有差异 |

URL 自动拼接规则：以 `/chat/completions` 结尾则原样使用；以 `/v1` 结尾追加 `/chat/completions`；否则追加 `/v1/chat/completions`。非 `http(s)` 地址会在客户端初始化时被拒绝。

## 2. 模型会被要求做什么

- 每轮看到：系统原则 + 一个 JSON 任务状态。状态只含简报（目标、预计人数、基地、自身容量）、信念地图 ASCII、已发现伤员、已知灾害、前沿候选、最近 4 个工具结果、最多 3 条历史记忆；**不含隐藏伤员/隐藏障碍/全图地面真值**。
- 只能调用白名单工具：`navigate_to`、`move`、`rescue_victim`、`charge`、`evacuate`、`wait`、`update_plan`、`remember`、`query_memory`、`finish_mission`。
- 每轮建议 1–3 个调用；可以一次返回“更新计划 + 导航”，但任一调用失败/被拒时，本批次后续调用会被跳过并告知原因。
- 安全监督器会逐项重算并可否决（未知格、风险、返航余量、过早完成等）。被拒后模型必须改计划，重复被拒只消耗决策预算。
- 模型供应商若只返回文本 JSON，RescueMind 会尝试解析兼容形状（`{"tool":...,"arguments":...}` 或 `tool_calls` 列表）；若仍无可用工具调用，会追加一次格式提醒再重试，仍失败则本决策降级到离线启发式。

## 3. 可靠性与降级

| 情况 | 行为 |
|---|---|
| 场景 `comms_outage` 或等价断链（`Observation.comms_up=false`） | 不调用 LLM，直接使用离线脑；`fallback_reason=uplink_down`；通信恢复后重新尝试 LLM |
| 超时 / 网络错误 / 408 / 409 / 425 / 429 / 5xx | 有限次重试（默认 2 次，退避 0.5s 起、上限 8s；遵守数字型 `Retry-After`，上限 10s），仍失败则本决策降级 |
| 400 / 401 / 403 / 404 / 解析错误 / 无工具调用 | 不重试该 HTTP 错误；本轮降级为离线脑，并记录 `llm_error: ...` |
| 错误的工具名/参数 | 由工具注册表拒绝，并作为反馈回到模型；不会执行 |

重试与降级的原因写入 `brain_decision.fallback_reason`，指标里的 `fallbacks` 计数增加；成功响应的 usage 会汇总到 `tokens` 与 `llm_calls`。

## 4. 成本与安全

- `RESCUEMIND_MAX_DECISIONS` 限制调用轮次；`navigate_to(max_steps)` 一次可推进多 tick，减少逐格问模型的开销。
- 响应体上限 4 MB；系统只记录模型返回的 `content`（简短说明）与工具调用，不读取/传播隐藏思维链字段。
- `RESCUEMIND_TRACE_REASONING=false` 可让 trace/仪表盘不存文字推理（仍保留工具调用和结果）。
- `RESCUEMIND_REFLECT_WITH_LLM=true` 会在任务结束后多发一次无工具请求，用于写一条复盘经验；默认关闭以控制成本。
- API key 只发送到配置的 provider URL 的 `Authorization` 头；永远不会写入 trace、SQLite、指标或错误消息（错误体中的 key 会被替换成 `[redacted]`）。
- 你的救援场景/地图描述、信念与工具结果会发送给所配置的 provider；若现场信息敏感，请使用本地模型或符合数据合规要求的部署。

## 5. 验证配置

```bash
python -m rescuemind doctor
# llm 行显示 configured=True 与模型名（不会显示 key）
python -m rescuemind run --scenario night_blackout --brain heuristic --json   # 不依赖网络的离线基线
```

真实 LLM 的手工验证：

```bash
python -m rescuemind run --scenario training_ground --brain llm --trace traces/llm-training.jsonl
python -m rescuemind verify-trace traces/llm-training.jsonl
```

自动化测试中的 LLM 协议验证全部使用本地 mock/scripted client（`tests/test_llm.py`、`tests/test_kernel.py`），不需要也不使用真实 API key。真实 provider 的输出存在随机性，当前仓库不承诺某一模型在所有场景 100% 完成任务。
