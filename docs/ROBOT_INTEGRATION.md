# 从仿真走向真机：适配路线与硬约束

> 状态说明：当前仓库在 `rescuemind/adapters/` 冻结了 `RobotAdapter` Protocol，并提供 JSONL 回放适配器与一个**可选、未经真机实测**的只读 ROS 2 健康/定位订阅适配器。仍**没有实现**运动、机械臂、救援执行或 MAVLink/CAN/串口驱动，也没有任何适配器接入 `MissionRunner` 主循环。以下内容不是“已支持真机”的声明。

## 1. 为什么要适配器，而不是改 `SafetyGovernor`

当前安全内核使用离散、确定性的 `GridWorld` 物理规则（每步 1 格耗 1 电量、施救原子消耗 3 tick 等）。真机必须把这些规则替换为真实运动学、定位、BMS、执行器与硬件安全回路；直接改安全阈值来“适配”真机会把原本严格的仿真不变量变成不可验证的猜测。

推荐方式：保持认知层与安全监督器的**接口形状**，替换环境/工具执行后端：

```text
真实传感器/定位/SLAM --► Observation（带时间戳、置信度、可见范围）
                              │
                              ▼
                         BeliefMap（可能需要栅格/拓扑/语义多层）
                              │
                         LLM/效用 Brain（只产出工具提议）
                              │
                         SafetyGovernor（重新计算真实安全包线）
                              │
                         ToolExecutor -> RobotAdapter
                              │
                   导航/机械臂/救援装置/硬件安全控制器
```

## 2. RobotAdapter 接口（Protocol 已冻结于 `rescuemind/adapters/base.py`；阶段 1 仅实现只读）

```python
@runtime_checkable
class RobotAdapter(Protocol):
    def observe(self) -> Observation:
        """Return a timestamped, confidence-aware observation; never ground truth."""

    def execute(self, call: ToolCall) -> ToolResult:
        """Execute a validated action; read-only adapters deny it without side effects."""

    def emergency_stop(self) -> None:
        """Best-effort software request; the hardware E-stop must remain independent."""

    def health(self) -> dict[str, object]:
        """Battery BMS, localization confidence, diagnostics and adapter health."""
```

阶段 1（只读）只落地 `observe()` 与 `health()`；两个只读适配器的 `execute(call)` 一律返回 `ToolResult(ok=False, code="readonly_mode", outcome=ToolOutcome.DENIED)`，不产生任何执行器副作用；`emergency_stop()` 只锁存本地软件标志（`RosHealthAdapter` 可选触发调用方注入的回调），不替代、也不声称替代硬件急停。

需要替换/扩展的模块：

| 仿真模块 | 真机对应 | 要点 |
|---|---|---|
| `GridWorld.observe()` 局部 3 格视线 | 多传感器融合 + 定位/SLAM + 生命探测/YOLO | 观测必须带时间戳与置信度；不要将未观测区域填成空地；模型输入只含融合后的信念 |
| `navigate_to`/`move` | Nav2/运动控制器 + 安全扫描/碰撞检测 | 动作速度/力矩由底层安全控制器限制；模型不能发原始速度/串口帧；路径应持续更新；超时/失联即安全停 |
| `rescue_victim` 三步 | 生命探测仪、抛投机构、声光报警 | 不可逆动作需 intent→commit→传感器核对；失败/结果不明不得自动重试；双人/操作员审批；当前仿真没有这些真实副作用 |
| `charge` | 充电桩/换电/补包机构 | 需要真实 BMS、温度、接插确认；低电量阈值与返航策略需用实测功耗重新标定 |
| `wait` / tick | 单调时钟 + 实时调度 | 保证时间预算、动作超时、看门狗在独立控制器上运行；Python 线程不是硬实时 |
| 场景灾害演化 | 火/烟/结构传感、现场指挥情报 | 当前灾害为确定性规则；真实风险模型必须保守并标明来源/不确定性 |
| 仿真电量/救援包 | BMS/库存传感器 | 观测值不可信/过期时按不安全处理；禁止只凭模型记忆估计电量 |
| `ControlChannel` | 物理急停、遥控接管、权限系统 | 硬件急停与电机抱闸独立于主程序；急停锁存需硬件/授权复位；人工指令最高优先 |

## 3. 保留旧 C 工程的哪些思想

旧 C 工程（[`rescue_agent/`](../rescue_agent/)）的安全与执行思想仍可借鉴，但其已知缺陷不应原样上真机（见 `AUDIT.md`）：

- `ExecBackend` 后端指针表说明了“业务层只调用统一动作接口”的方向；真机驱动应实现一个经过测试的 `RobotBackend`，而不是让 LLM 直接调用驱动。
- 急停、抱闸、连续移动失败/位置不动看门狗、人工接管应是硬件/实时控制器的职责。旧 C 的位置看门狗只检查模型坐标，复制它会造成虚假的安全感。
- 旧 C 的逐格 BFS/前沿探索只适用于离散小地图；真机导航交给 Nav2/运动规划，仿真中的 A*/效用规划保留为高层任务排序与离线基准。
- 旧 C 的 JSONL 日志思路可保留，但真机事件需带单调时钟、来源、序号、意图/提交/结果与传感器原值摘要；校验器应加入签名/外部存证。

