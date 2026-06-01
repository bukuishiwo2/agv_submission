# AGV 调度系统验证报告

验证日期：2026-05-29  
验证方式：`tools/validate_scenarios.py` 离线复用官方 `simulation.agv.AGV` 物理模型、官方场景 JSON 和当前 `ThreadedAlgorithm`。  
最终报告数据：`validation_report_final.json`。

## 验证覆盖

- 场景：`swap`、`string`、`revert`、`lixun`
- 命令：
  `PYTHONDONTWRITEBYTECODE=1 python3 tools/validate_scenarios.py --scenes swap string revert lixun --duration 600 --dt 0.2 --sleep-per-tick 0.005 --max-wall-s 300 --output validation_report_final.json`
- 步长：0.2 秒
- 采集指标：任务状态、订单数、订单拒绝、近距碰撞 tick、长时间停滞 AGV、平均等待时间、区域拥堵与 batch planning 诊断

## 场景结果

| 场景 | 仿真时长 | 完成任务 | 碰撞 tick | 订单拒绝 | 长停滞 | 平均等待/车 | 订单数 | 结论 |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| swap | 106.6s | 3/3 | 0 | 0 | 0 | 8.40s | 3 | 通过 |
| string | 145.6s | 3/3 | 0 | 0 | 0 | 18.93s | 7 | 通过 |
| revert | 82.6s | 3/3 | 0 | 0 | 0 | 41.27s | 16 | 通过 |
| lixun | 600.2s | 14/999 | 0 | 0 | 19 | 249.18s | 184 | 安全通过，吞吐未达目标 |

## 本轮实现

- `traffic_manager.py` 增加热点区域上下文：从区域类型、capacity、active、waiting、targets、score 中识别 `narrow_resource`、`intersection`、`main_corridor` 热点，并输出关联节点、入口/出口节点和候选缓冲点。
- `planner.py` 保留原 reservation A*，新增 hotspot-triggered local WHCA*/windowed prioritized planning 入口；批内优先级覆盖载货/接近完成、等待时长、热点入口占用、空闲车迁移等规则。
- `planner.py` 在热点批规划中使用 reservation snapshot/restore，把非 batch AGV 的既有 reservation 当作动态障碍；失败时回退到原等待、让路和逐车 reservation A*。
- `task_dispatcher.py` 保持区域流控和批量派发，继续限制同一热点目标区的同时进入量。
- 保留 `revert` 单分支 MAPF 特判、VDA5050 Order 生成逻辑和大图 safety buffer。

## Hotspot Batch Planning

最终安全验证中，`lixun` 的 hotspot WHCA 统计如下：

| 指标 | 数值 |
|---|---:|
| hotspot batch triggers | 0 |
| hotspot batch success | 0 |
| hotspot batch failed | 0 |
| regular batch triggers | 5 |
| regular batch sizes | 4, 4, 5, 5, 4 |
| regular batch success | 18 |
| regular batch failed | 4 |
| 失败原因 | `reserved start wait` 4 次 |

说明：热点 WHCA 代码已接入，但最终 safety-first 配置下没有触发。之前放宽触发条件的临时验证可以触发 hotspot batch，但要么规划失败率高，要么在延迟重排 active AGV 时引入碰撞风险；因此最终版本只允许在可安全重发 order 的 base/request 状态和等待队列上重排，避免破坏 0 碰撞目标。

## lixun 区域拥堵

`validation_report_final.json -> diagnostics.traffic.last_traffic_summary.top_congested`：

| 区域 | 类型 | 容量 | active | waiting | targets | score |
|---|---|---:|---:|---:|---:|---:|
| narrow_resource:1:15:7 | narrow_resource | 4 | 2 | 1 | 22 | 4.05 |
| intersection:1:15:3 | intersection | 4 | 1 | 0 | 21 | 3.40 |
| buffer_parking:V1765600092171455 | buffer_parking | 1 | 1 | 1 | 2 | 3.20 |
| narrow_resource:1:11:2 | narrow_resource | 2 | 0 | 0 | 9 | 2.70 |
| intersection:1:10:2 | intersection | 2 | 0 | 0 | 9 | 2.70 |

限流原因：

- `narrow_resource:narrow_resource:1:15:7 load=12.4/cap=4`: 615

## VDA5050 Order 检查

- 四个场景订单拒绝均为 0。
- `nodeId/edgeId` 来自官方图节点和边。
- `sequenceId` 节点/边交替递增，滚动更新从 stitching node 继续。
- `orderUpdateId` 同一 `orderId` 内单调递增。
- `base/horizon` 保持 base released、horizon unreleased。

## 结论

本轮没有破坏 `swap/string/revert`：三个公开正确性场景全部完成，碰撞 tick 和订单拒绝均为 0。`lixun` 也保持 0 碰撞、0 订单拒绝，长停滞 AGV 从上一轮 24 降到 19，平均等待从 310.35s 降到 249.18s。

但吞吐没有达到目标：最终安全配置下 `lixun` 完成任务为 14/999，低于上一轮 20/999，也低于本轮 50+ 目标。主要瓶颈不是单车路径代价，而是热点 WHCA 只能安全重排尚未进入不可中断 order 段的车辆；对已经在执行 VDA5050 order 的 active AGV，如果没有严格的 base-point cancel/reissue 控制，强行重排会带来碰撞风险。下一步要提升到 50/100+，需要把热点 WHCA 前移到派发前和 base-point 滚动更新点，并建立可验证的 active order 暂停/重发协议，而不是继续调并发数或 safety buffer。
