"""测试VDA5050结构体的序列化和反序列化"""

import json
import sys
import os

# 添加项目根目录到Python路径
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from vda5050.structs import (
    Order, Header, Node, Edge, NodePosition, Action,
    State, AgvPosition, BatteryState, SafetyState,
    to_dict, from_json
)


def test_order_serialization():
    """测试Order的序列化"""
    print("=" * 60)
    print("测试Order序列化")
    print("=" * 60)
    
    # 创建一个订单
    order = Order(
        header=Header.create("TestManufacturer", "AGV_TEST_001"),
        orderId="TEST_ORDER_001",
        orderUpdateId=0,
        nodes=[
            Node(
                nodeId="node_1",
                sequenceId=0,
                released=True,
                nodePosition=NodePosition(
                    x=0.0,
                    y=0.0,
                    theta=0.0,
                    mapId="test_map"
                ),
                actions=[
                    Action(
                        actionId="action_1",
                        actionType="startCharging",
                        blockingType="HARD",
                        actionDescription="开始充电"
                    )
                ]
            ),
            Node(
                nodeId="node_2",
                sequenceId=2,
                released=True,
                nodePosition=NodePosition(
                    x=10.0,
                    y=5.0,
                    theta=1.57,
                    mapId="test_map"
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
    
    # 转换为字典
    order_dict = to_dict(order)
    
    # 转换为JSON
    order_json = json.dumps(order_dict, indent=2, ensure_ascii=False)
    print("订单JSON:")
    print(order_json)
    
    # 从JSON反序列化
    order_dict_loaded = json.loads(order_json)
    order_loaded = from_json(order_dict_loaded, Order)
    
    # 验证
    assert order_loaded.orderId == order.orderId
    assert len(order_loaded.nodes) == 2
    assert len(order_loaded.edges) == 1
    assert order_loaded.nodes[0].nodePosition.x == 0.0
    
    print("\n✅ Order序列化/反序列化测试通过!")
    return True


def test_state_deserialization():
    """测试State的反序列化"""
    print("\n" + "=" * 60)
    print("测试State反序列化")
    print("=" * 60)
    
    # 模拟从AGV接收到的State JSON
    state_json = """
    {
        "header": {
            "headerId": 12345,
            "timestamp": "2024-01-01T12:00:00Z",
            "version": "2.0.0",
            "manufacturer": "TestManufacturer",
            "serialNumber": "AGV_TEST_001"
        },
        "orderId": "TEST_ORDER_001",
        "orderUpdateId": 0,
        "lastNodeId": "node_1",
        "lastNodeSequenceId": 0,
        "nodeStates": [],
        "edgeStates": [],
        "agvPosition": {
            "positionInitialized": true,
            "x": 5.5,
            "y": 2.3,
            "theta": 0.785,
            "mapId": "test_map",
            "localizationScore": 0.95
        },
        "actionStates": [],
        "batteryState": {
            "batteryCharge": 85.5,
            "charging": false,
            "batteryVoltage": 48.2,
            "reach": 12000.0
        },
        "operatingMode": "AUTOMATIC",
        "safetyState": {
            "eStop": "NONE",
            "fieldViolation": false
        },
        "errors": [],
        "information": [],
        "driving": true,
        "paused": false
    }
    """
    
    # 反序列化
    state_dict = json.loads(state_json)
    state = from_json(state_dict, State)
    
    # 验证
    print(f"\n状态信息:")
    print(f"  订单ID: {state.orderId}")
    print(f"  最后节点: {state.lastNodeId}")
    print(f"  位置: ({state.agvPosition.x:.2f}, {state.agvPosition.y:.2f})")
    print(f"  角度: {state.agvPosition.theta:.2f} rad")
    print(f"  电池电量: {state.batteryState.batteryCharge:.1f}%")
    print(f"  电池电压: {state.batteryState.batteryVoltage:.1f}V")
    print(f"  运行中: {state.driving}")
    print(f"  操作模式: {state.operatingMode}")
    print(f"  紧急停止: {state.safetyState.eStop}")
    
    assert state.orderId == "TEST_ORDER_001"
    assert state.agvPosition.x == 5.5
    assert state.batteryState.batteryCharge == 85.5
    assert state.driving == True
    
    print("\n✅ State反序列化测试通过!")
    return True


def test_optional_fields():
    """测试可选字段的处理"""
    print("\n" + "=" * 60)
    print("测试可选字段")
    print("=" * 60)
    
    # 创建一个只有必填字段的Node
    node = Node(
        nodeId="test_node",
        sequenceId=0,
        released=True,
        actions=[]
    )
    
    # 转换为字典
    node_dict = to_dict(node)
    
    print("Node字典 (应该不包含None值):")
    print(json.dumps(node_dict, indent=2))
    
    # 验证不包含None值
    assert "description" not in node_dict
    assert "nodePosition" not in node_dict
    
    print("\n✅ 可选字段测试通过!")
    return True


def main():
    """运行所有测试"""
    print("\n" + "🔬" * 30)
    print("VDA5050 结构体测试")
    print("🔬" * 30 + "\n")
    
    try:
        test_order_serialization()
        test_state_deserialization()
        test_optional_fields()
        
        print("\n" + "=" * 60)
        print("✅ 所有测试通过!")
        print("=" * 60 + "\n")
        
    except Exception as e:
        print(f"\n❌ 测试失败: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main()

