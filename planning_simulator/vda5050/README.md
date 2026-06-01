# VDA5050 Python Implementation

VDA5050协议的Python实现，用于AGV车辆的通信控制。

## 功能特性

- ✅ 完整的VDA5050数据结构（Python数据类）
- ✅ MQTT客户端，支持Order下发和State接收
- ✅ 支持即时动作（Instant Actions）
- ✅ 支持连接状态监控
- ✅ 自动JSON序列化/反序列化
- ✅ 线程安全的回调处理

## 目录结构

```
vda5050/
├── __init__.py          # 包初始化
├── structs.py           # VDA5050数据结构定义
├── mqtt_client.py       # MQTT客户端实现
├── example.py           # 使用示例
└── README.md           # 本文档
```

## 安装依赖

```bash
pip install paho-mqtt
```

## 快速开始

### 1. 创建客户端

```python
from vda5050 import VDA5050Client

# 创建客户端
client = VDA5050Client(
    broker_host="localhost",
    broker_port=1883,
    manufacturer="AGV_Simulator",
    qos=1
)

# 连接到MQTT broker
client.connect()
```

### 2. 订阅AGV状态

```python
def state_callback(state):
    print(f"AGV位置: ({state.agvPosition.x}, {state.agvPosition.y})")
    print(f"电池电量: {state.batteryState.batteryCharge}%")

# 订阅状态更新
client.subscribe_to_agv_state("AGV_001", state_callback)
```

### 3. 发送订单

```python
from vda5050.structs import Order, Header, Node, Edge, NodePosition

# 创建订单
order = Order(
    header=Header.create("AGV_Simulator", "AGV_001"),
    orderId="ORDER_001",
    orderUpdateId=0,
    nodes=[
        Node(
            nodeId="node_1",
            sequenceId=0,
            released=True,
            nodePosition=NodePosition(
                x=0.0, y=0.0, theta=0.0, mapId="map_1"
            ),
            actions=[]
        ),
        Node(
            nodeId="node_2",
            sequenceId=2,
            released=True,
            nodePosition=NodePosition(
                x=10.0, y=0.0, theta=0.0, mapId="map_1"
            ),
            actions=[]
        )
    ],
    edges=[
        Edge(
            edgeId="edge_1",
            sequenceId=1,
            startNodeId="node_1",
            endNodeId="node_2",
            released=True,
            maxSpeed=2.0,
            actions=[]
        )
    ]
)

# 发送订单
client.send_order("AGV_001", order)
```

### 4. 发送即时动作

```python
from vda5050.structs import InstantActions, Action

instant_actions = InstantActions(
    header=Header.create("AGV_Simulator", "AGV_001"),
    actions=[
        Action(
            actionId="action_1",
            actionType="pause",
            blockingType="HARD"
        )
    ]
)

client.send_instant_actions("AGV_001", instant_actions)
```

## MQTT Topic格式

VDA5050使用以下topic格式：

```
{interfaceName}/{majorVersion}/{manufacturer}/{serialNumber}/{topic}
```

示例：
- 订单下发: `uagv/v2/AGV_Simulator/AGV_001/order`
- 状态上报: `uagv/v2/AGV_Simulator/AGV_001/state`
- 即时动作: `uagv/v2/AGV_Simulator/AGV_001/instantActions`
- 连接状态: `uagv/v2/AGV_Simulator/AGV_001/connection`

## 主要数据结构

### Order（订单）
包含AGV需要执行的完整路径，由节点（Nodes）和边（Edges）组成。

### State（状态）
AGV定期上报的状态信息，包括：
- 位置信息
- 电池状态
- 当前执行的订单
- 动作状态
- 错误和信息

### Node（节点）
路径中的一个点，可以包含：
- 位置坐标
- 要执行的动作

### Edge（边）
连接两个节点的路径段，可以包含：
- 速度限制
- 路径约束
- 要执行的动作

### Action（动作）
AGV需要执行的操作，例如：
- 充电
- 装载/卸载
- 暂停/继续
- 自定义动作

## 运行示例

```bash
cd /Users/admin/wss/AGV_Simulator
python -m vda5050.example
```

注意：运行前需要确保MQTT broker正在运行。

## 启动MQTT Broker（测试用）

如果没有MQTT broker，可以使用Mosquitto：

```bash
# macOS
brew install mosquitto
brew services start mosquitto

# Linux
sudo apt-get install mosquitto
sudo systemctl start mosquitto

# 或使用Docker
docker run -d -p 1883:1883 eclipse-mosquitto
```

## API参考

### VDA5050Client类

#### 构造函数
```python
VDA5050Client(
    broker_host: str,           # MQTT broker地址
    broker_port: int = 1883,    # MQTT broker端口
    manufacturer: str = "AGV_Simulator",  # 制造商名称
    qos: int = 1,               # MQTT QoS级别
    interface_name: str = "uagv",  # 接口名称
    major_version: str = "v2",     # VDA5050版本
    username: Optional[str] = None,  # MQTT用户名
    password: Optional[str] = None   # MQTT密码
)
```

#### 主要方法

- `connect() -> bool`: 连接到MQTT broker
- `disconnect()`: 断开连接
- `subscribe_to_agv_state(serial_number, callback)`: 订阅AGV状态
- `subscribe_to_agv_connection(serial_number, callback)`: 订阅连接状态
- `send_order(serial_number, order) -> bool`: 发送订单
- `send_instant_actions(serial_number, actions) -> bool`: 发送即时动作
- `is_connected: bool`: 检查连接状态

## 注意事项

1. **QoS级别**：建议使用QoS 1或2以确保消息可靠传输
2. **序列号**：每个AGV必须有唯一的序列号
3. **订单更新**：更新订单时需要递增orderUpdateId
4. **节点和边的sequenceId**：必须按顺序递增，边的sequenceId在其起止节点之间
5. **线程安全**：回调函数可能在不同线程中调用，注意线程安全

## 版本兼容性

- VDA5050版本: 2.0.0
- Python版本: 3.7+
- MQTT协议版本: 3.1.1

## 许可证

MIT License

## 贡献

欢迎提交问题和拉取请求！