## 4. 分阶段路线（建议）

### 阶段 0：保持仿真可复现（当前）

- 完成 `pytest`、trace 校验、仪表盘演示和基准数据。
- 安全不变量全在确定性 governor 中，所有大脑用同一工具层。

### 阶段 1：硬件在环、只读优先

- 在真实底盘/工作站上实现只读 `RobotAdapter.health/observe`：BMS、激光雷达/相机、定位置信度、急停状态。
- 先用只读工具/影子模式把真实传感器映射为 `Observation`，对比人工标注与信念地图；不自动执行移动/施救。
- 将安全监督器映射为“安全包线计算器”，输出进硬件安全控制器作为约束输入，而不是替代它。

#### 阶段 1 只读：当前已落地的软件接口与边界

**范围**：只完成接口冻结、只读回放与只读 ROS 2 健康订阅的软件层；`kernel.py` 主循环、`safety.py` 的 `SafetyGovernor` 不变量、10 个白名单工具和冻结 C 基线均未改动。`SafetyGovernor` 目前仍接收 `GridWorld` 并读取仿真电量/位置，**尚未**把真机观测接入主循环或真机安全包线。

1. **`Observation` 元数据（`rescuemind/models.py`）**
   - `timestamp: float`：单调时钟秒数，与本地 `time.monotonic()` 同一时间基准（默认 `default_factory=time.monotonic`），不取墙上时间。跨机器对齐必须先做时钟映射，不能直接比较两台机器的 `time.monotonic()`。
   - `source: str`：非空来源标识（如 `grid_sim`、`replay:<原来源>`、`ros_health`）。
   - `confidence: float`：`[0.0, 1.0]` 内的观测整体置信度（构造时校验）。
   - `expires_at: float | None`：与 `timestamp` 同一单调时钟的过期截止点；`now >= expires_at` 即过期（`observation.is_expired(now)`）。`None` 仅留给不做实时老化的内部仿真观测（`GridWorld.observe()`）；面向实时硬件/回放的适配器必须给出有限 `expires_at`。
2. **`BeliefMap.update()` 过期/低置信/乱序策略（`rescuemind/belief.py`）**
   - 拒绝条件（按序判定）：`is_expired(now)` → `last_rejection="expired"`；`confidence < min_confidence`（默认 `DEFAULT_MIN_OBSERVATION_CONFIDENCE = 0.6`，见 `docs/UNVERIFIED.md`）→ `"low_confidence"`；单调 `timestamp` 早于上次被接受的观测，或 `tick` 回退 → `"out_of_order"`。
   - **按未知处理，不填补为安全**：被拒绝观测的 `cells` 中落在地图范围内的格子会从 `belief.cells` 移除（即便先前曾被标为 `FLOOR/risk=0`，现在 `cell_at` 为 `None`、`safe_passable` 为 `False`）；观测本身携带的新格子不会写入信念地图。
   - **不回滚、不放松已知风险**：`position`、`tick`、`comms_up`、`mission_status` 保持上一次可信值不变；拒绝观测不新增/更新伤员与危险源，且不会清除已知的 `hazards`（保留已知危险是保守方向）。`last_rejection`、`rejected_observations`、`last_observation_timestamp` 记入诊断字段并兼容 `to_state/from_state`（checkpoint `version` 仍为 1）。
3. **`ReplayRobotAdapter`（`rescuemind/adapters/replay.py`，纯标准库）**
   - 输入为每行一个 JSON 对象的 JSONL（字段与 `Observation.to_dict()` 一致：`tick/position/battery/kits/steps_left/cells/hazards/comms_up/command_complete/mission_status/timestamp/source/confidence/expires_at`）。可用 `GridWorld.observe().to_dict()` 录制仿真观测，测试禁止伪造看似真机实测的传感器日志。
   - 严格按**文件行序**返回，不擅自重排乱序帧；在 `health()["out_of_order_frames"]` 统计乱序，并把帧交给 `BeliefMap.update()` 由其拒绝回滚。文件读完时 `observe()` 抛出 `ReplayExhaustedError`。
   - 时间戳重定基：首帧 `observe()` 时把记录时间轴平移到注入 `clock`（默认 `time.monotonic()`）的当前时刻，保持帧间间隔与原始 `expires_at` 时长不变；若记录行 `expires_at` 为 `null`，使用 `default_ttl_s`（默认 `DEFAULT_REPLAY_TTL_S`，`[unverified]`）。`source` 改写为 `"replay:<原 source>"`。
   - 可注入 `clock`（例如测试假时钟）以确定性验证过期；`health()` 报告回放进度、乱序帧数、返回时已过期帧数、最近置信度与本地急停锁存状态。
