# 硬件日只读阶段 1 Bring-up 验收清单（`BRINGUP.md`）

> 适用范围：拿到真实底盘/传感器硬件当天的**阶段 1（只读）**验收。全程只允许 `observe()` / `health()` 只读路径：不接 `MissionRunner` 自动任务循环，不允许任何移动/救援/充电执行；适配器 `execute()` 必须拒绝，适配器不得向 ROS 2 控制话题发布任何消息。
> 本文档不是“已支持真机”的声明，也不是硬件安全证明。以下物理安全回路的通过标准必须以底盘/安全控制器厂商规格书与现场负责人签核为准，文中未标注为实测值的时间/阈值都是**待标定的验收目标**，不得当成已验证参数。

## 0. 使用规则与记号约定

- 每项均包含固定四栏：**如何验证**、**失败时的安全行为**、**对应代码接口或测试**、**验证归属**。
- **验证归属**含义：
  - 标有 **`硬件日才能验证`**：软件单测只能覆盖相邻的软件逻辑，物理功能本身只能在硬件当天实测验收（同时仍列出相关的软件接口/测试作为代码锚点，便于追溯责任边界）。
  - 标有 **`软件测试已覆盖（现场复核）`**：核心判定逻辑已有本仓库单测覆盖，硬件当天需按“如何验证”在真实节点/话题上复核现场数据。
- **执行顺序硬门**：`B-01`、`B-02`（硬件急停与失电抱闸）未在硬件日签字通过之前，**不得**进行上电跑传感器数据记录、不得解除动力抱闸、不得进入任何后续阶段。只读传感器测试优先在**主动力回路断开/抱闸保持**状态下进行。
- 自动化一致性由 `tests/test_bringup_doc.py` 保证：每个编号项都含必填字段、引用的代码文件与 pytest 测试节点真实存在；硬件物理项均显式标注「硬件日才能验证」。

## 1. 必检安全回路项（6 项硬性覆盖）

### B-01 硬件急停独立于主程序

- 验证归属：**硬件日才能验证**（物理安全回路不经过 Python / ROS 2 主进程，软件单测不能证明物理独立性）
- 如何验证：
  1. 在**主程序完全退出（进程已 kill）、操作系统关机和控制器拔网线三种状态**下，分别按下实体急停按钮，用万用表/功率分析仪或安全继电器触点反馈确认主动力回路被切断、执行器使能（STO/抱闸驱动）被撤销。
  2. 检查急停回路接线拓扑：急停触点直接进硬件安全继电器/驱动器 STO，不串联依赖 `rclpy` 回调、Python 线程或 `RobotAdapter.emergency_stop()` 软件调用。
  3. 在 Linux 上用 `ros2 topic list` 核对：急停触发不依赖任何话题消息到达。
- 失败时的安全行为：任何一项下无法切断动力或保持制动的，立即停止当日一切上电测试、断开电源挂牌，系统保持断电抱闸状态；软件侧把本地 `emergency_stop` 标志视为锁存（无自动解锁接口），不继续轮询/输出任务。软件 `RobotAdapter.emergency_stop()` 在只读适配器中只锁存本地标志，不被当作硬件急停的替代或证据。
- 对应代码接口或测试：`rescuemind/adapters/base.py::RobotAdapter.emergency_stop`、`rescuemind/adapters/ros_health.py::RosHealthAdapter.emergency_stop`、`tests/test_adapters.py::test_ros_health_adapter_readonly_subscriptions_and_health_mapping`

### B-02 失电抱闸

- 验证归属：**硬件日才能验证**（断电抱闸机械保持力与响应只能实车测试）
- 如何验证：
  1. 在封闭平整地面与规定的最大试验坡道上（坡道角度按厂商规格书），让底盘处于静止抱闸保持态，由硬件工程师执行受控断电/拉断 BMS 接触器/拔掉抱闸驱动供电，观察是否自动抱闸且无溜车。
  2. 测量断电到抱闸力完全建立的机械间隙时间，核对驱动器制动电阻与电源失电时序（失电为常闭弹簧制动而非电磁保持通电）。
  3. 模拟抱闸控制器与上位机通信线缆断开，确认通信丢失本身也触发抱闸。
