"""真实AGV实现 - 支持仿真AGV和真实AGV

仿真AGV直接使用原来的AGV类，真实AGV继承AGV类并重写特定方法。
"""

from typing import Dict, List, Any, Optional
from datetime import datetime
from simulation.agv import AGV

# 尝试导入VDA5050相关模块
try:
    from vda5050.structs import Order as VDAOrder, Header, Node as VDANode, Edge as VDAEdge, NodePosition, Action as VDAAction, State as VDAState
    VDA5050_AVAILABLE = True
except ImportError:
    VDA5050_AVAILABLE = False
    VDAOrder = None
    Header = None
    VDANode = None
    VDAEdge = None
    NodePosition = None
    VDAAction = None
    VDAState = None


class RealAGV(AGV):
    """真实AGV类 - 继承AGV类，重写订单接收和物理更新方法"""
    
    def __init__(self, data: Dict[str, Any], mqtt_client=None):
        """
        初始化真实AGV
        
        Args:
            data: 包含AGV属性的字典
            mqtt_client: VDA5050 MQTT客户端（可选）
        """
        super().__init__(data)
        # MQTT序列号（用于VDA5050通信）
        self.serial_number = data.get('serial_number', self.name)
        # 制造商名称（用于VDA5050 topic）
        self.manufacturer = data.get('manufacturer', 'YUNJI')
        # MQTT客户端
        self.mqtt_client = mqtt_client
        # 标记为真实AGV
        self.mode = 'real'
    
    def _convert_to_vda5050_order(self, order_data: Dict[str, Any]) -> VDAOrder:
        """将内部订单格式转换为VDA5050 Order格式"""
        if not VDA5050_AVAILABLE:
            raise ImportError("VDA5050模块未安装")
        
        # 创建Header
        header = Header.create(self.manufacturer, self.serial_number)
        
        # 转换节点
        nodes = []
        for n in order_data.get('nodes', []):
            node_position = None
            if 'nodePosition' in n:
                np = n['nodePosition']
                node_position = NodePosition(
                    x=float(np.get('x', 0.0)),
                    y=float(np.get('y', 0.0)),
                    theta=float(np.get('theta', 0.0)),
                    mapId=str(np.get('mapId', 'default_map')),
                    allowedDeviationXY=np.get('allowedDeviationXY'),
                    allowedDeviationTheta=np.get('allowedDeviationTheta')
                )
            
            actions = []
            for a in n.get('actions', []):
                actions.append(VDAAction(
                    actionId=a.get('actionId', ''),
                    actionType=a.get('actionType', ''),
                    blockingType=a.get('blockingType', 'NONE'),
                    actionDescription=a.get('actionDescription'),
                    actionParameters=None  # 简化处理，需要时可以添加
                ))
            
            nodes.append(VDANode(
                nodeId=n.get('nodeId', ''),
                sequenceId=int(n.get('sequenceId', 0)),
                released=bool(n.get('released', False)),
                nodePosition=node_position,
                description=n.get('description'),
                actions=actions
            ))
        
        # 转换边
        edges = []
        for e in order_data.get('edges', []):
            actions = []
            for a in e.get('actions', []):
                actions.append(VDAAction(
                    actionId=a.get('actionId', ''),
                    actionType=a.get('actionType', ''),
                    blockingType=a.get('blockingType', 'NONE'),
                    actionDescription=a.get('actionDescription'),
                    actionParameters=None
                ))
            
            edges.append(VDAEdge(
                edgeId=e.get('edgeId', ''),
                sequenceId=int(e.get('sequenceId', 0)),
                startNodeId=e.get('startNodeId', ''),
                endNodeId=e.get('endNodeId', ''),
                released=bool(e.get('released', False)),
                maxSpeed=e.get('maxSpeed'),
                description=e.get('description'),
                actions=actions
            ))
        
        return VDAOrder(
            header=header,
            orderId=order_data.get('orderId', ''),
            orderUpdateId=int(order_data.get('orderUpdateId', 0)),
            nodes=nodes,
            edges=edges,
            zoneSetId=order_data.get('zoneSetId')
        )
    
    def accept_order(self, order_data: Dict[str, Any]) -> bool:
        """
        真实AGV通过MQTT接收订单
        重写父类方法，通过MQTT发送订单而不是直接接受
        """
        if not self.mqtt_client:
            print(f"警告: 真实AGV {self.id} 没有MQTT客户端，无法发送订单")
            return False
        
        if not self.mqtt_client.is_connected:
            print(f"警告: MQTT客户端未连接，无法发送订单到AGV {self.id}")
            return False
        
        try:
            # 转换为VDA5050 Order格式
            vda_order = self._convert_to_vda5050_order(order_data)
            
            # 通过MQTT发送订单
            if self.mqtt_client.send_order(self.serial_number, vda_order):
                # 更新本地状态用于追踪（但不更新路径，因为路径由MQTT state消息更新）
                self.orderId = order_data.get('orderId')
                self.orderUpdateId = int(order_data.get('orderUpdateId', 0))
                self.updated_at = datetime.now().isoformat()
                print(f"已通过MQTT发送订单到真实AGV {self.id} (序列号: {self.serial_number})")
                return True
            else:
                print(f"警告: 发送订单到真实AGV {self.id} 失败")
                return False
        except Exception as e:
            print(f"错误: 发送订单到真实AGV {self.id} 时出错: {e}")
            import traceback
            traceback.print_exc()
            return False
    
    def update_physics(self, dt: float, graph: Any, action_configs: Dict, 
                      current_time: float, battery_config: Dict = None) -> bool:
        """
        真实AGV不需要物理更新，状态由MQTT state消息更新
        重写父类方法，返回False表示不需要物理更新
        """
        return False
    
    def update_from_state(self, state: 'VDAState'):
        """从VDA5050 State消息更新AGV状态（直接使用State实例）"""
        try:
            # 1. 更新位置信息
            if state.agvPosition:
                pos = state.agvPosition
                self.position = {
                    'x': float(pos.x),
                    'y': float(pos.y),
                    'z': 5.0  # 默认z为0
                }
                self.orientation = float(pos.theta)
            
            # 2. 更新电池状态
            if state.batteryState:
                battery = state.batteryState
                self.battery = float(battery.batteryCharge)
                # 如果正在充电，更新状态
                if battery.charging:
                    if self.status != 'working':
                        self.status = 'charging'
            
            # 3. 更新订单信息
            self.orderId = state.orderId
            self.orderUpdateId = int(state.orderUpdateId)
            
            # 4. 更新最后到达的节点信息
            if state.lastNodeId:
                self.last_node_id = state.lastNodeId
                self.last_node_sequence_id = int(state.lastNodeSequenceId)
            
            # 5. 更新节点和边状态
            self.nodeStates = []
            for ns in state.nodeStates:
                self.nodeStates.append({
                    'nodeId': ns.nodeId,
                    'sequenceId': int(ns.sequenceId),
                    'released': bool(ns.released),
                    'nodeDescription': ns.nodeDescription,
                    'nodePosition': ns.nodePosition
                })
            
            self.edgeStates = []
            for es in state.edgeStates:
                edge_dict = {
                    'edgeId': es.edgeId,
                    'sequenceId': int(es.sequenceId),
                    'released': bool(es.released),
                    'edgeDescription': es.edgeDescription,
                    # 兼容内部逻辑需要的字段
                    'id': es.edgeId,
                    'source': None,  # 需要从nodeStates推断
                    'target': None,
                    'trajectory': es.trajectory
                }
                # 尝试从nodeStates推断边的起点和终点
                if self.nodeStates:
                    # 简单假设：edge的sequenceId对应node的sequenceId+1
                    seq_id = edge_dict['sequenceId']
                    for i, node in enumerate(self.nodeStates):
                        if node.get('sequenceId') == seq_id - 1:
                            edge_dict['source'] = node.get('nodeId')
                        if node.get('sequenceId') == seq_id + 1:
                            edge_dict['target'] = node.get('nodeId')
                
                self.edgeStates.append(edge_dict)
            
            # 6. 更新newBaseRequest
            if state.newBaseRequest is not None:
                self.newBaseRequest = bool(state.newBaseRequest)
            
            # 7. 更新距离信息
            if state.distanceSinceLastNode is not None:
                # 直接更新 distanceSinceLastNode 成员变量（VDA5050标准字段）
                self.distanceSinceLastNode = float(state.distanceSinceLastNode)
                # 同时更新 sim_state['dist'] 用于内部逻辑兼容
                if not hasattr(self, 'sim_state'):
                    self.sim_state = {}
                self.sim_state['dist'] = float(state.distanceSinceLastNode)
            
            # 8. 更新运行状态
            if state.driving:
                # 只有在非充电状态下才设置为working
                if self.status != 'charging':
                    self.status = 'working'
            else:
                # 如果不在运行且不在充电，设置为idle
                if self.status != 'charging':
                    self.status = 'idle'
            
            # 9. 更新暂停状态
            if state.paused is not None:
                paused = state.paused
                if paused and self.status == 'working':
                    self.status = 'idle'  # 暂停时设置为idle
            
            # 10. 更新操作模式
            operating_mode = state.operatingMode
            if operating_mode == 'SERVICE' or operating_mode == 'MANUAL':
                self.status = 'error'
            elif operating_mode == 'TEACHIN':
                # 示教模式，保持当前状态或设置为idle
                if self.status == 'working':
                    self.status = 'idle'
            
            # 11. 更新安全状态
            if state.safetyState:
                safety = state.safetyState
                e_stop = safety.eStop
                field_violation = safety.fieldViolation
                
                # 如果有紧急停止或安全区域违规，设置为error状态
                if e_stop != 'NONE' or field_violation:
                    self.status = 'error'
            
            # 12. 检查错误
            errors = state.errors
            if errors:
                fatal_errors = [e for e in errors if e.errorLevel == 'FATAL']
                if fatal_errors:
                    self.status = 'error'
                    # 可以记录错误信息
                    for error in fatal_errors:
                        print(f"AGV {self.id} FATAL错误: {error.errorType} - {error.errorDescription}")
            
            # 13. 更新zoneSetId（如果存在）
            if state.zoneSetId:
                # zoneSetId主要用于区域管理，可以存储但不影响基本运行
                pass
            
            # 14. 更新时间戳
            self.updated_at = datetime.now().isoformat()
            self.last_update_time = datetime.now()
            
        except Exception as e:
            print(f"Error updating RealAGV {self.id} from state: {e}")
            import traceback
            traceback.print_exc()
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典，添加真实AGV特有的字段"""
        result = super().to_dict()
        result['mode'] = self.mode
        result['serial_number'] = self.serial_number
        result['manufacturer'] = self.manufacturer
        return result


def create_agv(agv_id: str, agv_data: Dict[str, Any], mqtt_client=None, state_callback=None) -> AGV:
    """
    工厂函数：根据mqtt_client是否为None创建对应的AGV对象
    
    Args:
        agv_id: AGV ID
        agv_data: AGV数据字典
        mqtt_client: MQTT客户端（不为None则为真实AGV模式）
        state_callback: 状态更新回调函数，接收(agv_id, state_dict)参数
    
    Returns:
        AGV对象（仿真AGV返回AGV实例，真实AGV返回RealAGV实例）
    """
    # 根据mqtt_client是否为None判断模式
    if mqtt_client is not None:
        # 真实AGV模式
        agv = RealAGV(agv_data, mqtt_client)
        
        # 如果MQTT客户端已连接且有回调函数，自动订阅状态更新
        if mqtt_client.is_connected and state_callback is not None:
            def make_callback(aid):
                def callback(state):
                    # 直接传递State实例，不再转换为字典
                    try:
                        state_callback(aid, state)
                    except Exception as e:
                        print(f"Error in state callback for AGV {aid}: {e}")
                        import traceback
                        traceback.print_exc()
                return callback
            
            if hasattr(agv, 'serial_number'):
                mqtt_client.subscribe_to_agv_state(agv.serial_number, make_callback(agv_id))
                print(f"已订阅真实AGV {agv_id} (序列号: {agv.serial_number}) 的状态更新")
        
        return agv
    else:
        # 仿真AGV模式，直接使用原来的AGV类
        return AGV(agv_data)

