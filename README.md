# AGV 多机调度比赛提交包

本提交包基于官方 `planning_simulator`，核心逻辑集中在 `planning_simulator/algorithms/agv_scheduler/`，只改动算法入口和算法包，便于评委用官方仿真器覆盖其他目录。

## 算法结构

- `threaded_algorithm.py`：官方算法入口，装配智能任务派发器和路径规划器。
- `agv_scheduler/task_dispatcher.py`：任务派发、状态推进、多终点任务、低电量充电请求。
- `agv_scheduler/planner.py`：滚动窗口路径规划、reservation A*、VDA5050 Order 下发。
- `agv_scheduler/graph_adapter.py`：快速图查询、边资源识别、最短路缓存。
- `agv_scheduler/reservation_table.py`：节点、边、窄道、电梯、充电桩资源占用。
- `agv_scheduler/vda_order.py`：`orderId/orderUpdateId/sequenceId/base/horizon` 生成。
- `agv_scheduler/battery_manager.py`：兼容式电量风险评估和机会充电。
- `agv_scheduler/task_optimizer.py`：多终点排序和合单判定基础能力。

## 运行

```bash
cd planning_simulator
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
pip install pybind11
pip install -e ecbs_standalone
python app.py
```

浏览器打开 `http://localhost:5000`，加载 `swap/string/revert/lixun` 场景回归。

## Docker

```bash
docker build -t agv-planner .
docker run --rm -p 5000:5000 agv-planner
```

## 降级策略

公开场景缺少载重、体积、真实充电桩状态、动态封路等字段时，算法会自动降级为保守任务派发和无冲突滚动路径规划；字段存在时启用电量风险、充电站和资源互斥策略。