- 失败时的安全行为：若失电后出现溜车或抱闸延迟超规格，立即恢复供电至安全态（若可安全恢复）并物理垫块固定、终止当日测试；保持断开动力电源。只读软件侧不会发出解抱闸或运动请求（`execute()` 一律拒绝），任何 `health()` 异常只把 `healthy` 置 False，不尝试通过软件重试恢复动力。
- 对应代码接口或测试：`rescuemind/adapters/base.py::RobotAdapter.execute`、`rescuemind/adapters/ros_health.py::RosHealthAdapter.execute`、`tests/test_adapters.py::test_ros_health_adapter_readonly_subscriptions_and_health_mapping`

### B-03 定位丢失（SLAM 断流 / 置信度崩塌）

- 验证归属：部分软件逻辑已由单测覆盖；真实 SLAM 驱动故障表现与物理停车链路属**硬件日才能验证**
- 如何验证：
  1. 在底盘静止抱闸态下，临时冻结/屏蔽定位话题（测试环境用 `ros2 topic pause`/网络命名空间丢包规则阻断定位话题，或拔下定位传感器网线，勿改动安全回路），持续观察超过 `DEFAULT_OBSERVATION_TTL_S`（当前占位 0.5 s，见 `docs/UNVERIFIED.md`）。
  2. 检查 `RosHealthAdapter.health()`：`localization_fresh` 变为 `False`、`localization_age_s` 持续增大、`healthy` 变为 `False`；调用 `observe()` 检查 `obs.expires_at <= now`（`obs.is_expired()` 为 True），送入 `BeliefMap.update()` 后 `last_rejection == "expired"`，且不更新 `belief.position`、不写入新的安全地面格。
  3. 另测“定位仍发但协方差发散/置信度低于门槛”场景：当 `confidence < DEFAULT_MIN_OBSERVATION_CONFIDENCE` 时，`BeliefMap.update` 必须返回 `last_rejection == "low_confidence"`，绝不把旧位置/旧地面当作新鲜安全状态。现场真实阈值需按 `docs/UNVERIFIED.md` 中该项的实测方法重新标定。
- 失败时的安全行为：定位不可信或过期时，认知层禁止发起依赖位置的任务；由于当前阶段处于只读模式且适配器零控制发布，底层硬件应保持原有抱闸/禁止运动状态。若上层已接入外部安全控制器，则由外部安全控制器按定位超时策略执行安全停（该外部控制器响应本身标为硬件日才能验证，不在本仓库代码内假设）。定位恢复后要求连续新鲜观测且操作员确认后才清除软件告警，不自动恢复任何自动任务。
- 对应代码接口或测试：`rescuemind/adapters/ros_health.py::RosHealthAdapter.observe`、`rescuemind/belief.py::BeliefMap.update`、`tests/test_adapters.py::test_ros_health_stale_data_expires_observation_and_health`、`tests/test_observation_freshness.py::test_low_confidence_observation_is_unknown_and_keeps_known_hazards`

### B-04 BMS 过期（电池遥测静默 / 数据陈旧）

- 验证归属：软件新鲜度判定已有单测；真实 BMS 驱动断流与电源接触器联动属**硬件日才能验证**
- 如何验证：
  1. 在抱闸保持状态下，用 ROS 2 网络规则阻断电池话题（默认 `/battery_state`）或停掉 BMS 发布节点，持续超过 `DEFAULT_BATTERY_STALE_S`（当前占位 2.0 s，见 `docs/UNVERIFIED.md`）。
  2. 核对 `RosHealthAdapter.health()` 中 `battery_fresh` 为 `False`、`battery_age_s` 超阈值、`healthy` 为 `False`。
  3. 验证未收到过电池数据或刚重启时 `observe().battery` 的行为：代码在无 BMS 百分比时保守给 `battery=0`（不伪造满电/安全电量）。另用 `ReplayRobotAdapter` 回放人为构造的陈旧 BMS 帧，验证过期观测被 `BeliefMap.update()` 按未知处理而不是合并。