4. **`RosHealthAdapter`（`rescuemind/adapters/ros_health.py`，可选导入 ROS 2）**
   - 通过 `try/except ImportError` 可选导入 `rclpy` 及 `diagnostic_msgs`/`sensor_msgs`/`geometry_msgs`，对应打包 extra：`pip install -e ".[ros]"`（需在 ROS 2 发行版环境内安装；消息包随发行版提供）。未安装 ROS 2 时导入 `rescuemind.adapters` 与运行全部 `pytest` 不受影响。
   - **只订阅、零发布**：构造时仅调用 `create_subscription` 订阅 `/diagnostics`（默认）、`/battery_state`（默认，BMS 电量比例/电压）与 `/amcl_pose`（默认可换 `localization_topic`/`localization_msg_type`）三个话题；类内没有任何 `create_publisher` 或控制话题发布。`execute()` 始终拒绝。
   - 新鲜度语义：`observe()` 的 `timestamp` 取**最近一次定位消息到达的本机单调时刻**（而非调用 `observe()` 的时刻），`expires_at = timestamp + observation_ttl_s`；定位长期未刷新时生成的观测自然已过期。在尚未收到任何定位消息时 `confidence=0.0`，`BeliefMap` 按低置信拒绝，绝不把默认 `(0, 0)` 当成可信站位。
   - 不伪造地形：因该类只融合健康/BMS/定位，不融合激光/视觉栅格，`observe()` 返回 `cells=()`、`hazards=()`（未知区域保持未知）；`battery` 在无 BMS 读数时保守给 `0`、`kits=0`、`steps_left=0`，`mission_status=MissionStatus.PAUSED`（只读影子态）。置信度优先取定位消息 `confidence` 字段，缺失时用协方差映射（系数为 `[unverified]` 常量）。
   - `health()` 报告电池新鲜度（`DEFAULT_BATTERY_STALE_S`）、诊断级别与新鲜度（`DIAGNOSTIC_STATUS_ERROR = 2` 来自 ROS 消息规范）、定位置信度与新鲜度（`DEFAULT_OBSERVATION_TTL_S`）等；上述超时/QoS 常量均登记在 [`docs/UNVERIFIED.md`](UNVERIFIED.md)，尚未实测标定。
   - 也可向构造函数传入已存在的 `node`（便于由上层管理 rclpy 生命周期或注入测试替身）；仅在自行创建 `node` 时可用 `close()` 销毁。

### 阶段 2：受限自动移动

- 用 Nav2/运动控制器实现低速 `move`/`navigate_to`，限制速度、加速度、工作区围栏与最小障碍距离。
- 接入独立物理急停、安全扫描、防撞条、急停复位流程；断网/进程退出/主控挂起时硬件 watchdog 自动刹停。
- 在封闭试验场进行 FMEA、故障注入（定位丢失、激光雷达断线、BMS 低电、网络延迟、LLM 超时）与人工接管演练。

### 阶段 3：受监督救援动作

- 救援装置（探测/抛投/报警）先人工确认、双人授权；记录 intent/commit/传感器核对，禁止模型自动重试不确定结果。
- 伤员发现与身份/位置确认走独立传感器与操作员；LLM 只负责建议与编排，不直接控制执行器。
- 引入操作员审批终端；模型输出被拒绝/超时默认安全停，不默认通过。

### 阶段 4：试验与合规

- 按适用地区法规/标准进行现场评估、第三方检测、保险与操作员培训；发布前明确签核。
- 在获得相应验证前，公开文档不得写“可投入真实救援”“通过安全认证”等表述。

## 5. 适配器验收清单（真机前）

拿到硬件当天的**只读阶段 1**逐项验收清单（含每项“如何验证”“失败时的安全行为”与代码/测试锚点）见 [`docs/BRINGUP.md`](BRINGUP.md)。

- [ ] 硬件急停独立于主程序，能切断动力并保持抱闸；失电/断线默认安全。
- [ ] 物理/地理围栏与速度限制由安全控制器强制执行，模型/上层代码不可绕过。
- [ ] 所有传感器观测带时间戳、来源和不确定性；过期/冲突观测触发重观测或安全停。
- [ ] 定位置信度低、通信丢失、电机堵转、过温、低电、碰撞条触发时，系统在确定时间内进入安全状态。
- [ ] 不可逆动作有审批、幂等键、提交后核对与人工接管流程；不会盲目重放。
- [ ] 所有动作与人工命令可追溯；日志/检查点完整且防篡改（签名/外部存证）。
- [ ] 故障注入与现场演练通过：急停响应、恢复流程、网络/模型故障、救援装置异常。
- [ ] 完成 FMEA、适用标准评估与人工签核后，才允许在真实场景使用。

在这些条件满足之前，请把本仓库视为高质量的**仿真智能体研究/工程基线**，而不是可直接部署的救援产品。
