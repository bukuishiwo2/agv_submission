import math
import random
from datetime import datetime
from typing import Dict, List, Any, Optional

class AGV:
    def __init__(self, data: Dict[str, Any]):
        """
        初始化 AGV 实体
        :param data: 包含 AGV 属性的字典
        """
        self.id = data.get('id')
        self.name = data.get('name', f'AGV_{self.id}')
        
        # 物理状态
        self.position = data.get('position', {'x': 0.0, 'y': 0.0, 'z': 0.0})
        self.orientation = float(data.get('orientation', 0.0))
        self.velocity = {'x': 0.0, 'y': 0.0} # 当前速度向量
        self.current_speed = 0.0  # 当前线速度 (m/s)
        
        # 运行状态
        self.status = data.get('status', 'idle') # idle, working, error, charging
        self.battery = float(data.get('battery', 100.0))
        self.last_update_time = datetime.now()
        
        # 车辆属性
        self.length = float(data.get('length', 0.7))
        self.width = float(data.get('width', 0.5))
        self.dimensions = data.get('dimensions', {'length': self.length, 'width': self.width})
        self.max_speed = float(data.get('max_speed', 1.0))
        self.max_acceleration = float(data.get('max_acceleration', 0.5))  # 最大加速度 (m/s²)
        self.angular_velocity = float(data.get('angular_velocity', 1.0))  # 转身角速度 (rad/s)
        
        # AGV电耗配置 (可选,如果未配置则使用全局配置)
        self.battery_config = data.get('battery_config', None)
        
        # 碰撞检测配置
        self.collision_detection_enabled = data.get('collision_detection_enabled', True)
        self.collision_detection_distance = float(data.get('collision_detection_distance', 0.5))  # 前方检测距离(米)
        self.collision_safety_margin = float(data.get('collision_safety_margin', 0.3))  # 安全距离阈值(米)
        self.collision_detected = False  # 当前是否检测到碰撞风险
        
        # 导航状态 (VDA5050 模型)
        self.orderId: Optional[str] = data.get('orderId')
        self.orderUpdateId: int = int(data.get('orderUpdateId', 0))
        
        # VDA5050 路径结构
        # nodeStates 和 edgeStates 按照 sequenceId 排序
        # base (released) 和 horizon (unreleased) 都在这里，通过 released 字段区分
        self.nodeStates: List[Dict] = data.get('nodeStates', data.get('nodes', [])) 
        self.edgeStates: List[Dict] = data.get('edgeStates', data.get('edges', []))
        
        # 任务关联 (仅用于信息展示和逻辑追踪，非VDA核心)
        self.current_task: Optional[Dict] = data.get('current_task')
        
        # 仿真内部状态
        # last_node_id, last_node_sequence_id 用于跟踪最近到达的节点
        sim_state_data = data.get('sim_state', {})
        self.sim_state = {
            'dist': sim_state_data.get('dist', 0.0), 
            'last_waited_node': sim_state_data.get('last_waited_node', None)
        }
        # 支持从新格式（直接字段）或旧格式（sim_state字典）读取
        self.last_node_id = data.get('last_node_id', sim_state_data.get('last_node_id', None))
        self.last_node_sequence_id = data.get('last_node_sequence_id', sim_state_data.get('last_node_sequence_id', 0))
        # VDA5050: 自上次到达节点以来行驶的距离（米）
        self.distanceSinceLastNode: float = data.get('distanceSinceLastNode', sim_state_data.get('distanceSinceLastNode', 0.0))
        self.wait_until: Optional[float] = data.get('wait_until') # Timestamp for waiting
        self.newBaseRequest = data.get('newBaseRequest', False)
        if not self.nodeStates:
            self.newBaseRequest = True

        # 元数据
        self.updated_at = data.get('updated_at', datetime.now().isoformat())

    def to_dict(self) -> Dict[str, Any]:
        """序列化为字典，用于 API 响应和持久化"""
        result = {
            'id': self.id,
            'name': self.name,
            'position': self.position,
            'orientation': self.orientation,
            'current_speed': self.current_speed,
            'status': self.status,
            'battery': self.battery,
            'length': self.length,
            'width': self.width,
            'dimensions': self.dimensions,
            'max_speed': self.max_speed,
            'max_acceleration': self.max_acceleration,
            'angular_velocity': self.angular_velocity,
            'nodeStates': self.nodeStates,
            'edgeStates': self.edgeStates,
            'current_task': self.current_task,
            'wait_until': self.wait_until,
            'orderId': self.orderId,
            'orderUpdateId': self.orderUpdateId,
            'sim_state': self.sim_state,
            'last_node_id': self.last_node_id,
            'last_node_sequence_id': self.last_node_sequence_id,
            'distanceSinceLastNode': self.distanceSinceLastNode,
            'newBaseRequest': self.newBaseRequest,
            'updated_at': self.updated_at,
            'collision_detection_enabled': self.collision_detection_enabled,
            'collision_detection_distance': self.collision_detection_distance,
            'collision_safety_margin': self.collision_safety_margin,
            'collision_detected': self.collision_detected
        }
        # 如果AGV有自己的电耗配置,则包含在序列化结果中
        if self.battery_config is not None:
            result['battery_config'] = self.battery_config
        return result

    def update_physics(self, dt: float, graph: Any, action_configs: Dict, current_time: float, battery_config: Dict = None, agv_states: Dict = None) -> bool:
        """
        更新 AGV 物理状态 (位置、朝向、电池等)
        :param dt: 时间步长
        :param graph: 地图图结构
        :param action_configs: 动作配置
        :param current_time: 当前仿真时间
        :param battery_config: 电池配置
        :param agv_states: 所有AGV的状态字典，用于碰撞检测
        """
        # 0. 更新电池状态
        if battery_config is None:
            battery_config = {
                'chargeRate': 1.0,
                'idleConsumption': 0.1,
                'workingConsumption': 0.5
            }
        
        self._update_battery(dt, graph, battery_config)

        if self.status == 'error':
            return False
        
        # 如果电量小于1，不响应后续工作
        if self.battery < 1.0:
            if self.status == 'working':
                self.status = 'error'
            return False
        
        # 1. 检查等待状态
        if self.wait_until is not None:
            # print(f"agv {self.id} wait_until {self.wait_until} current_time {current_time}")  # 性能优化：注释掉频繁的打印
            if current_time < self.wait_until:
                if self.status != 'working' and self.status != 'error':
                    self.status = 'working'
                return False
            else:
                self.wait_until = None
        
        if self.status != 'working':
            return False
        
        # 2. 检查路径状态
        # 检查是否还有可执行的 released edges
        has_released_edge = False
        if self.edgeStates:
            has_released_edge = self.edgeStates[0].get('released', False)

        # print(f"agv:{self.id} edges:{len(self.edgeStates)} nodes:{len(self.nodeStates)} has_released_edge:{has_released_edge}")  # 性能优化：注释掉频繁的打印
        
        if not has_released_edge:
             return self._handle_zero_length_path(graph, action_configs, current_time)

        self.newBaseRequest = False

        # 3. 移动逻辑
        return self._move_along_path(dt, graph, action_configs, current_time, agv_states)

    def _check_collision_ahead(self, agv_states: Dict, graph: Any) -> bool:
        """
        检测前方路径上是否有其他AGV，避免碰撞
        :param agv_states: 所有AGV的状态字典
        :param graph: 地图图结构
        :return: True表示检测到碰撞风险，需要停车
        """
        if not self.collision_detection_enabled or not agv_states:
            return False
        
        # 如果没有路径，不需要检测（移除速度判断，因为静止时也需要检测以防止"往前蹭"）
        if not self.edgeStates:
            return False
        
        # 获取当前位置
        my_x = self.position.get('x', 0.0)
        my_y = self.position.get('y', 0.0)
        
        # 前方方向：使用当前正在走的 edge 的方向（source -> target），而非机器人朝向
        current_edge = self.edgeStates[0]
        edge_angle = self._calculate_edge_angle(graph, current_edge['source'], current_edge['target'])
        if edge_angle is None:
            edge_angle = self.orientation  # 无法取到边时回退到朝向
        cos_orientation = math.cos(edge_angle)
        sin_orientation = math.sin(edge_angle)
        
        # 计算前方检测区域的终点（沿 edge 方向）
        detection_distance = self.collision_detection_distance
        forward_x = my_x + detection_distance * cos_orientation
        forward_y = my_y + detection_distance * sin_orientation
        
        # 遍历所有其他AGV（性能优化：只遍历一次）
        for other_id, other_agv in agv_states.items():
            # 跳过自己
            if other_id == self.id:
                continue
            
            # 获取其他AGV的位置
            other_x = other_agv.position.get('x', 0.0)
            other_y = other_agv.position.get('y', 0.0)
            
            # 优化1: 快速距离过滤 - 使用平方距离避免sqrt
            dx = other_x - my_x
            dy = other_y - my_y
            distance_sq = dx * dx + dy * dy
            
            # 扩大检测范围以确保安全
            max_check_distance = detection_distance + self.collision_safety_margin + max(other_agv.length, other_agv.width) * 1.5
            if distance_sq > max_check_distance * max_check_distance:
                continue
            
            # 优化2: 快速方向过滤 - 检查是否在前方扇形区域内
            # 计算向量点积来判断是否在前方
            dot_product = dx * cos_orientation + dy * sin_orientation
            if dot_product < -0.1:  # 如果在后方，跳过（留一点余量）
                continue
            
            # 优化3: 使用更快的碰撞检测 - 先检查是否在前方路径内
            if self._is_agv_in_forward_path_fast(other_x, other_y, my_x, my_y, 
                                                  forward_x, forward_y, 
                                                  self.width, other_agv.width):
                # 计算到其他AGV的实际距离
                actual_distance = math.sqrt(distance_sq)
                # 考虑两个AGV的尺寸
                min_safe_distance = self.collision_safety_margin + (self.length + other_agv.length) / 2
                
                if actual_distance < min_safe_distance:
                    return True
        
        return False
    
    def _is_agv_in_forward_path_fast(self, other_x: float, other_y: float,
                                      start_x: float, start_y: float, 
                                      end_x: float, end_y: float,
                                      my_width: float, other_width: float) -> bool:
        """
        优化版本：判断点是否在前方路径区域内（避免重复计算）
        使用点到线段的距离判断，但减少函数调用和对象访问
        :param other_x, other_y: 其他AGV的位置
        :param start_x, start_y: 路径起点（当前位置）
        :param end_x, end_y: 路径终点（前方检测距离处）
        :param my_width: 当前AGV宽度
        :param other_width: 其他AGV宽度
        :return: True表示在路径区域内
        """
        # 线段向量
        dx = end_x - start_x
        dy = end_y - start_y
        
        # 如果线段长度为0，直接计算点到点的距离
        length_sq = dx * dx + dy * dy
        if length_sq < 0.0001:
            dist_sq = (other_x - start_x) * (other_x - start_x) + (other_y - start_y) * (other_y - start_y)
            threshold_sq = (my_width / 2 + other_width / 2) * (my_width / 2 + other_width / 2)
            return dist_sq < threshold_sq
        
        # 计算投影参数 t（点到线段的最近点参数）
        t = ((other_x - start_x) * dx + (other_y - start_y) * dy) / length_sq
        
        # 限制t在[0, 1]范围内
        if t < 0:
            t = 0
        elif t > 1:
            t = 1
        
        # 计算线段上最近点
        closest_x = start_x + t * dx
        closest_y = start_y + t * dy
        
        # 计算距离的平方（避免sqrt）
        dist_x = other_x - closest_x
        dist_y = other_y - closest_y
        distance_sq = dist_x * dist_x + dist_y * dist_y
        
        # 判断是否在路径宽度范围内（考虑两个AGV的宽度）
        path_width = (my_width + other_width) / 2
        
        return distance_sq < path_width * path_width

    def _move_along_path(self, dt: float, graph: Any, action_configs: Dict, current_time: float, agv_states: Dict = None) -> bool:
        """沿路径移动的核心逻辑，支持加减速和转弯
        :param dt: 时间步长
        :param graph: 地图图结构
        :param action_configs: 动作配置
        :param current_time: 当前仿真时间
        :param agv_states: 所有AGV的状态字典，用于碰撞检测
        """
        # 总是取第一条边
        if not self.edgeStates:
            self.newBaseRequest = True
            return True

        current_edge = self.edgeStates[0]
        
        # 检查是否 released
        if not current_edge.get('released', False):
            self.newBaseRequest = True
            return False # 等待释放

        # 移除所有 sequenceId 小于当前边的 sequenceId 的节点（性能优化：只在必要时执行）
        current_edge_seq_id = current_edge.get('sequenceId', 0)
        if self.nodeStates and self.nodeStates[0].get('sequenceId', -1) < current_edge_seq_id:
            self.nodeStates = [n for n in self.nodeStates if n.get('sequenceId', -1) >= current_edge_seq_id]

        edge_id = current_edge['id']
        
        # 获取边的属性 (速度限制等)
        edge_info = self._get_edge_info(graph, current_edge['source'], edge_id)
        if not edge_info:
            edge_info = current_edge
        
        edge_speed_limit = float(edge_info.get('max_speed', 1.0))
        target_speed = max(0.0, min(self.max_speed, edge_speed_limit))
        edge_len = float(edge_info.get('length', edge_info.get('cost', 1.0)))
        if edge_len <= 0.001:
            edge_len = 0.001
        
        # 常量定义
        SPEED_THRESHOLD = 0.05  # 速度阈值，小于此值认为基本静止
        DIST_THRESHOLD = 0.1  # 距离阈值，小于此值认为在端点上

        # 0. 碰撞检测 - 在速度计算之前执行
        collision_detected = self._check_collision_ahead(agv_states, graph)
        self.collision_detected = collision_detected
        
        if collision_detected:
            # 检测到碰撞风险，执行紧急减速并完全停止
            if self.current_speed > SPEED_THRESHOLD:
                # 使用最大加速度进行减速
                new_speed = self.current_speed - self.max_acceleration * dt
                self.current_speed = max(0.0, new_speed)
                # 如果速度已经很小，直接停止
                if self.current_speed < SPEED_THRESHOLD:
                    self.current_speed = 0.0
            else:
                # 已经停止，保持停止状态（完全不移动）
                self.current_speed = 0.0
            
            # 关键修复：碰撞时不更新位置，直接返回
            return True

        # 1. 如果速度小于停止阈值，检查是否需要旋转到下一条边的方向
        if self.current_speed < SPEED_THRESHOLD:
            current_node_id = current_edge['source']
            next_edge = current_edge

            if next_edge and next_edge.get('released', False):
                # 计算下一个edge的方向
                next_edge_angle = self._calculate_edge_angle(graph, next_edge['source'], next_edge['target'])
                if next_edge_angle is not None:
                    # 计算当前朝向和下一个edge方向的差值
                    angle_diff = next_edge_angle - self.orientation
                    # 规范化到 [-π, π] 范围
                    while angle_diff > math.pi:
                        angle_diff -= 2 * math.pi
                    while angle_diff < -math.pi:
                        angle_diff += 2 * math.pi
                    
                    # 如果角度差大于5度，需要旋转
                    if abs(angle_diff) > math.radians(5):
                        # 根据角速度旋转
                        max_rotation = self.angular_velocity * dt
                        if abs(angle_diff) <= max_rotation:
                            self.orientation = next_edge_angle
                        else:
                            if angle_diff > 0:
                                self.orientation += max_rotation
                            else:
                                self.orientation -= max_rotation
                        # 规范化角度
                        while self.orientation >= 2 * math.pi:
                            self.orientation -= 2 * math.pi
                        while self.orientation < 0:
                            self.orientation += 2 * math.pi

                        # 旋转时速度保持为0
                        self.current_speed = 0.0
                        return True
        
        # 2. 如果不在静止状态，根据到下一个需要停止的端点的距离决定加减速
        # 遍历往后的edge，找到第一个角度差>30度的released节点，如果没找到就是最后一个released节点
        distance_to_stop = None
        target_edge_index = -1
        
        # 找到最后一个released的edge索引
        last_released_index = -1
        for i in range(len(self.edgeStates)):
            if self.edgeStates[i].get('released', False):
                last_released_index = i
        
        if last_released_index >= 0:
            # 遍历找到第一个角度差>30度的节点
            for i in range(len(self.edgeStates) - 1):
                edge1 = self.edgeStates[i]
                edge2 = self.edgeStates[i + 1]
                
                # 只检查released的edge
                if not edge1.get('released', False) or not edge2.get('released', False):
                    break
                
                # 计算两条边的角度差
                angle_diff = self._calculate_angle_between_edges(
                    graph,
                    edge1['source'], edge1['target'],
                    edge2['source'], edge2['target']
                )
                
                if angle_diff is not None and math.degrees(angle_diff) > 30:
                    # 找到需要转弯的目标点（edge1的终点，即edge1的target节点）
                    target_edge_index = i
                    break
            
            # 如果没找到角度差>30度的节点，使用最后一个released节点
            if target_edge_index == -1:
                target_edge_index = last_released_index
            
            # 计算从当前位置到目标节点的累计距离
            accumulated_dist = edge_len - self.sim_state['dist']  # 当前边剩余距离
            if target_edge_index == 0:
                # 目标节点是当前edge的终点，距离就是剩余距离
                distance_to_stop = accumulated_dist
            else:
                # 需要累加从edgeStates[1]到edgeStates[target_edge_index]的完整长度
                for i in range(1, target_edge_index + 1):
                    if i < len(self.edgeStates):
                        edge = self.edgeStates[i]
                        if edge.get('released', False):
                            edge_info = self._get_edge_info(graph, edge['source'], edge['id'])
                            if not edge_info:
                                edge_info = edge
                            edge_full_len = float(edge_info.get('length', edge_info.get('cost', 1.0)))
                            accumulated_dist += edge_full_len
                distance_to_stop = accumulated_dist
        
        # 根据到停止点的距离决定加减速
        if distance_to_stop is not None:
            # 计算理论减速停止距离
            decel_dist = (self.current_speed ** 2) / (2 * self.max_acceleration) if self.max_acceleration > 0 else 0
            
            # 如果距离目标接近理论减速停止距离，开始减速
            if distance_to_stop <= decel_dist + 0.1:
                # 减速
                self.current_speed = max(0.06, min(distance_to_stop, self.current_speed - self.max_acceleration * dt))
            else:
                # 加速到最大速度
                if self.current_speed < target_speed:
                    self.current_speed = min(target_speed, self.current_speed + self.max_acceleration * dt)
                elif self.current_speed > target_speed:
                    self.current_speed = max(target_speed, self.current_speed - self.max_acceleration * dt)
        else:
            # 没有转弯目标，正常加减速
            if self.current_speed < target_speed:
                self.current_speed = min(target_speed, self.current_speed + self.max_acceleration * dt)
            elif self.current_speed > target_speed:
                self.current_speed = max(target_speed, self.current_speed - self.max_acceleration * dt)
        
        # 只有当速度大于阈值时才添加噪声，避免静止时"往前蹭"
        if self.current_speed > SPEED_THRESHOLD:
            speed_with_noise = self.current_speed + random.gauss(0, 0.05)
            # 确保噪声后的速度不为负
            speed_with_noise = max(0.0, speed_with_noise)
        else:
            # 静止时不添加噪声
            speed_with_noise = 0.0
        
        dist_to_move = speed_with_noise * dt
        self.sim_state['dist'] += dist_to_move
        # 累积自上次节点以来的距离
        self.distanceSinceLastNode += dist_to_move

        last_node = self.nodeStates[-1] if len(self.nodeStates) > 0 else None
        
        # 处理跨越节点
        distance_to_stop -= dist_to_move
        while self.sim_state['dist'] >= edge_len or (distance_to_stop < DIST_THRESHOLD and abs(self.sim_state['dist'] - edge_len) < DIST_THRESHOLD/2):
            # 到达当前边的终点节点
            target_node_id = current_edge['target']
            if distance_to_stop < DIST_THRESHOLD:
                self.current_speed = 0.0
            
            # 查找目标节点信息
            target_node_order_data = None
            if len(self.nodeStates) > 0 and self.nodeStates[0]['nodeId'] == target_node_id:
                target_node_order_data = self.nodeStates[0]
            else:
                 target_node_order_data = self._find_node_in_order(target_node_id)

            target_node_graph_data = graph.get_node(target_node_id)
            
            # 检查节点动作 (Block/Wait)
            if self._check_node_action(target_node_order_data, target_node_graph_data, action_configs, current_time):
                # 触发了等待，强制停在边末端
                self.sim_state['dist'] = edge_len
                self.current_speed = 0.0
                return True

            # 动作完成后，或无动作，视为通过该边到达节点
            self.sim_state['dist'] -= edge_len
            if self.sim_state['dist'] < 0:
                self.sim_state['dist'] = 0
            
            # 更新 last node 状态
            if target_node_order_data:
                self.last_node_id = target_node_order_data['nodeId']
                self.last_node_sequence_id = target_node_order_data['sequenceId']
                # 到达新节点，重置距离
                self.distanceSinceLastNode = 0.0
            
            # 移除已完成部分
            if self.nodeStates:
                self.nodeStates.pop(0) # 移除旧的起点
            if self.edgeStates:
                self.edgeStates.pop(0) # 移除已走完的边
            
            # 检查是否还有下一条边
            if not self.edgeStates:
                self.sim_state['dist'] = 0 # 重置距离
                self.current_speed = 0.0
                self.newBaseRequest = True
                # 确保在最后一个节点位置
                if target_node_graph_data:
                    self.position = {'x': target_node_graph_data['x'], 'y': target_node_graph_data['y'], 'z': target_node_graph_data.get('z', 0)}
                break
            
            current_edge = self.edgeStates[0]
            if not current_edge.get('released', False):
                self.sim_state['dist'] = 0
                self.current_speed = 0.0
                self.newBaseRequest = True
                break
            
            # 更新下一条边信息用于循环
            edge_info = self._get_edge_info(graph, current_edge['source'], current_edge['id'])
            if not edge_info: edge_info = current_edge
            edge_len = float(edge_info.get('length', edge_info.get('cost', 1.0)))

        # 更新坐标 (基于当前头部边)
        if self.edgeStates:
            if self.edgeStates[0].get('released', False):
                self._update_position(graph, self.edgeStates[0], update_orientation=distance_to_stop>0.15)
            else:
                node = graph.get_node(self.edgeStates[0]['source'])
                if node:
                    self.position = {'x': node['x'], 'y': node['y'], 'z': node.get('z', 0)}
        elif last_node:
             node = graph.get_node(last_node['nodeId'])
             if node:
                 self.position = {'x': node['x'], 'y': node['y'], 'z': node.get('z', 0)}

        return True

    def _get_edge_info(self, graph, source_id, edge_id):
        neighbors = graph.get_neighbors(source_id)
        for n in neighbors:
            if n['id'] == edge_id:
                return n
        return None
    
    def _calculate_edge_angle(self, graph, source_id, target_id):
        """计算边的方向角度（弧度）"""
        source_node = graph.get_node(source_id)
        target_node = graph.get_node(target_id)
        if not source_node or not target_node:
            return None
        dx = target_node['x'] - source_node['x']
        dy = target_node['y'] - source_node['y']
        if dx == 0 and dy == 0:
            return None
        return math.atan2(dy, dx)
    
    def _calculate_angle_between_edges(self, graph, edge1_source, edge1_target, edge2_source, edge2_target):
        """计算两条边之间的夹角（弧度）"""
        angle1 = self._calculate_edge_angle(graph, edge1_source, edge1_target)
        angle2 = self._calculate_edge_angle(graph, edge2_source, edge2_target)
        if angle1 is None or angle2 is None:
            return None
        
        # 计算角度差，取绝对值
        angle_diff = abs(angle2 - angle1)
        # 规范化到 [0, π] 范围
        if angle_diff > math.pi:
            angle_diff = 2 * math.pi - angle_diff
        return angle_diff

    def _find_node_in_order(self, node_id, min_sequence_id=0):
        """在当前 Order 的 nodeStates 中查找节点（性能优化版本）"""
        # 性能优化：合并两次循环为一次
        fallback_node = None
        for node in self.nodeStates:
            if node['nodeId'] == node_id:
                if node.get('sequenceId', -1) >= min_sequence_id:
                    return node
                elif fallback_node is None:
                    fallback_node = node
        
        # if fallback_node:
        #     print(f"nodeid {node_id} not in order state")  # 性能优化：注释掉频繁的打印
        return fallback_node

    def _check_node_action(self, order_node, graph_node, action_configs, current_time) -> bool:
        """检查并触发节点动作，返回True表示需要等待"""
        # 1. 检查 Order 中的 Actions
        actions = []
        if order_node:
            actions.extend(order_node.get('actions', []))
        
        # 2. 检查 Graph 中的 Actions (Legacy support)
        if graph_node and graph_node.get('action'):
             # 将 graph node action 转换为统一格式
             actions.append({'actionType': graph_node.get('action'), 'blocking': True})

        node_id = order_node['nodeId'] if order_node else (graph_node['id'] if graph_node else None)
        if not node_id: return False
        
        current_seq_id = order_node.get('sequenceId') if order_node else None
        
        if self.sim_state.get('last_waited_node') == node_id:
            if current_seq_id is None or self.sim_state.get('last_waited_seq_id') == current_seq_id:
                return False 
            
        for action in actions:
            action_type = action.get('actionType')
            if action_type and action_configs and action_type in action_configs:
                config = action_configs[action_type]
                wait_duration = self._calculate_wait_duration(config)
                
                if wait_duration > 0:
                    self.wait_until = current_time + wait_duration
                    self.sim_state['last_waited_node'] = node_id
                    if current_seq_id is not None:
                        self.sim_state['last_waited_seq_id'] = current_seq_id
                    return True
        
        return False

    def _calculate_wait_duration(self, config):
        if config['type'] == 'fixed':
            return float(config.get('value', 0))
        elif config['type'] == 'random':
            import random
            return random.uniform(float(config.get('min', 0)), float(config.get('max', 0)))
        return 0.0

    def _is_at_charging_station(self, graph: Any) -> bool:
        """检查AGV是否在充电站上 - 遍历所有充电站节点检查位置"""
        if not self.position:
            return False
        
        agv_x = self.position.get('x', 0)
        agv_y = self.position.get('y', 0)
        agv_z = self.position.get('z', 0)
        
        # 遍历所有节点，查找充电站
        for node_id, node in graph.nodes.items():
            if node.get('type') == 'charging_station':
                # 检查楼层是否匹配
                node_z = node.get('z', 0)
                if abs(node_z - agv_z) > 0.1:  # 不同楼层
                    continue
                
                # 计算距离
                node_x = node.get('x', 0)
                node_y = node.get('y', 0)
                dx = abs(agv_x - node_x)
                dy = abs(agv_y - node_y)
                
                # 如果距离小于阈值（允许10cm误差），认为在充电站上
                if dx < 0.2 and dy < 0.2:
                    return True
        
        return False

    def _update_battery(self, dt: float, graph: Any, battery_config: Dict):
        """更新电池电量
        优先使用AGV自己的battery_config,如果没有则使用全局battery_config
        """
        # 优先使用AGV自己的电耗配置
        effective_config = self.battery_config if self.battery_config is not None else battery_config
        
        charge_rate = float(effective_config.get('chargeRate', 1.0))
        idle_consumption = float(effective_config.get('idleConsumption', 0.1))
        working_consumption = float(effective_config.get('workingConsumption', 0.5))
        
        # 检查是否在充电站
        is_charging = self._is_at_charging_station(graph)
        if is_charging and self.status != 'working':
            # 在充电站时，按充电率增加电量
            self.battery = min(100.0, self.battery + charge_rate * dt)
            if self.status != 'charging':
                self.status = 'charging'
        else:
            # 不在充电站时，按耗电率减少电量
            if self.status == 'working':
                consumption = working_consumption
            else:
                consumption = idle_consumption
            
            # 当电量小于1时，不再减少
            if self.battery >= 1.0:
                self.battery = max(0.0, self.battery - consumption * dt)
            else:
                self.battery = max(0.0, min(1.0, self.battery))

    def _update_position(self, graph, current_edge, update_orientation=True):
        """根据当前边和 dist 更新 x,y,theta"""
        path_segment = current_edge
        source_node = graph.get_node(path_segment['source'])
        target_node = graph.get_node(path_segment['target'])
        
        if source_node and target_node:
            edge_info = self._get_edge_info(graph, path_segment['source'], path_segment['id'])
            if not edge_info: edge_info = path_segment
            
            logic_len = float(edge_info.get('length', 1.0))
            if logic_len <= 0.001: logic_len = 0.001
            
            t = min(1.0, max(0.0, self.sim_state['dist'] / logic_len))
            
            new_x = source_node['x'] + (target_node['x'] - source_node['x']) * t
            new_y = source_node['y'] + (target_node['y'] - source_node['y']) * t
            
            self.position = {
                'x': new_x,
                'y': new_y,
                'z': source_node.get('z', 0)
            }
            
            # 只有在非转弯状态下才更新朝向
            if update_orientation:
                dx = target_node['x'] - source_node['x']
                dy = target_node['y'] - source_node['y']
                if dx != 0 or dy != 0:
                    self.orientation = math.atan2(dy, dx)

    def _handle_zero_length_path(self, graph, action_configs, current_time):
        """处理原地动作"""
        # 如果 self.nodeStates 还有剩余（例如只剩终点），可以检查终点动作
        if self.nodeStates and self.nodeStates[0].get('released', False):
            target_node = self.nodeStates[0]
            graph_node = graph.get_node(target_node['nodeId'])
            
            # 对齐位置
            if graph_node:
                self.position = {'x': graph_node['x'], 'y': graph_node['y'], 'z': graph_node.get('z', 0)}

            # 检查节点动作
            if self._check_node_action(target_node, graph_node, action_configs, current_time):
                # 触发了等待，返回 True，等待完成后下次循环会再次进入这里
                return True
            
            # 动作执行完（没有触发等待，或等待已完成），删除节点
            # 按照 VDA5050，节点执行完成后应该被移除
            self.nodeStates.pop(0)
            
            # 更新 last node 状态
            if target_node:
                self.last_node_id = target_node['nodeId']
                self.last_node_sequence_id = target_node.get('sequenceId', 0)
                # 到达新节点，重置距离
                self.distanceSinceLastNode = 0.0

        if not self.newBaseRequest:
            self.newBaseRequest = True
            return True
        return False

    def accept_order(self, order_data: Dict[str, Any]) -> bool:
        """
        接收并验证 VDA5050 Order
        """
        try:
            orderId = order_data.get('orderId')
            orderUpdateId = int(order_data.get('orderUpdateId', 0))
            new_nodes = order_data.get('nodes', [])
            new_edges = order_data.get('edges', [])
            
            # 1. 验证 Order ID 和 Sequence
            if self.orderId == orderId:
                if orderUpdateId <= self.orderUpdateId:
                    print(f"AGV {self.id}: 忽略旧的或重复的 Update ID {orderUpdateId} (当前: {self.orderUpdateId})")
                    return False
            
            is_new_order = (self.orderId != orderId)
            
            # 2. 清理和验证数据格式
            cleaned_nodes = []
            for n in new_nodes:
                cleaned_nodes.append({
                    'nodeId': n.get('nodeId'),
                    'sequenceId': n.get('sequenceId'),
                    'released': n.get('released', False),
                    'actions': n.get('actions', []),
                    'nodePosition': n.get('nodePosition')
                })
            
            cleaned_edges = []
            for e in new_edges:
                cleaned_edges.append({
                    'edgeId': e.get('edgeId'),
                    'sequenceId': e.get('sequenceId'),
                    'released': e.get('released', False),
                    'startNodeId': e.get('startNodeId'),
                    'endNodeId': e.get('endNodeId'),
                    # 兼容内部逻辑需要的字段
                    'id': e.get('edgeId'),
                    'source': e.get('startNodeId'),
                    'target': e.get('endNodeId'),
                    'actions': e.get('actions', []),
                    'max_speed': e.get('maxSpeed', e.get('max_speed')),
                    'length': e.get('distance', e.get('length'))
                })

            # 3. 更新状态
            if is_new_order:
                self.nodeStates = cleaned_nodes
                self.edgeStates = cleaned_edges
                self.sim_state = {
                    'dist': 0.0, 
                    'last_waited_node': None
                }
                self.last_node_id = None
                self.last_node_sequence_id = 0
                self.distanceSinceLastNode = 0.0
                self.newBaseRequest = False
            else:
                # Update 逻辑：追加新路径，同时清除所有 unreleased (Horizon) 的部分，以避免旧 Horizon 和新 Order 冲突
                # 注意：VDA5050 Update Order 通常是替换 Horizon 并追加 Base
                
                # 1. 移除旧的 Horizon (unreleased)
                self.nodeStates = [n for n in self.nodeStates if n.get('released')]
                self.edgeStates = [e for e in self.edgeStates if e.get('released')]
                
                # 2. 追加新 Order 中的部分
                # 这里假设新 Order 中的 sequenceId 是递增且唯一的（相对于已执行部分）
                # 简单的合并逻辑：直接把新 Order 的内容追加到已释放路径后面（如果 sequenceId 更大）
                
                max_node_seq = max([n['sequenceId'] for n in self.nodeStates]) if self.nodeStates else -1
                max_edge_seq = max([e['sequenceId'] for e in self.edgeStates]) if self.edgeStates else -1
                
                for n in cleaned_nodes:
                    if n['sequenceId'] > max_node_seq:
                        self.nodeStates.append(n)
                
                for e in cleaned_edges:
                    if e['sequenceId'] > max_edge_seq:
                        self.edgeStates.append(e)

                
                print(f"AGV {self.name} 更新路径, last_node_sequence_id {self.last_node_sequence_id} new_node_sequence_id: {cleaned_nodes[0]['sequenceId']} new_edge_sequence_id: {cleaned_edges[0]['sequenceId']} dist:{self.sim_state.get('dist', 0)} newBaseRequest:{self.newBaseRequest}")
                
                self.newBaseRequest = False # 继续执行
            
            self.orderId = orderId
            self.orderUpdateId = orderUpdateId
            
            # 如果不是故障状态，则设置为 working
            if self.status != 'error':
                self.status = 'working'
                
            self.updated_at = datetime.now().isoformat()
            
            return True
        except Exception as e:
            print(f"Error accepting order for AGV {self.id}: {e}")
            import traceback
            traceback.print_exc()
            return False

    def cancel_order(self):
        """取消当前任务"""
        self.nodeStates = []
        self.edgeStates = []
        self.status = 'idle'
        self.current_task = None
        self.orderId = None
        self.orderUpdateId = 0

    def clear_paths_and_reset(self):
        """
        清理路径和重置导航状态
        """
        self.nodeStates = []
        self.edgeStates = []
        self.orderId = None
        self.orderUpdateId = 0
        self.newBaseRequest = False
        self.sim_state = {'dist': 0.0, 'last_waited_node': None}
        self.last_node_id = None
        self.last_node_sequence_id = 0
        self.distanceSinceLastNode = 0.0
        self.updated_at = datetime.now().isoformat()