- 失败时的安全行为：BMS 过期视为“电量未知而非满电”，任何基于电量包线的移动/救援提议不得放行（真机安全包线接入前同样禁止动作）；只读阶段 `execute()` 直接返回 `readonly_mode` 拒绝。若 BMS 同时伴随过流/过温诊断故障（`/diagnostics` level=2，`DIAGNOSTIC_STATUS_ERROR`），`health()["diagnostics_ok"]` 也必须变为 `False`，交由硬件保护回路处理。
- 对应代码接口或测试：`rescuemind/adapters/ros_health.py::RosHealthAdapter._battery_fresh`、`rescuemind/adapters/ros_health.py::DEFAULT_BATTERY_STALE_S`、`tests/test_adapters.py::test_ros_health_stale_data_expires_observation_and_health`

### B-05 通信中断（上位机与传感器网络 / DDS 断连）

- 验证归属：软件侧新鲜度与 `comms_up` 已有单测；真实网络断连表现属**硬件日才能验证**
- 如何验证：
  1. 在底盘静止抱闸态下断开上位机网线/关闭 Wi-Fi（或在测试网段施加 100% 丢包 iptables/nftables 规则），持续观察至少 2 倍 `DEFAULT_DIAGNOSTICS_STALE_S`（当前占位 5.0 s，见 `docs/UNVERIFIED.md`）。
  2. 检查 `health()`：`battery_fresh`/`localization_fresh`/`diagnostics_fresh` 按各自超时窗口相继变为 `False`，`comms_up`（`battery_fresh and localization_fresh`）在数据停止刷新后变为 `False`；`RosHealthAdapter.observe()` 的 `comms_up` 字段同步变为 `False`。
  3. 在 ROS 2 图中运行 `ros2 node info <node>` / `ros2 topic info --verbose`，确认适配器进程只有订阅连接，没有任何输出 publisher；恢复网络后检查不会补发任何积压控制指令（因为根本无控制 publisher）。
- 失败时的安全行为：通信中断期间软件不尝试任何降级为“按最后指令继续走”的逻辑（本阶段无控制输出；未来受限移动阶段的“失联安全停”必须在独立控制器上实现，不能靠 Python 补发停令）。进程在恢复网络后只按新到达的时间戳更新观测；过期期间 `BeliefMap.update` 拒绝过期帧并把涉及格退回未知。
- 对应代码接口或测试：`rescuemind/adapters/ros_health.py::RosHealthAdapter._subscriptions_live`、`rescuemind/adapters/ros_health.py::RosHealthAdapter.observe`、`tests/test_adapters.py::test_ros_health_adapter_readonly_subscriptions_and_health_mapping`

### B-06 主进程挂起后看门狗响应时间

- 验证归属：**硬件日才能验证**（Python 进程挂起/被 SIGSTOP 后，软件自身已无法测量或保证响应时间，必须由独立硬件看门狗计时）
- 如何验证：
  1. 确认存在独立于主 Python 进程/主控 SoC 的硬件看门狗或独立安全控制器心跳监控（不能把 Python `threading` 或 `rclpy` timer 当成硬件看门狗——`ROBOT_INTEGRATION.md` 已指出 Python 线程非硬实时）。核对看门狗超时配置来源文件与厂商参数，未实测参数先登记进 `docs/UNVERIFIED.md` 再用于验收。
  2. 在底盘静止/安全试验夹具下运行一个外部高精度计时器或示波器/逻辑分析仪（采样率需满足毫秒级分辨率），对主进程执行 `SIGSTOP`（暂停，进程完全停转但 OS 仍在）、死循环空转、以及 `SIGKILL`，同时停止一切应用层心跳/喂狗。
  3. 记录从“最后一次心跳/看门狗边沿”到“硬件看门狗输出触点翻转并触发驱动器断能/抱闸”的真实时间差（单位 ms），重复不少于 10 次，取最大值对照安全控制器规格书要求的上限；同时验证恢复主进程后不会自动复位看门狗锁存或自动重新使能动力。
  4. 注：本仓库阶段 1 的 `RosHealthAdapter` **不实现看门狗喂狗**（代码中不存在喂狗 publisher），因此测试时若外部系统配了喂狗节点需一并停掉或屏蔽以测纯硬件回路。
- 失败时的安全行为：若主进程 `SIGSTOP` 后看门狗未在规格书规定时间内切断动力/抱闸，或恢复主进程后自动复位使能，立即停止当日验收、保持动力断开与机械抱闸锁死，禁止进入任何带动力测试。软件进程侧在自身未退出但心跳陈旧时不发出“系统正常”的 `healthy=True`（`health()` 的 `healthy` 在电池/定位/诊断任一不新鲜时均为 `False`），但此布尔值不替代硬件看门狗。
- 对应代码接口或测试：`rescuemind/adapters/ros_health.py::RosHealthAdapter.health`、`docs/ROBOT_INTEGRATION.md`（阶段 2 看门狗职责要求，非已实现代码）、`tests/test_adapters.py::test_ros_health_stale_data_expires_observation_and_health`

