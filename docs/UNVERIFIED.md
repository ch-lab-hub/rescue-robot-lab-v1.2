# 未经实测参数登记表（UNVERIFIED）

本表登记代码中以行尾 `# [unverified]` 标记的命名常量。它们都是**工程占位值**，不是实测结果，也不能作为真机安全阈值使用。替换任何一项后必须同步更新本表，并补充对应的测量依据与回归测试。

一致性由 `python scripts/list_unverified.py` 双向校验（代码漏登记、文档多登记、值不一致、非命名常量标记均返回非零退出码），已接入 GitHub Actions CI 与 `make lint`。

| 常量名 | 当前值 | 代码位置 | 来源假设（为什么先取这个值） | 替换所需的实测/测量 |
|---|---|---|---|---|
| `DEFAULT_MIN_OBSERVATION_CONFIDENCE` | `0.6` | `rescuemind/belief.py` | 外部观测融合层默认置信度门槛的保守占位：低于该值的观测视为不可信，不写入信念地图。仿真内部观测默认 `confidence=1.0` 不受影响。 | 在目标定位/感知算法上采集带真值（动捕或全站仪）的数据集，绘制置信度-误差 ROC 曲线，按“低置信但误标为安全”的可接受漏检率标定门槛。 |
| `DEFAULT_REPLAY_TTL_S` | `1.0` | `rescuemind/adapters/replay.py` | 仅当回放 JSONL 行中 `expires_at` 为 `null` 时使用的默认有效期（秒），用于模拟在线健康观测的常见过期窗口；不是传感器延迟测量值。 | 对实际录制链路的端到端延迟（传感器采样→序列化→落盘→回放消费）做时间戳差统计（P50/P95/P99），按控制周期与延迟分位数重设。 |
| `DEFAULT_OBSERVATION_TTL_S` | `0.5` | `rescuemind/adapters/ros_health.py` | `RosHealthAdapter` 输出的定位置信观测有效期（秒），自最近一次定位消息到达本机单调时钟起算。占位假设定位源约 2 Hz 以上更新。 | 实测定位/SLAM 话题发布频率、抖动与丢帧间隔分布，结合最大允许外推误差确定 TTL。 |
| `DEFAULT_BATTERY_STALE_S` | `2.0` | `rescuemind/adapters/ros_health.py` | `health()` 判定 BMS 电池读数“新鲜”的最长时间（秒），超过后 `battery_fresh=False` 并拉低整体 `healthy`。 | 实测 BMS 驱动话题周期、总线拥堵与断连时的最大静默间隔；对照硬件低电量保护延迟确定阈值。 |
| `DEFAULT_DIAGNOSTICS_STALE_S` | `5.0` | `rescuemind/adapters/ros_health.py` | `health()` 判定 `/diagnostics` 数据“新鲜”的最长时间（秒），占位假设诊断聚合节点周期 ≤ 1 Hz。 | 实测现场 `/diagnostics` 聚合器实际发布周期与抖动，并验证断线时在要求时间内触发 `diagnostics_fresh=False`。 |
| `DEFAULT_COVARIANCE_CONFIDENCE_SCALE` | `1.0` | `rescuemind/adapters/ros_health.py` | 当定位消息不直接给出 `confidence` 字段时，用 `1 / (1 + scale * (var_x + var_y))` 把 x/y 方差映射为 [0,1] 置信度的形状系数；无量纲占位，未对应具体 SLAM 算法。 | 针对实际定位算法（如 AMCL/激光 SLAM）输出的协方差单位（m²）与真实位置误差分布做标定，拟合协方差→定位误差分位数的映射并验证误报率。 |
| `DEFAULT_SUBSCRIPTION_QOS_DEPTH` | `10` | `rescuemind/adapters/ros_health.py` | 未安装 ROS 2（测试替身注入）或未导入 `qos_profile_sensor_data` 时的回退订阅队列深度；在完整 ROS 2 环境下优先使用 `qos_profile_sensor_data`。 | 在目标计算单元与网络负载下测量订阅队列积压、消息丢弃率与回调延迟，选择满足实时性且不积压的 QoS 配置。 |
| `SIM_TICK_MONOTONIC_S` | `1.0` | `rescuemind/sim/adversarial.py` | 对抗仿真虚拟单调时钟中 1 个仿真 tick 映射的秒数（用于给回放/延迟观测打单调时间戳），不对应真实底盘时钟周期。 | 实测底盘传感器与控制环的实际 tick/控制周期时长分布，按平均步周期标定时间映射。 |
| `PRESET_DELAY_TICKS` | `2` | `rescuemind/sim/adversarial.py` | 默认对抗扫描的观测延迟配置取 2 tick（处于需求给定 1–3 tick 区间的中档），非实测网络延迟。 | 在目标通信链路与 ROS 2 DDS 队列下实测端到端观测延迟 tick 分布（P50/P95/P99），按实测分位数配置扫描档位。 |
| `PRESET_PACKET_LOSS_RATE` | `0.3` | `rescuemind/sim/adversarial.py` | 默认丢包率取 0.3（30%）作为重度丢包压力测试档位，非现场实测丢包率。 | 现场无线/有线网络在实际距离、遮挡和干扰下的吞吐与丢包统计（如 iperf/DDS 样本丢失计数），按实测档位替换。 |
| `PRESET_DRIFT_CELLS` | `1` | `rescuemind/sim/adversarial.py` | 定位漂移幅度取 1 格（±1 格），以离散格网最小非零偏移建模 SLAM 系统偏差。 | 在已知地标/动捕真值下测量定位置信区间的位置误差（米），换算为等效离散格数（除以单格物理尺寸）确定偏移档位。 |
| `PRESET_RISK_STALE_TICKS` | `10` | `rescuemind/sim/adversarial.py` | 风险读数样本保持窗口取 10 tick（模拟传感器缓存未刷新/遥测节流导致的风险值冻结时长），非实测保持时间。 | 实测风险/气体/热成像传感器内部滤波保持时间与上报节流间隔，统计读数不变而真值变化的最大持续时间。 |
| `PRESET_BMS_JUMP_DELTA` | `20` | `rescuemind/sim/adversarial.py` | BMS 电量读数单次跳变幅度取 20 个百分点（放电单位与仿真 1 步 1 电量的刻度对齐），模拟电压回弹/估算 SOC 突跳。 | 采集真实 BMS 在加速、负载突变与低温下的电压/SOC 估算跳变序列，统计相邻采样最大偏差分布取 P95 作为跳变幅度。 |
| `PRESET_BMS_JUMP_PROBABILITY` | `0.25` | `rescuemind/sim/adversarial.py` | 每次观测发生 BMS 跳变的概率取 0.25（25%），作为故障压力注入假设，非实测跳变频率。 | 长时间录制 BMS 原始上报流，统计单位时间/单位样本的跳变事件发生率并换算为每观测概率。 |
| `PRESET_STUCK_PROBABILITY` | `0.3` | `rescuemind/sim/adversarial.py` | 运动卡死概率取 0.3（30%），模拟障碍/机械卡滞下指令执行失败的频率上限压力场景。 | 封闭试验场在不同地面材质/坡度/载荷下实测移动指令失败或位置不动（电机堵转）事件率，按任务与路况分层统计。 |
