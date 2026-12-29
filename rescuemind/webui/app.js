"use strict";

const TERMINAL = new Set(["completed", "aborted", "failed"]);

const STATUS_LABELS = {
  running: "执行中",
  paused: "已暂停",
  completed: "任务完成",
  aborted: "已中止",
  failed: "执行失败",
};

const BRAIN_LABELS = {
  auto: "自动选择",
  heuristic: "本地效用规划",
  llm: "LLM 工具智能体",
  greedy: "贪心基线",
};

const TOOL_LABELS = {
  navigate_to: "导航",
  move: "单步移动",
  rescue_victim: "施救",
  charge: "补给",
  evacuate: "紧急撤离",
  wait: "等待",
  update_plan: "更新计划",
  remember: "写入记忆",
  query_memory: "检索记忆",
  finish_mission: "收尾",
};

const HAZARD_LABELS = {
  fire: "火情",
  collapse: "坍塌",
  aftershock: "余震",
};

const REASON_LABELS = {
  all_survivors_rescued: "全部获救并返回基地",
  step_budget_exhausted: "模拟时钟耗尽",
  decision_budget_exhausted: "决策预算耗尽",
  no_progress: "无进展保护触发",
  operator_estop: "操作员急停",
  operator_stop: "操作员停止",
  operator_interrupt: "运行被中断",
  brain_error: "决策脑错误",
  brain_no_action: "决策脑未返回动作",
  internal_error: "内部错误",
};

const TRIAGE_COLORS = {
  1: "#7fe3ca",
  2: "#8fd4ff",
  3: "#ffd166",
  4: "#ff9f5a",
  5: "#ff6b63",
};

const state = {
  config: null,
  service: null,
  snapshot: null,
  missions: [],
  hoverCell: null,
  mapGeom: null,
  inFlight: false,
  starting: false,
  previewDirty: false,
  lastEventSignature: "",
  lastHistorySignature: "",
  lastCompletionKey: "",
  mapAnimating: false,
};

const $ = (id) => document.getElementById(id);