## 2. 只读接口与数据契约现场复核项

### B-07 只读边界审计：零控制 publisher、execute 一律拒绝

- 验证归属：软件测试已覆盖（现场复核 ROS 2 图与话题连接）
- 如何验证：
  1. 启动 `RosHealthAdapter` 后执行 `ros2 node info <node_name>`，核对 `Publishers` 列表为空（或仅含 rclpy 内部默认参数事件话题，确认**没有任何 `geometry_msgs/msg/Twist`、`cmd_vel` 或底盘自定义控制消息类型的 publisher**）。
  2. 对适配器依次调用 10 个白名单工具的 `ToolCall` 调 `execute(call)`，确认返回 `ToolResult(ok=False, code="readonly_mode", outcome=ToolOutcome.DENIED)`，且调用前后电池话题/里程计位置没有任何由本适配器引发的改变。
- 失败时的安全行为：发现任何控制 publisher 或非拒绝 `execute` 返回时，立即关闭适配器进程并断开底盘网络，视为只读隔离失效；不得带着该适配器进入下一阶段。
- 对应代码接口或测试：`rescuemind/adapters/ros_health.py::RosHealthAdapter.execute`、`rescuemind/adapters/base.py::readonly_denial`、`tests/test_adapters.py::test_ros_health_adapter_readonly_subscriptions_and_health_mapping`

### B-08 观测元数据时钟同源与过期/低置信/乱序拒收现场比对

- 验证归属：软件测试已覆盖（现场复核真实观测记录与信念地图对照）
- 如何验证：
  1. 在硬件现场同时录制定位话题与 `RosHealthAdapter.observe()` 输出（注意确认两者时间基准一致），核对 `timestamp` 与 `time.monotonic()` 同源，而不是直接使用 ROS header 中的墙上时间戳（跨时钟域直接比较会产生虚假“过期”或虚假“新鲜”）。
  2. 人为注入乱序回放文件（`ReplayRobotAdapter`）并送入 `BeliefMap.update`，确认单调 `timestamp` 回退或 `tick` 回退返回 `last_rejection == "out_of_order"`，`belief.position`/`belief.tick` 不回退，且 footprint 内的已知地面被退回未知。
  3. 对照人工现场标注检查信念地图：任何未观测区域、过期区域或低置信区域不得出现 `safe_passable == True`；已知危险 `hazards` 不被低置信观测清除。
- 失败时的安全行为：现场若发现时钟混用、跨机器直接比较 `monotonic()` 或信念地图把未知填成安全地面，立即停用该信念结果驱动任何下游规划/展示“可通行”结论，仅保留只读原始日志，回到代码修复与单测补齐后再测。
- 对应代码接口或测试：`rescuemind/models.py::Observation.is_expired`、`rescuemind/adapters/replay.py::ReplayRobotAdapter.observe`、`tests/test_adapters.py::test_replay_out_of_order_lines_reported_and_rejected_by_belief`、`tests/test_observation_freshness.py::test_out_of_order_observation_does_not_rewind_belief`

## 3. 当日验收记录模板

| 编号 | 检查项 | 实测结果/测量值 | 是否通过 | 验证人/时间 | 失败处置记录 |
|---|---|---|---|---|---|
| B-01 | 硬件急停独立于主程序 | 待现场填写 | [ ] | | |
| B-02 | 失电抱闸 | 待现场填写 | [ ] | | |
| B-03 | 定位丢失 | 待现场填写 | [ ] | | |
| B-04 | BMS 过期 | 待现场填写 | [ ] | | |
| B-05 | 通信中断 | 待现场填写 | [ ] | | |
| B-06 | 主进程挂起后看门狗响应时间 | 待现场填写（max 实测 ms） | [ ] | | |
| B-07 | 只读边界审计 | 待现场填写 | [ ] | | |
| B-08 | 时钟同源与拒收策略比对 | 待现场填写 | [ ] | | |
