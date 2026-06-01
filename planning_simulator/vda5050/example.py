"""VDA5050 Usage Example"""

import time
import logging
import sys
import os

# 添加项目根目录到Python路径
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from vda5050 import VDA5050Client
from vda5050.structs import (
    Order, Header, Node, Edge, NodePosition, Action,
    State, InstantActions
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


def state_update_callback(state: State):
    """Callback function for handling state updates from AGV"""
    logger.info(f"收到AGV状态更新:")
    logger.info(f"  - 订单ID: {state.orderId}")
    logger.info(f"  - 最后节点: {state.lastNodeId}")
    logger.info(f"  - 位置: ({state.agvPosition.x:.2f}, {state.agvPosition.y:.2f})")
    logger.info(f"  - 角度: {state.agvPosition.theta:.2f} rad")
    logger.info(f"  - 电池电量: {state.batteryState.batteryCharge:.1f}%")
    logger.info(f"  - 运行中: {state.driving}")
    logger.info(f"  - 操作模式: {state.operatingMode}")
    
    # 显示错误信息
    if state.errors:
        logger.warning(f"  - 错误数量: {len(state.errors)}")
        for error in state.errors:
            logger.warning(f"    * {error.errorType}: {error.errorDescription}")


def connection_callback(connection):
    """Callback function for handling connection status updates"""
    logger.info(f"AGV连接状态: {connection.connectionState}")


def create_sample_order(
    manufacturer: str,
    serial_number: str,
    order_id: str = "ORDER_001",
    map_id: str = "map_1"
) -> Order:
    """
    创建一个示例订单
    
    该订单包含3个节点和2条边，形成一个简单的路径
    """
    # 创建Header
    header = Header.create(manufacturer, serial_number)
    
    # 创建节点
    nodes = [
        Node(
            nodeId="node_1",
            sequenceId=0,
            released=True,
            nodePosition=NodePosition(
                x=0.0,
                y=0.0,
                theta=0.0,
                mapId=map_id
            ),
            actions=[
                Action(
                    actionId="action_start",
                    actionType="startCharging",
                    blockingType="HARD"
                )
            ]
        ),
        Node(
            nodeId="node_2",
            sequenceId=2,
            released=True,
            nodePosition=NodePosition(
                x=10.0,
                y=0.0,
                theta=0.0,
                mapId=map_id
            ),
            actions=[]
        ),
        Node(
            nodeId="node_3",
            sequenceId=4,
            released=True,
            nodePosition=NodePosition(
                x=10.0,
                y=10.0,
                theta=1.57,  # 90 degrees
                mapId=map_id
            ),
            actions=[
                Action(
                    actionId="action_end",
                    actionType="stopCharging",
                    blockingType="HARD"
                )
            ]
        )
    ]
    
    # 创建边
    edges = [
        Edge(
            edgeId="edge_1",
            sequenceId=1,
            startNodeId="node_1",
            endNodeId="node_2",
            released=True,
            maxSpeed=2.0,
            actions=[]
        ),
        Edge(
            edgeId="edge_2",
            sequenceId=3,
            startNodeId="node_2",
            endNodeId="node_3",
            released=True,
            maxSpeed=1.5,
            actions=[]
        )
    ]
    
    # 创建订单
    order = Order(
        header=header,
        orderId=order_id,
        orderUpdateId=0,
        nodes=nodes,
        edges=edges
    )
    
    return order


def main():
    """主函数：演示VDA5050客户端的使用"""
    
    # 配置参数
    BROKER_HOST = "172.16.160.207"  # MQTT broker地址
    BROKER_PORT = 1883  # MQTT broker端口
    MANUFACTURER = "AGV_Simulator"
    SERIAL_NUMBER = "AGV_001"
    
    # 创建VDA5050客户端
    logger.info("创建VDA5050客户端...")
    client = VDA5050Client(
        broker_host=BROKER_HOST,
        broker_port=BROKER_PORT,
        manufacturer=MANUFACTURER,
        qos=1
    )
    
    # 连接到MQTT broker
    logger.info("连接到MQTT broker...")
    if not client.connect():
        logger.error("无法连接到MQTT broker，退出程序")
        return
    
    # 等待连接建立
    time.sleep(1)
    
    if not client.is_connected:
        logger.error("MQTT连接未建立，退出程序")
        return
    
    # 订阅AGV状态更新
    logger.info(f"订阅AGV {SERIAL_NUMBER} 的状态更新...")
    client.subscribe_to_agv_state(SERIAL_NUMBER, state_update_callback)
    
    # 订阅AGV连接状态
    logger.info(f"订阅AGV {SERIAL_NUMBER} 的连接状态...")
    client.subscribe_to_agv_connection(SERIAL_NUMBER, connection_callback)
    
    # 等待订阅生效
    time.sleep(1)
    
    # 创建并发送订单
    logger.info("创建示例订单...")
    order = create_sample_order(MANUFACTURER, SERIAL_NUMBER)
    
    logger.info(f"发送订单 {order.orderId} 到AGV {SERIAL_NUMBER}...")
    if client.send_order(SERIAL_NUMBER, order):
        logger.info("订单发送成功！")
    else:
        logger.error("订单发送失败！")
    
    # 发送即时动作示例
    logger.info("\n等待5秒后发送即时动作...")
    time.sleep(5)
    
    instant_actions = InstantActions(
        header=Header.create(MANUFACTURER, SERIAL_NUMBER),
        actions=[
            Action(
                actionId="instant_action_1",
                actionType="pause",
                blockingType="HARD",
                actionDescription="暂停AGV运动"
            )
        ]
    )
    
    logger.info("发送即时动作...")
    if client.send_instant_actions(SERIAL_NUMBER, instant_actions):
        logger.info("即时动作发送成功！")
    else:
        logger.error("即时动作发送失败！")
    
    # 保持程序运行以接收状态更新
    logger.info("\n监听状态更新（按Ctrl+C退出）...")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("\n接收到中断信号，正在退出...")
    
    # 断开连接
    client.disconnect()
    logger.info("程序结束")


if __name__ == "__main__":
    main()

