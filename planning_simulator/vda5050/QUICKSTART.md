# VDA5050 快速入门指南

## 📋 目录

1. [安装依赖](#安装依赖)
2. [基本使用](#基本使用)
3. [完整示例](#完整示例)
4. [常见场景](#常见场景)
5. [故障排除](#故障排除)

## 🔧 安装依赖

```bash
cd /Users/admin/wss/AGV_Simulator
pip install -r requirements.txt
```

或者单独安装MQTT库：

```bash
pip install paho-mqtt
```

## 🚀 基本使用

### 1. 导入模块

```python
from vda5050 import VDA5050Client
from vda5050.structs import (
    Order, Header, Node, Edge, NodePosition, Action,
    InstantActions
)
```

### 2. 创建客户端并连接

```python
# 创建客户端
client = VDA5050Client(
    broker_host="localhost",      # MQTT broker地址
    broker_port=1883,              # MQTT端口
    manufacturer="AGV_Simulator",  # 制造商名称
    qos=1                          # 消息质量等级
)

# 连接到broker
client.connect()
```

### 3. 订阅AGV状态

```python
def on_state_update(state):
    """处理AGV状态更新"""
    print(f"AGV位置: ({state.agvPosition.x:.2f}, {state.agvPosition.y:.2f})")
    print(f"电池: {state.batteryState.batteryCharge:.1f}%")
    print(f"运行中: {state.driving}")

# 订阅AGV_001的状态
client.subscribe_to_agv_state("AGV_001", on_state_update)
```

### 4. 发送订单

```python
# 创建订单
order = Order(
    header=Header.create("AGV_Simulator", "AGV_001"),
    orderId="ORDER_001",
    orderUpdateId=0,
    nodes=[
        Node(
            nodeId="start",
            sequenceId=0,
            released=True,
            nodePosition=NodePosition(
                x=0.0, y=0.0, theta=0.0, mapId="warehouse_map"
            ),
            actions=[]
        ),
        Node(
            nodeId="goal",
            sequenceId=2,
            released=True,
            nodePosition=NodePosition(
                x=10.0, y=5.0, theta=1.57, mapId="warehouse_map"
            ),
            actions=[]
        )
    ],
    edges=[
        Edge(
            edgeId="path_1",
            sequenceId=1,
            startNodeId="start",
            endNodeId="goal",
            released=True,
            maxSpeed=2.0,
            actions=[]
        )
    ]
)

# 发送订单
client.send_order("AGV_001", order)
```

## 📝 完整示例

运行提供的示例程序：

```bash
cd /Users/admin/wss/AGV_Simulator
python3 -m vda5050.example
```

> 注意：运行前需要确保MQTT broker正在运行

## 🎯 常见场景

### 场景1: 发送带动作的订单

```python
# 创建带有装载动作的节点
pickup_node = Node(
    nodeId="pickup_point",
    sequenceId=0,
    released=True,
    nodePosition=NodePosition(
        x=5.0, y=3.0, theta=0.0, mapId="warehouse_map"
    ),
    actions=[
        Action(
            actionId="pick_001",
            actionType="pick",
            blockingType="HARD",
            actionDescription="拾取货物"
        )
    ]
)

# 创建带有卸载动作的节点
dropoff_node = Node(
    nodeId="dropoff_point",
    sequenceId=2,
    released=True,
    nodePosition=NodePosition(
        x=15.0, y=8.0, theta=1.57, mapId="warehouse_map"
    ),
    actions=[
        Action(
            actionId="place_001",
            actionType="drop",
            blockingType="HARD",
            actionDescription="放置货物"
        )
    ]
)
```

### 场景2: 发送即时动作（暂停/继续）

```python
# 暂停AGV
pause_action = InstantActions(
    header=Header.create("AGV_Simulator", "AGV_001"),
    actions=[
        Action(
            actionId="pause_001",
            actionType="pause",
            blockingType="HARD"
        )
    ]
)
client.send_instant_actions("AGV_001", pause_action)

# 继续执行
resume_action = InstantActions(
    header=Header.create("AGV_Simulator", "AGV_001"),
    actions=[
        Action(
            actionId="resume_001",
            actionType="resume",
            blockingType="HARD"
        )
    ]
)
client.send_instant_actions("AGV_001", resume_action)
```

### 场景3: 更新订单

```python
# 更新现有订单（增加orderUpdateId）
updated_order = Order(
    header=Header.create("AGV_Simulator", "AGV_001"),
    orderId="ORDER_001",
    orderUpdateId=1,  # 递增版本号
    nodes=[...],      # 新的节点列表
    edges=[...]       # 新的边列表
)
client.send_order("AGV_001", updated_order)
```

### 场景4: 监控多个AGV

```python
# AGV状态回调
def on_agv1_state(state):
    print(f"AGV1位置: ({state.agvPosition.x}, {state.agvPosition.y})")

def on_agv2_state(state):
    print(f"AGV2位置: ({state.agvPosition.x}, {state.agvPosition.y})")

# 订阅多个AGV
client.subscribe_to_agv_state("AGV_001", on_agv1_state)
client.subscribe_to_agv_state("AGV_002", on_agv2_state)
```

## 🔍 故障排除

### 问题1: 无法连接到MQTT broker

**症状**: `Failed to connect to MQTT broker`

**解决方案**:
1. 确保MQTT broker正在运行：
   ```bash
   # 检查mosquitto是否运行
   ps aux | grep mosquitto
   
   # 启动mosquitto (macOS)
   brew services start mosquitto
   
   # 启动mosquitto (Linux)
   sudo systemctl start mosquitto
   ```

2. 检查防火墙设置
3. 确认broker地址和端口正确

### 问题2: 消息未收到

**症状**: 订阅后收不到state更新

**可能原因**:
1. AGV端未发送state消息
2. Topic不匹配
3. QoS设置问题

**解决方案**:
```python
# 使用MQTT客户端工具测试
# mosquitto_sub -h localhost -t "uagv/v2/AGV_Simulator/AGV_001/state" -v
```

### 问题3: 序列化错误

**症状**: JSON序列化失败

**解决方案**:
```python
# 使用to_dict转换并查看结果
from vda5050.structs import to_dict
import json

order_dict = to_dict(order)
print(json.dumps(order_dict, indent=2))
```

### 问题4: paho-mqtt未安装

**症状**: `ModuleNotFoundError: No module named 'paho'`

**解决方案**:
```bash
pip install paho-mqtt==1.6.1
```

## 📚 更多资源

- **完整文档**: 查看 `vda5050/README.md`
- **示例代码**: 查看 `vda5050/example.py`
- **结构体测试**: 运行 `python3 -m vda5050.test_structs`
- **VDA5050规范**: [VDA5050官方文档](https://github.com/VDA5050/VDA5050)

## 💡 最佳实践

1. **订单ID管理**: 使用唯一的订单ID，避免冲突
2. **序列ID**: 节点和边的sequenceId必须严格递增
3. **错误处理**: 始终检查send方法的返回值
4. **连接管理**: 在程序退出时调用`client.disconnect()`
5. **线程安全**: 回调函数中的代码应该是线程安全的

## 🎓 下一步

1. 阅读完整的VDA5050规范
2. 根据实际AGV调整动作类型和参数
3. 实现AGV端的state发布逻辑
4. 添加错误处理和日志记录
5. 实现订单队列管理

---

如有问题，请查看`vda5050/README.md`或提交issue。