function createEl(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function brainLabel(value) {
  return BRAIN_LABELS[value] || value || "—";
}

function toolLabel(value) {
  return TOOL_LABELS[value] || value || "工具";
}

function scenarioTitle(name) {
  if (state.config) {
    const found = state.config.scenarios.find((item) => item.name === name);
    if (found) return found.title;
  }
  const generated = /^generated_(training|standard|hard)_(\d+)$/.exec(name || "");
  if (generated) {
    const map = { training: "训练", standard: "标准", hard: "高危" };
    return `生成${map[generated[1]] || ""}场景 #${generated[2]}`;
  }
  return name || "未知场景";
}

function scenarioDescription(name) {
  if (state.config) {
    const found = state.config.scenarios.find((item) => item.name === name);
    if (found) return found.description;
  }
  const generated = /^generated_(training|standard|hard)_(\d+)$/.exec(name || "");
  if (generated) {
    return "程序生成的坍塌街区：含未知障碍、观测风险区、多名被困人员及间歇性上行链路中断。";
  }
  return "等待任务配置。";
}

function formatDuration(ms) {
  const value = Math.max(0, Number(ms) || 0);
  if (value < 60000) return `${(value / 1000).toFixed(1)}s`;
  const minutes = Math.floor(value / 60000);
  const seconds = Math.floor((value % 60000) / 1000);
  return `${minutes}m ${String(seconds).padStart(2, "0")}s`;
}

function formatRelative(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const diff = Math.max(0, Date.now() - date.getTime());
  if (diff < 45000) return "刚刚";
  if (diff < 3600000) return `${Math.floor(diff / 60000)} 分钟前`;
  if (diff < 86400000) return `${Math.floor(diff / 3600000)} 小时前`;
  return date.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
}

async function api(path, options = {}) {
  const init = { method: options.method || "GET", headers: { Accept: "application/json" } };
  if (options.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    throw new Error("无法连接本地 Mission Control 服务");
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch (error) {
    payload = null;
  }
  if (!response.ok) {
    const message = payload && payload.error && payload.error.message
      ? payload.error.message
      : `请求失败 (${response.status})`;
    throw new Error(message);
  }
  return payload;
}

function setConnection(kind, text) {
  const node = $("connection");
  node.classList.remove("is-online", "is-offline", "is-waiting");
  node.classList.add(`is-${kind}`);
  $("connection-text").textContent = text;
}

function setHint(text, tone) {
  const node = $("action-hint");
  node.textContent = text;
  node.classList.toggle("is-error", tone === "error");
  node.classList.toggle("is-success", tone === "success");
}

function isRunning() {
  return Boolean(state.service && state.service.running && state.snapshot && !TERMINAL.has(state.snapshot.status));
}

function currentScenarioName() {
  return $("scenario-select").value || "training_ground";
}

function ensureScenarioOption(name) {
  const select = $("scenario-select");
  const exists = Array.from(select.options).some((option) => option.value === name);
  if (!exists) {
    const group = select.querySelector('optgroup[data-group="snapshot"]');
    const option = new Option(scenarioTitle(name), name);
    if (group) {
      group.hidden = false;
      group.appendChild(option);
    }
    else select.appendChild(option);
  }
}

function populateScenarios() {
  const select = $("scenario-select");
  const previous = select.value;
  select.textContent = "";
  const handcrafted = createEl("optgroup");
  handcrafted.label = "手工场景";
  handcrafted.dataset.group = "builtin";
  for (const item of state.config.scenarios) {
    const option = new Option(`${item.title} · ${item.expected_victims} 人`, item.name);
    handcrafted.appendChild(option);
  }
  select.appendChild(handcrafted);
  const generated = createEl("optgroup");
  generated.label = "程序生成";
  generated.dataset.group = "generated";
  for (let seed = 1; seed <= 4; seed += 1) {
    generated.appendChild(new Option(`生成标准场景 #${seed} · 4 人`, `generated_standard_${seed}`));
  }
  select.appendChild(generated);
  const snapshotGroup = createEl("optgroup");
  snapshotGroup.label = "当前任务";
  snapshotGroup.dataset.group = "snapshot";
  snapshotGroup.hidden = true;
  select.appendChild(snapshotGroup);
  const preferred = previous || (Array.from(select.options).some((option) => option.value === "warehouse_fire") ? "warehouse_fire" : state.config.scenarios[0]?.name);
  if (preferred) select.value = preferred;
}

function populateBrains() {
  const select = $("brain-select");
  select.textContent = "";
  select.appendChild(new Option("自动选择（推荐）", "auto"));
  select.appendChild(new Option("本地效用规划（离线可用）", "heuristic"));
  const llmOption = new Option(
    state.config.config.llm_configured ? "LLM 工具智能体" : "LLM 工具智能体（未配置）",
    "llm",
  );
  llmOption.disabled = !state.config.config.llm_configured;
  select.appendChild(llmOption);
  select.value = "auto";
  const resolved = state.config.config.resolved_brain || "heuristic";
  const modeText = state.config.config.llm_configured
    ? `自动解析为 ${brainLabel(resolved)}；也可手动选择 LLM 工具智能体。`
    : "当前自动解析为本地效用规划。设置 RESCUEMIND_LLM_API_KEY 与 RESCUEMIND_LLM_MODEL 后即可启用 LLM 决策。";
  if (state.config.config_error) {
    setHint(`配置提示：${state.config.config_error}`, "error");
  } else {
    setHint(modeText, "info");
  }
}

async function loadConfig() {
  const payload = await api("/api/config");
  state.config = payload;
  populateScenarios();
  populateBrains();
  if (!state.snapshot) {
    renderScenarioPreview();
    renderBrainPill();
  }
}

function renderScenarioPreview() {
  if (isRunning()) return;
  const name = currentScenarioName();
  $("mission-title").textContent = scenarioTitle(name);
  $("mission-description").textContent = scenarioDescription(name);
}

function renderBrainPill() {
  const snapshot = state.snapshot;
  let label = "待机";
  if (snapshot) label = brainLabel(snapshot.brain.last_used || snapshot.brain.resolved);
  else if (state.config) label = brainLabel(state.config.config.resolved_brain || "heuristic");
  $("brain-pill").textContent = label;
}

function renderHeader() {
  const snapshot = state.snapshot;
  if (snapshot && (isRunning() || !state.previewDirty)) {
    ensureScenarioOption(snapshot.scenario.name);
    if (!isRunning()) $("scenario-select").value = snapshot.scenario.name;
    $("mission-title").textContent = snapshot.scenario.title;
    $("mission-description").textContent = snapshot.scenario.description;
  } else if (!snapshot || state.previewDirty) {
    renderScenarioPreview();
  }
}

function renderControls() {
  const running = isRunning();
  const snapshot = state.snapshot;
  const paused = Boolean(snapshot && snapshot.control && snapshot.control.paused);
  const latched = Boolean(snapshot && snapshot.control && snapshot.control.estop_latched);
  $("scenario-select").disabled = running || state.starting;
  $("brain-select").disabled = running || state.starting;
  $("start-btn").disabled = running || state.starting || !state.config;
  $("pause-btn").disabled = !running || paused || latched;
  $("resume-btn").disabled = !running || !paused || latched;
  $("estop-btn").disabled = !running || latched;
}

function setTone(element, tone) {
  if (tone) element.dataset.tone = tone;
  else delete element.dataset.tone;
}

function renderMetrics() {
  const snapshot = state.snapshot;
  const service = state.service;
  if (!snapshot) {
    $("metric-status").textContent = "待机";
    setTone($("metric-status"), "");
    $("metric-status-sub").textContent = "尚无运行中的任务";
    $("metric-rescued").textContent = "0";
    $("metric-expected").textContent = "0";
    $("metric-rescue-note").textContent = "等待任务开始";
    $("metric-battery").textContent = "—";
    $("battery-meter").style.width = "0%";
    $("battery-meter").classList.remove("is-low");
    $("metric-tick").textContent = "0";
    $("metric-tick-note").textContent = "预算 0 tick";
    $("metric-elapsed").textContent = "0.0s";
    $("metric-decisions-note").textContent = "决策 0 次";
    $("metric-brain").textContent = state.config ? brainLabel(state.config.config.resolved_brain || "heuristic") : "—";
    $("metric-brain-note").textContent = state.config && state.config.config.llm_configured
      ? "LLM 配置可用"
      : "本地确定性策略";
    return;
  }
  const status = snapshot.status;
  const running = isRunning();
  const paused = snapshot.control && snapshot.control.paused;
  let statusLabel = STATUS_LABELS[status] || status;
  if (status === "running" && paused) statusLabel = "已暂停";
  $("metric-status").textContent = statusLabel;
  let tone = "";
  if (status === "running") tone = "online";
  else if (status === "completed") tone = "complete";
  else if (status === "aborted" || status === "failed") tone = "danger";
  setTone($("metric-status"), tone);
  if (status === "running") {
    $("metric-status-sub").textContent = paused ? "等待操作员恢复" : "安全监督器持续在线";
  } else {
    $("metric-status-sub").textContent = REASON_LABELS[snapshot.world.finish_reason] || snapshot.world.finish_reason || "任务已结束";
  }
  const world = snapshot.world;
  $("metric-rescued").textContent = String(world.rescued);
  $("metric-expected").textContent = String(world.expected_victims);
  const metrics = snapshot.metrics;
  $("metric-rescue-note").textContent = metrics && metrics.priority_rescue_rate !== undefined
    ? `优先级加权完成率 ${(metrics.priority_rescue_rate * 100).toFixed(0)}%`
    : `尚余 ${snapshot.belief.remaining_reported} 名已报告人员`;
  $("metric-battery").textContent = String(world.agent.battery);
  const batteryPct = clamp((world.agent.battery / Math.max(1, world.agent.max_battery)) * 100, 0, 100);
  $("battery-meter").style.width = `${batteryPct}%`;
  $("battery-meter").classList.toggle("is-low", batteryPct <= 25);
  $("metric-tick").textContent = String(snapshot.tick);
  $("metric-tick-note").textContent = `剩余 ${snapshot.steps_left} tick · 预算 ${snapshot.max_steps}`;
  $("metric-elapsed").textContent = formatDuration(snapshot.elapsed_ms);
  $("metric-decisions-note").textContent = `决策 ${snapshot.decisions} / ${snapshot.max_decisions}`;
  $("metric-brain").textContent = brainLabel(snapshot.brain.last_used || snapshot.brain.resolved);
  let brainNote = snapshot.brain.model ? `模型 ${snapshot.brain.model}` : "本地确定性策略";
  if (snapshot.brain.fallback_reason) brainNote = "已降级至本地策略";
  else if (snapshot.brain.requested === "llm") brainNote = snapshot.brain.model ? `LLM · ${snapshot.brain.model}` : "LLM 工具调用";
  $("metric-brain-note").textContent = brainNote;
  if (service && service.version) $("footer-version").textContent = `v${service.version}`;
  void running;
}

function renderIntent() {
  const snapshot = state.snapshot;
  if (!snapshot) {
    $("thought").textContent = "智能体尚未开始思考。";
    $("fallback-note").hidden = true;
    renderPlanList([]);
    renderBrainPill();
    return;
  }
  $("thought").textContent = snapshot.thought || (snapshot.status === "completed" ? "任务已完成。" : "本轮决策未附带文字说明。");
  const fallback = snapshot.brain.fallback_reason;
  const fallbackNote = $("fallback-note");
  if (fallback) {
    fallbackNote.hidden = false;
    fallbackNote.textContent = `决策链路降级：${fallback}。当前由${brainLabel(snapshot.brain.last_used)}继续执行。`;
  } else {
    fallbackNote.hidden = true;
  }
  renderPlanList(snapshot.plan || []);
  renderBrainPill();
}

function renderPlanList(plan) {
  const list = $("plan-list");
  list.textContent = "";
  if (!plan.length) {
    const item = createEl("li", "plan-empty", "尚无显式计划；智能体会在决策上下文中持续更新目标。");
    list.appendChild(item);
    return;
  }
  for (const step of plan) {
    list.appendChild(createEl("li", "", step));
  }
}

function renderTelemetry() {
  const snapshot = state.snapshot;
  if (!snapshot) {
    $("telemetry-position").textContent = "—";
    $("telemetry-risk").textContent = "—";
    $("telemetry-kits").textContent = "—";
    $("telemetry-explored").textContent = "—";
    $("telemetry-decisions").textContent = "—";
    $("telemetry-tokens").textContent = "—";
    $("telemetry-denials").textContent = "0";
    $("telemetry-fallbacks").textContent = "0";
    return;
  }
  const world = snapshot.world;
  const agent = world.agent;
  $("telemetry-position").textContent = `(${agent.x}, ${agent.y})`;
  const risk = world.risk[agent.y] ? world.risk[agent.y][agent.x] : 0;
  $("telemetry-risk").textContent = `${risk} / ${snapshot.risk_limit}`;
  const kitNode = $("telemetry-kits");
  kitNode.textContent = "";
  const maxKits = Math.max(0, agent.max_kits);
  const displayKits = Math.min(maxKits, 12);
  for (let index = 0; index < displayKits; index += 1) {
    kitNode.appendChild(createEl("span", `kit-pip${index < agent.kits ? "" : " is-empty"}`));
  }
  if (maxKits === 0) kitNode.appendChild(createEl("span", "kit-value", "无"));
  else kitNode.appendChild(createEl("span", "kit-value", `${agent.kits}/${maxKits}`));
  const belief = snapshot.belief;
  $("telemetry-explored").textContent = `${belief.explored_percent.toFixed(1)}%`;
  $("telemetry-decisions").textContent = `${snapshot.decisions} / ${snapshot.max_decisions}`;
  const tokens = snapshot.tokens || {};
  $("telemetry-tokens").textContent = tokens.total_tokens ? `${tokens.total_tokens}` : "0";
  $("telemetry-denials").textContent = String(snapshot.safety_denials || 0);
  $("telemetry-fallbacks").textContent = String(snapshot.fallback_count || 0);
  $("explored-value").textContent = `${belief.explored_percent.toFixed(1)}%`;
  $("explored-fill").style.width = `${clamp(belief.explored_percent, 0, 100)}%`;
  const commsUp = world.comms_up === true;
  const commsDot = $("comms-dot");
  commsDot.classList.toggle("is-up", commsUp);
  commsDot.classList.toggle("is-down", !commsUp);
  $("comms-text").textContent = commsUp ? "上行链路在线" : "上行链路中断";
}

function eventDisplay(event) {
  const type = event.type;
  const data = event.data || {};
  const tick = event.tick;
  if (type === "mission_started") {
    return {
      tone: "amber",
      title: `任务开始 · ${scenarioTitle(data.scenario)}`,
      detail: `${brainLabel(data.brain)} · 报告 ${data.expected_victims} 名被困人员 · 安全监督器已上线`,
    };
  }
  if (type === "mission_resumed") {
    return { tone: "signal", title: "任务从检查点恢复", detail: `${scenarioTitle(data.scenario)} · tick ${tick} · ${brainLabel(data.brain)}` };
  }
  if (type === "brain_decision") {
    if (!data.fallback_reason) return null;
    return { tone: "amber", title: "决策链路降级", detail: `${data.fallback_reason}；由${brainLabel(data.brain)}接管` };
  }
  if (type === "brain_error") return { tone: "danger", title: "决策脑错误", detail: data.message || "" };
  if (type === "memory_error") return { tone: "danger", title: "持久记忆层异常", detail: data.message || "" };
  if (type === "safety_decision") {
    return { tone: "danger", title: "安全监督器否决动作", detail: `${toolLabel(data.name)} · ${data.reason || data.code}` };
  }
  if (type === "tool_rejected") {
    return { tone: "danger", title: "工具调用被拒绝", detail: `${toolLabel(data.name)} · ${data.message || data.code}` };
  }
  if (type === "tool_result") {
    const inner = data.data && data.data.safety_denials;
    const partial = data.ok && data.code && data.code !== "ok";
    let tone = "signal";
    let title = `${toolLabel(data.name)}完成`;
    if (!data.ok) {
      tone = "danger";
      title = `${toolLabel(data.name)}失败`;
    } else if (partial || inner) {
      tone = "amber";
      title = `${toolLabel(data.name)}部分完成`;
    }
    return { tone, title, detail: `${data.message || ""}${data.code ? ` · ${data.code}` : ""}` };
  }
  if (type === "world_event") {
    return worldEventDisplay(data.kind, data.data || {}, tick);
  }
  if (type === "reflection") {
    return { tone: "signal", title: "复盘经验已写入长期记忆", detail: data.text || "" };
  }
  if (type === "mission_finished") {
    const metrics = data.metrics || {};
    const completed = data.status === "completed";
    return {
      tone: completed ? "signal" : "danger",
      title: completed ? "任务成功完成" : `任务${STATUS_LABELS[data.status] || "中止"}`,
      detail: `救援 ${metrics.rescued}/${metrics.expected_victims} · ${metrics.ticks} tick · ${metrics.decisions} 次决策 · 优先级加权 ${((metrics.priority_rescue_rate || 0) * 100).toFixed(0)}% · 原因：${REASON_LABELS[data.reason] || data.reason}`,
    };
  }
  return null;
}

function worldEventDisplay(kind, info, tick) {
  if (kind === "hazard_started") {
    return { tone: "danger", title: `新灾害出现 · ${HAZARD_LABELS[info.type] || info.type}`, detail: `中心 (${info.x}, ${info.y}) · 半径 ${info.radius} · 强度 ${info.intensity}` };
  }
  if (kind === "hazard_expanded") {
    return { tone: "danger", title: "火势扩大", detail: `${info.id} 的影响半径扩大到 ${info.radius}` };
  }
  if (kind === "hazard_expired") {
    return { tone: "amber", title: "一处灾害已经衰减消退", detail: `${info.id} · ${HAZARD_LABELS[info.type] || info.type}` };
  }
  if (kind === "hazard_exposure") {
    return { tone: "danger", title: "高危暴露警报", detail: `机器人位于 (${info.x}, ${info.y})，风险 ${info.risk} 超过撤离阈值 ${info.threshold}` };
  }
  if (kind === "victim_detected") {
    return { tone: "signal", title: "发现被困人员", detail: `${info.victim_id} · (${info.x}, ${info.y}) · 检伤 ${info.triage} 级` };
  }
  if (kind === "victim_rescued") {
    return { tone: "signal", title: "成功救出一名被困人员", detail: `${info.victim_id} · (${info.x}, ${info.y}) · 第 ${info.index} 名 · 检伤 ${info.triage} 级` };
  }
  if (kind === "comms_lost" || kind === "comms_outage_started") {
    return { tone: "amber", title: "上行链路中断", detail: `预计 tick ${info.until_tick} 恢复；LLM 模式下将自动降级到本地策略` };
  }
  if (kind === "comms_restored") return { tone: "signal", title: "上行链路恢复", detail: "远程决策脑可以重新接入" };
  if (kind === "recharged") return { tone: "signal", title: "补给完成", detail: `电池 ${info.battery} · 救援包 ${info.kits}` };
  if (kind === "rubble") {
    return { tone: "amber", title: "现场出现新的坍塌阻塞", detail: `新增阻塞 ${(info.added || []).length} 格；路径需要重新规划` };
  }
  if (kind === "rescue_interrupted") {
    return { tone: "danger", title: "救援因灾情升级中断", detail: `${info.victim_id} 尚未获救，机器人应先撤离` };
  }
  if (kind === "mission_completed") return { tone: "signal", title: "指挥中心确认任务完成", detail: `共救出 ${info.rescued} 人，用时 ${info.tick} tick` };
  if (kind === "mission_aborted") return { tone: "danger", title: "任务中止", detail: REASON_LABELS[info.reason] || info.reason || "未知原因" };
  return { tone: "amber", title: kind || "现场事件", detail: JSON.stringify(info).slice(0, 180) };
}

function renderEvents() {
  const snapshot = state.snapshot;
  const feed = $("event-feed");
  const display = [];
  if (snapshot) {
    for (const event of snapshot.events || []) {
      const item = eventDisplay(event);
      if (item) display.push({ tick: event.tick, ...item });
    }
  }
  const recent = display.slice(-70).reverse();
  const signature = snapshot
    ? `${snapshot.mission_id}:${snapshot.status}:${snapshot.events.length}:${snapshot.events[snapshot.events.length - 1]?.seq || 0}`
    : "empty";
  $("event-count").textContent = `${recent.length} 条`;
  $("event-empty").hidden = recent.length > 0;
  feed.hidden = recent.length === 0;
  if (signature === state.lastEventSignature) return;
  state.lastEventSignature = signature;
  feed.textContent = "";
  for (const item of recent) {
    const row = createEl("li", "event-item");
    row.dataset.tone = item.tone;
    row.appendChild(createEl("span", "event-tick", `t${String(item.tick ?? 0).padStart(3, "0")}`));
    const marker = createEl("span", "event-marker");
    marker.appendChild(createEl("span", "event-dot"));
    row.appendChild(marker);
    const body = createEl("div", "event-body");
    body.appendChild(createEl("p", "event-title", item.title));
    if (item.detail) body.appendChild(createEl("p", "event-detail", item.detail));
    row.appendChild(body);
    feed.appendChild(row);
  }
}

function renderReflection() {
  const snapshot = state.snapshot;
  if (!snapshot) {
    $("reflection-text").textContent = "任务结束后，智能体会根据真实指标生成一段可检索的复盘经验并写入持久记忆。";
    $("reflection-source").textContent = "";
    return;
  }
  if (snapshot.reflection) {
    $("reflection-text").textContent = snapshot.reflection;
    let source = "本地确定性复盘";
    const events = snapshot.events || [];
    for (let index = events.length - 1; index >= 0; index -= 1) {
      if (events[index].type === "reflection") {
        source = events[index].data.source === "llm" ? "LLM 生成复盘" : "本地确定性复盘";
        break;
      }
    }
    $("reflection-source").textContent = `来源：${source} · 已写入持久记忆`;
  } else if (isRunning()) {
    $("reflection-text").textContent = "任务进行中；结束后会生成本次救援的复盘经验并写入持久记忆。";
    $("reflection-source").textContent = "";
  } else {
    $("reflection-text").textContent = "本次任务尚未生成复盘。";
    $("reflection-source").textContent = "";
  }
}

function renderHistory() {
  const list = $("history-list");
  const signature = state.missions.map((item) => `${item.mission_id}:${item.status}:${item.rescued}`).join("|");
  if (signature === state.lastHistorySignature) return;
  state.lastHistorySignature = signature;
  list.textContent = "";
  $("history-empty").hidden = state.missions.length > 0;
  for (const item of state.missions.slice(0, 6)) {
    const row = createEl("li", "history-item");
    const left = createEl("div");
    left.appendChild(createEl("div", "history-name", scenarioTitle(item.scenario)));
    left.appendChild(createEl("div", "history-meta", `${brainLabel(item.brain)} · ${formatRelative(item.finished_at || item.created_at)}`));
    row.appendChild(left);
    const resultText = item.rescued !== null && item.rescued !== undefined
      ? `${item.rescued}/${item.expected_victims}`
      : (STATUS_LABELS[item.status] || item.status);
    const result = createEl("span", "history-result", resultText);
    if (item.status === "completed") result.dataset.tone = "complete";
    else if (item.status === "aborted" || item.status === "failed") result.dataset.tone = "danger";
    row.appendChild(result);
    list.appendChild(row);
  }
}

async function refreshMissions() {
  try {
    const payload = await api("/api/missions?limit=8");
    state.missions = Array.isArray(payload.missions) ? payload.missions : [];
    renderHistory();
  } catch (error) {
    // History is secondary; the connection indicator already reflects outages.
  }
}

/* --------------------------------------------------------------- canvas map */

function fitCanvas() {
  const canvas = $("map-canvas");
  const rect = canvas.getBoundingClientRect();
  if (rect.width < 2 || rect.height < 2) return;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const width = Math.round(rect.width * dpr);
  const height = Math.round(rect.height * dpr);
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
}

function cellKey(x, y) {
  return `${x},${y}`;
}

function drawMap(snapshot) {
  const canvas = $("map-canvas");
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const rect = canvas.getBoundingClientRect();
  const cssW = rect.width;
  const cssH = rect.height;
  if (cssW < 2 || cssH < 2) return;
  fitCanvas();
  const dpr = canvas.width / cssW;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);
  if (!snapshot) {
    state.mapGeom = null;
    canvas.setAttribute("aria-label", "救援任务地图；尚未开始任务");
    return;
  }
  const world = snapshot.world;
  const cols = world.grid.width;
  const rows = world.grid.height;
  const riskLimit = snapshot.risk_limit || 40;
  const pad = Math.max(8, Math.min(cssW, cssH) * 0.025);
  const cell = Math.floor((Math.min(cssW, cssH) - pad * 2) / Math.max(cols, rows));
  const boardW = cell * cols;
  const boardH = cell * rows;
  const ox = Math.round((cssW - boardW) / 2);
  const oy = Math.round((cssH - boardH) / 2);
  state.mapGeom = { ox, oy, cell, cols, rows, missionId: snapshot.mission_id };

  const belief = snapshot.belief;
  const terrain = belief.terrain;
  const risk = belief.risk;
  const frontiers = new Set((belief.frontiers || []).map((pair) => cellKey(pair[0], pair[1])));
  const victims = (belief.known_victims || []).filter((victim) => victim.status === "detected" || victim.status === "rescued");
  const knownHazards = belief.hazards || [];
  const agent = world.agent;
  const base = world.base;

  ctx.save();
  ctx.beginPath();
  roundRect(ctx, ox, oy, boardW, boardH, 7);
  ctx.clip();
  ctx.fillStyle = "#06111a";
  ctx.fillRect(ox, oy, boardW, boardH);

  for (let y = 0; y < rows; y += 1) {
    for (let x = 0; x < cols; x += 1) {
      const px = ox + x * cell;
      const py = oy + y * cell;
      const t = terrain[y][x];
      const r = risk[y][x];
      if (t === -1) {
        ctx.fillStyle = "#07131d";
        ctx.fillRect(px, py, cell, cell);
        ctx.fillStyle = "rgba(131, 170, 190, 0.13)";
        ctx.beginPath();
        ctx.arc(px + cell / 2, py + cell / 2, Math.max(0.7, cell * 0.035), 0, Math.PI * 2);
        ctx.fill();
      } else if (t === 1) {
        drawWallCell(ctx, px, py, cell);
      } else {
        ctx.fillStyle = "#0f2532";
        ctx.fillRect(px, py, cell, cell);
        if (r > 0) {
          if (r >= riskLimit) {
            ctx.fillStyle = `rgba(255, 82, 73, ${clamp(0.2 + r / 280, 0.2, 0.52)})`;
          } else {
            ctx.fillStyle = `rgba(255, 154, 72, ${clamp(0.05 + (r / riskLimit) * 0.23, 0.05, 0.28)})`;
          }
          ctx.fillRect(px, py, cell, cell);
        }
      }
    }
  }

  // Base marker
  if (cell >= 10) {
    const bx = ox + base[0] * cell;
    const by = oy + base[1] * cell;
    ctx.save();
    roundRect(ctx, bx + 2.2, by + 2.2, cell - 4.4, cell - 4.4, Math.max(2.5, cell * 0.12));
    ctx.fillStyle = "rgba(89, 225, 194, 0.1)";
    ctx.fill();
    ctx.strokeStyle = "rgba(89, 225, 194, 0.68)";
    ctx.lineWidth = Math.max(1, cell * 0.04);
    ctx.stroke();
    if (cell >= 24 && !(agent.x === base[0] && agent.y === base[1])) {
      ctx.fillStyle = "rgba(153, 244, 226, 0.9)";
      ctx.font = `600 ${Math.max(8, cell * 0.32)}px ${fontFamily()}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("B", bx + cell / 2, by + cell / 2 + 0.5);
    }
    ctx.restore();
  }

  // Explored frontiers
  if (cell >= 11) {
    ctx.fillStyle = "rgba(255, 180, 84, 0.88)";
    for (const key of frontiers) {
      const [fx, fy] = key.split(",").map(Number);
      const px = ox + fx * cell;
      const py = oy + fy * cell;
      const size = Math.max(4, cell * 0.22);
      ctx.beginPath();
      ctx.moveTo(px + cell - 2, py + 2);
      ctx.lineTo(px + cell - 2, py + 2 + size);
      ctx.lineTo(px + cell - 2 - size, py + 2);
      ctx.closePath();
      ctx.fill();
    }
  }

  // Known hazard zones (only those observed by the robot)
  ctx.save();
  ctx.beginPath();
  ctx.rect(ox, oy, boardW, boardH);
  ctx.clip();
  for (const hazard of knownHazards) {
    const cx = ox + (hazard.x + 0.5) * cell;
    const cy = oy + (hazard.y + 0.5) * cell;
    const radius = (hazard.radius + 0.5) * cell;
    const color = hazard.type === "fire" ? "#ff7a45" : hazard.type === "collapse" ? "#d9b382" : "#b7a4ff";
    ctx.save();
    ctx.globalAlpha = hazard.stale_ticks > 20 ? 0.45 : 0.8;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, 0, Math.PI * 2);
    ctx.fillStyle = colorToRgba(color, 0.04);
    ctx.fill();
    ctx.strokeStyle = colorToRgba(color, 0.65);
    ctx.lineWidth = 1.2;
    ctx.setLineDash([5, 4]);
    ctx.stroke();
    ctx.restore();
    if (cell >= 20) {
      ctx.beginPath();
      ctx.arc(cx, cy, Math.max(5, cell * 0.22), 0, Math.PI * 2);
      ctx.fillStyle = "rgba(6, 16, 24, 0.82)";
      ctx.fill();
      ctx.strokeStyle = colorToRgba(color, 0.8);
      ctx.lineWidth = 1.2;
      ctx.stroke();
      ctx.fillStyle = color;
      ctx.font = `700 ${Math.max(8, cell * 0.26)}px ${fontFamily()}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(hazard.type === "fire" ? "火" : hazard.type === "collapse" ? "塌" : "震", cx, cy + 0.5);
    }
  }
  ctx.restore();

  // Route overlay
  const route = snapshot.route || [];
  if (route.length) {
    ctx.save();
    ctx.beginPath();
    ctx.rect(ox, oy, boardW, boardH);
    ctx.clip();
    ctx.beginPath();
    ctx.moveTo(ox + (agent.x + 0.5) * cell, oy + (agent.y + 0.5) * cell);
    for (const point of route) {
      ctx.lineTo(ox + (point[0] + 0.5) * cell, oy + (point[1] + 0.5) * cell);
    }
    ctx.strokeStyle = "rgba(89, 225, 194, 0.86)";
    ctx.lineWidth = Math.max(1.4, cell * 0.055);
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.setLineDash([Math.max(4, cell * 0.2), Math.max(3, cell * 0.12)]);
    ctx.stroke();
    ctx.setLineDash([]);
    for (const point of route) {
      ctx.beginPath();
      ctx.arc(ox + (point[0] + 0.5) * cell, oy + (point[1] + 0.5) * cell, Math.max(1.4, cell * 0.055), 0, Math.PI * 2);
      ctx.fillStyle = "rgba(89, 225, 194, 0.95)";
      ctx.fill();
    }
    ctx.restore();
  }

  // Grid lines
  ctx.strokeStyle = "rgba(150, 190, 210, 0.07)";
  ctx.lineWidth = 1;
  for (let x = 0; x <= cols; x += 1) {
    ctx.beginPath();
    ctx.moveTo(ox + x * cell + 0.5, oy);
    ctx.lineTo(ox + x * cell + 0.5, oy + boardH);
    ctx.stroke();
  }
  for (let y = 0; y <= rows; y += 1) {
    ctx.beginPath();
    ctx.moveTo(ox, oy + y * cell + 0.5);
    ctx.lineTo(ox + boardW, oy + y * cell + 0.5);
    ctx.stroke();
  }

  // Known survivors
  const cellPx = cell;
  for (const victim of victims) {
    const cx = ox + (victim.x + 0.5) * cell;
    const cy = oy + (victim.y + 0.5) * cell;
    if (victim.status === "rescued") {
      ctx.beginPath();
      ctx.arc(cx, cy, Math.max(4, cellPx * 0.23), 0, Math.PI * 2);
      ctx.fillStyle = "rgba(89, 225, 194, 0.18)";
      ctx.fill();
      ctx.strokeStyle = "rgba(89, 225, 194, 0.9)";
      ctx.lineWidth = Math.max(1.2, cellPx * 0.05);
      ctx.stroke();
      ctx.strokeStyle = "#c8fff5";
      ctx.lineWidth = Math.max(1.4, cellPx * 0.06);
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(cx - cellPx * 0.1, cy + cellPx * 0.01);
      ctx.lineTo(cx - cellPx * 0.02, cy + cellPx * 0.09);
      ctx.lineTo(cx + cellPx * 0.12, cy - cellPx * 0.08);
      ctx.stroke();
    } else {
      const color = TRIAGE_COLORS[victim.triage] || "#ffb454";
      ctx.beginPath();
      ctx.arc(cx, cy, Math.max(5, cellPx * 0.3), 0, Math.PI * 2);
      ctx.strokeStyle = colorToRgba(color, 0.38);
      ctx.lineWidth = Math.max(1.1, cellPx * 0.045);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(cx, cy, Math.max(3.4, cellPx * 0.2), 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.beginPath();
      ctx.arc(cx, cy, Math.max(1.5, cellPx * 0.075), 0, Math.PI * 2);
      ctx.fillStyle = "rgba(6, 16, 24, 0.85)";
      ctx.fill();
      if (cellPx >= 27) {
        ctx.fillStyle = "rgba(232, 244, 248, 0.94)";
        ctx.font = `600 ${Math.max(8, cellPx * 0.22)}px ${fontFamily()}`;
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(victim.id.replace(/^V/i, ""), cx + cellPx * 0.26, cy - cellPx * 0.4);
      }
    }
  }

  // Robot marker
  const rx = ox + (agent.x + 0.5) * cell;
  const ry = oy + (agent.y + 0.5) * cell;
  const glow = ctx.createRadialGradient(rx, ry, 0, rx, ry, Math.max(8, cell * 0.75));
  glow.addColorStop(0, "rgba(89, 225, 194, 0.32)");
  glow.addColorStop(0.55, "rgba(89, 225, 194, 0.1)");
  glow.addColorStop(1, "rgba(89, 225, 194, 0)");
  ctx.fillStyle = glow;
  ctx.beginPath();
  ctx.arc(rx, ry, Math.max(8, cell * 0.75), 0, Math.PI * 2);
  ctx.fill();
  ctx.beginPath();
  ctx.arc(rx, ry, Math.max(5.2, cell * 0.29), 0, Math.PI * 2);
  ctx.fillStyle = "rgba(7, 22, 28, 0.88)";
  ctx.fill();
  ctx.strokeStyle = "#8af4df";
  ctx.lineWidth = Math.max(1.6, cell * 0.065);
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(rx, ry, Math.max(2.4, cell * 0.12), 0, Math.PI * 2);
  ctx.fillStyle = "#f2fffb";
  ctx.fill();
  if (cell >= 26) {
    ctx.beginPath();
    ctx.arc(rx, ry, Math.max(6.5, cell * 0.38), 0, Math.PI * 2);
    ctx.strokeStyle = "rgba(89, 225, 194, 0.28)";
    ctx.lineWidth = 1;
    ctx.stroke();
  }

  // Hovered cell
  if (state.hoverCell && state.hoverCell.x < cols && state.hoverCell.y < rows && state.hoverCell.missionId === snapshot.mission_id) {
    ctx.strokeStyle = "rgba(255, 255, 255, 0.58)";
    ctx.lineWidth = 1.4;
    ctx.setLineDash([4, 3]);
    ctx.strokeRect(ox + state.hoverCell.x * cell + 1.5, oy + state.hoverCell.y * cell + 1.5, cell - 3, cell - 3);
    ctx.setLineDash([]);
  }
  ctx.restore();

  ctx.strokeStyle = "rgba(131, 170, 190, 0.24)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  roundRect(ctx, ox, oy, boardW, boardH, 7);
  ctx.stroke();

  canvas.setAttribute(
    "aria-label",
    `救援任务地图：${cols}×${rows} 网格；机器人位于 (${agent.x}, ${agent.y})；已探明 ${belief.explored_percent.toFixed(1)}%；确认获救 ${world.rescued}/${world.expected_victims}。`,
  );
}

function roundRect(ctx, x, y, width, height, radius) {
  const r = Math.min(radius, width / 2, height / 2);
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + width - r, y);
  ctx.quadraticCurveTo(x + width, y, x + width, y + r);
  ctx.lineTo(x + width, y + height - r);
  ctx.quadraticCurveTo(x + width, y + height, x + width - r, y + height);
  ctx.lineTo(x + r, y + height);
  ctx.quadraticCurveTo(x, y + height, x, y + height - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}

function drawWallCell(ctx, px, py, cell) {
  ctx.save();
  ctx.beginPath();
  ctx.rect(px + 0.5, py + 0.5, cell - 1, cell - 1);
  ctx.clip();
  ctx.fillStyle = "#2e4350";
  ctx.fillRect(px, py, cell, cell);
  ctx.strokeStyle = "rgba(255, 255, 255, 0.055)";
  ctx.lineWidth = 1;
  for (let offset = -cell; offset < cell * 2; offset += 7) {
    ctx.beginPath();
    ctx.moveTo(px + offset, py + cell);
    ctx.lineTo(px + offset + cell, py);
    ctx.stroke();
  }
  ctx.fillStyle = "rgba(255, 255, 255, 0.055)";
  ctx.fillRect(px, py, cell, Math.max(1, cell * 0.07));
  ctx.restore();
}

function colorToRgba(hex, alpha) {
  const clean = hex.replace("#", "");
  const value = parseInt(clean.length === 3 ? clean.split("").map((char) => char + char).join("") : clean, 16);
  const r = (value >> 16) & 255;
  const g = (value >> 8) & 255;
  const b = value & 255;
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function fontFamily() {
  return '"Bahnschrift", "Segoe UI", "Microsoft YaHei", sans-serif';
}

function updateHoverInfo() {
  const node = $("cell-info");
  const snapshot = state.snapshot;
  const cell = state.hoverCell;
  if (!snapshot || !cell) {
    node.textContent = snapshot ? "将鼠标移到地图格子上查看观测信息" : "任务开始后可查看观测信息";
    return;
  }
  const { x, y } = cell;
  const terrainValue = snapshot.belief.terrain[y]?.[x];
  const riskValue = snapshot.belief.risk[y]?.[x];
  let terrainText = "未知区域";
  if (terrainValue === 0) terrainText = riskValue >= (snapshot.risk_limit || 40) ? "危险地面" : "已探明地面";
  else if (terrainValue === 1) terrainText = "障碍物";
  const riskText = riskValue !== undefined && riskValue >= 0 ? `风险 ${riskValue}` : "风险未知";
  const parts = [`(${x}, ${y})`, terrainText, riskText];
  const victim = (snapshot.belief.known_victims || []).find((item) => item.x === x && item.y === y);
  if (victim) parts.push(`${victim.id}${victim.status === "rescued" ? " 已获救" : " 已发现"} · 检伤 ${victim.triage}`);
  const hazard = (snapshot.belief.hazards || []).find((item) => item.x === x && item.y === y);
  if (hazard) parts.push(`${HAZARD_LABELS[hazard.type] || hazard.type}中心`);
  node.textContent = parts.join(" · ");
}

function eventToCell(event) {
  const canvas = $("map-canvas");
  const geom = state.mapGeom;
  if (!geom) return null;
  const rect = canvas.getBoundingClientRect();
  const px = event.clientX - rect.left;
  const py = event.clientY - rect.top;
  if (px < geom.ox || py < geom.oy) return null;
  const x = Math.floor((px - geom.ox) / geom.cell);
  const y = Math.floor((py - geom.oy) / geom.cell);
  if (x < 0 || y < 0 || x >= geom.cols || y >= geom.rows) return null;
  return { x, y, missionId: geom.missionId };
}

function bindMap() {
  const canvas = $("map-canvas");
  let frame = null;
  canvas.addEventListener("mousemove", (event) => {
    const next = eventToCell(event);
    const same = (next === null && state.hoverCell === null)
      || (next && state.hoverCell && next.x === state.hoverCell.x && next.y === state.hoverCell.y);
    if (same) return;
    state.hoverCell = next;
    updateHoverInfo();
    if (frame === null) {
      frame = requestAnimationFrame(() => {
        frame = null;
        drawMap(state.snapshot);
      });
    }
  });
  canvas.addEventListener("mouseleave", () => {
    if (state.hoverCell) {
      state.hoverCell = null;
      updateHoverInfo();
      drawMap(state.snapshot);
    }
  });
  const resize = () => {
    fitCanvas();
    drawMap(state.snapshot);
  };
  if (typeof ResizeObserver !== "undefined") {
    const observer = new ResizeObserver(resize);
    observer.observe(canvas.parentElement);
  }
  window.addEventListener("resize", resize);
}

function renderMap() {
  const empty = $("map-empty");
  empty.hidden = Boolean(state.snapshot);
  drawMap(state.snapshot);
  updateHoverInfo();
}

function renderAll() {
  renderHeader();
  renderControls();
  renderMetrics();
  renderIntent();
  renderTelemetry();
  renderEvents();
  renderReflection();
  renderHistory();
  renderMap();
}

/* ----------------------------------------------------------------- controls */

async function startMission(event) {
  if (event) event.preventDefault();
  if (state.starting || isRunning()) return;
  state.starting = true;
  renderControls();
  setHint("正在创建任务并初始化感知、记忆与安全监督器…", "info");
  const scenario = currentScenarioName();
  const brain = $("brain-select").value;
  try {
    const payload = await api("/api/missions/start", {
      method: "POST",
      body: { scenario, brain },
    });
    state.service = payload.service;
    state.snapshot = payload.snapshot;
    state.previewDirty = false;
    state.lastEventSignature = "";
    state.lastCompletionKey = "";
    setHint(`任务已启动：${scenarioTitle(scenario)}。智能体正在自主感知与决策。`, "success");
    await refreshMissions();
  } catch (error) {
    setHint(`启动失败：${error.message}`, "error");
    await pollState();
  } finally {
    state.starting = false;
    renderAll();
  }
}

async function sendControl(action) {
  if (!isRunning()) return;
  let pendingText = "";
  if (action === "pause") pendingText = "正在请求暂停…";
  else if (action === "resume") pendingText = "正在恢复自主运行…";
  else pendingText = "已发送急停指令，等待安全边界终止…";
  setHint(pendingText, action === "estop" ? "error" : "info");
  try {
    const payload = await api("/api/control", { method: "POST", body: { action } });
    if (state.snapshot && payload.control) {
      state.snapshot = { ...state.snapshot, control: payload.control };
    }
    if (action === "pause") setHint("任务已暂停；运行状态将在下一个安全边界冻结。", "success");
    else if (action === "resume") setHint("已恢复自动决策。", "success");
    else setHint("急停已锁存：任务正在停止，必须重新启动新任务才能继续。", "error");
    renderAll();
  } catch (error) {
    setHint(`控制失败：${error.message}`, "error");
    await pollState();
  }
}

async function pollState() {
  if (state.inFlight) return;
  state.inFlight = true;
  try {
    const payload = await api("/api/state");
    state.service = payload.service;
    state.snapshot = payload.snapshot;
    setConnection("online", "控制台在线");
    if (!state.config) {
      try {
        await loadConfig();
      } catch (error) {
        setHint(`配置加载失败：${error.message}`, "error");
      }
    }
    if (state.service && state.snapshot && TERMINAL.has(state.snapshot.status)) {
      const completionKey = `${state.snapshot.mission_id}:${state.snapshot.status}`;
      if (completionKey !== state.lastCompletionKey) {
        state.lastCompletionKey = completionKey;
        refreshMissions();
      }
    }
    renderAll();
  } catch (error) {
    setConnection("offline", "连接中断，重试中");
    if (!state.snapshot) setHint("无法连接 Mission Control 服务，请确认 rescuemind serve 仍在运行。", "error");
  } finally {
    state.inFlight = false;
  }
}

async function boot() {
  $("scenario-select").addEventListener("change", () => {
    state.previewDirty = true;
    renderScenarioPreview();
  });
  $("brain-select").addEventListener("change", () => {
    const selected = $("brain-select").value;
    if (!isRunning()) {
      setHint(
        selected === "llm"
          ? "将使用真实 LLM 决策；若通信中断会自动降级到本地效用规划。"
          : selected === "heuristic"
            ? "将使用确定性效用规划（离线可用）：每轮重算可达伤员、探索信息增益和电量约束。"
            : "自动模式：检测到可用 LLM 配置时使用 LLM，否则使用本地效用规划。",
        "info",
      );
    }
  });
  $("mission-form").addEventListener("submit", startMission);
  $("pause-btn").addEventListener("click", () => sendControl("pause"));
  $("resume-btn").addEventListener("click", () => sendControl("resume"));
  $("estop-btn").addEventListener("click", () => sendControl("estop"));
  bindMap();
  const tickClock = () => {
    const now = new Date();
    $("clock").textContent = now.toLocaleTimeString("zh-CN", { hour12: false });
  };
  tickClock();
  setInterval(tickClock, 1000);
  try {
    await loadConfig();
  } catch (error) {
    setHint(`无法加载任务配置：${error.message}。正在重试连接…`, "error");
    setConnection("offline", "连接中断，重试中");
  }
  await refreshMissions();
  await pollState();
  setInterval(pollState, 500);
  setInterval(refreshMissions, 3000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) pollState();
  });
  renderAll();
}

document.addEventListener("DOMContentLoaded", boot);
