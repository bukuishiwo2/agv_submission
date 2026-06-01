import threading
import time
import queue
from common.graph import a_star_search

class PathPlanner(threading.Thread):
    def __init__(self, move_request_queue, agv_travel_status, log_cb=None, base_size=3, horizon_size=3):
        super().__init__(daemon=True)
        self.move_request_queue = move_request_queue
        self.agv_travel_status = agv_travel_status # Shared dict
        self.log_cb = log_cb
        
        # 路径下发参数
        self.base_size = base_size  # Base 路径段大小
        self.horizon_size = horizon_size  # Horizon 路径段大小
        
        self.running = True
        self.paused = False
        
        # agv_id -> {full_path: [], issued_count: int, target_node: str, last_base_sequence_id: int}
        self.active_paths = {} 
        
        self.generated_commands = []
        self.commands_lock = threading.Lock()
        
        self.data_lock = threading.Lock()
        self.latest_agvs = {}
        self.graph = None

    def update_data(self, agvs, graph):
        with self.data_lock:
            self.latest_agvs = agvs
            self.graph = graph

    def get_commands(self):
        with self.commands_lock:
            cmds = self.generated_commands[:]
            self.generated_commands.clear()
            return cmds

    def reset(self):
        """重置路径规划器状态"""
        self.active_paths.clear()
        with self.commands_lock:
            self.generated_commands.clear()

    def log(self, msg, level='INFO'):
        if self.log_cb:
            self.log_cb(f"[Planner] {msg}", level)

    def _agv_name(self, agv):
        return agv.name or agv.id

    def run(self):
        while self.running:
            if self.paused:
                time.sleep(0.5)
                continue
            
            try:
                self._process_requests()
                self._monitor_paths()
            except Exception as e:
                self.log(f"Error in planner cycle: {e}", 'ERROR')
                import traceback
                traceback.print_exc()
            
            time.sleep(0.05)

    def _process_requests(self):
        while not self.move_request_queue.empty():
            try:
                req = self.move_request_queue.get_nowait()
                self._handle_move_request(req)
            except queue.Empty:
                break

    def _handle_move_request(self, req):
        agv_id = req['agv_id']
        target_node = req['target_node']
        task_id = req.get('task_id', 'unknown')
        
        # Update status immediately to prevent allocator from thinking it's still 'reached'
        self.agv_travel_status[agv_id] = {'status': 'planning'}

        with self.data_lock:
            agv = self.latest_agvs.get(agv_id)
            graph = self.graph
            
        if not agv or not graph:
            self.log(f"AGV {agv_id} 或地图不可用", 'ERROR')
            self.agv_travel_status[agv_id] = {'status': 'failed', 'reason': 'No AGV/Graph'}
            return

        agv_name = self._agv_name(agv)
        self.log(f"为 AGV {agv_name} 规划路径到 {target_node}")

        # Find start node (nearest)
        start_node = self._find_nearest_node(agv.position)
        if not start_node:
            self.log(f"无法为 AGV {agv_name} 找到最近节点", 'WARN')
            self.agv_travel_status[agv_id] = {'status': 'failed', 'reason': 'No Start Node'}
            return

        # Plan path
        if start_node == target_node:
             # Already there? Check physics?
             # If strictly same node ID, generate a zero-length order to ensure AGV logic is consistent
             full_path_edges = []
        else:
            full_path_edges = a_star_search(graph, start_node, target_node)
            if full_path_edges is None:
                self.log(f"AGV {agv_name} 无法找到路径: {start_node} -> {target_node}", 'WARN')
                self.agv_travel_status[agv_id] = {'status': 'failed', 'reason': 'No Path Found'}
                return

        # Initialize path state
        self.active_paths[agv_id] = {
            'full_path': full_path_edges,
            'issued_count': 0,
            'target_node': target_node,
            'last_base_sequence_id': 0,
            'task_id': task_id,
            'req': req, # Store request for context
            'issued_time': time.time(), # 记录路径下发时间，用于防止立即误判到达
            'order_update_id': -1  # 初始化为 -1，第一次下发时会是 0，第二次是 1，以此类推
        }
        
        # Issue first segment
        success = self._issue_path_segment(agv, self.active_paths[agv_id], first_issue=True)
        if success:
            self.agv_travel_status[agv_id] = {'status': 'moving', 'target_node': target_node}
        else:
             self.agv_travel_status[agv_id] = {'status': 'failed', 'reason': 'Issue Failed'}

    def _monitor_paths(self):
        with self.data_lock:
            # Copy keys to avoid modification during iteration if we delete
            for agv_id in list(self.active_paths.keys()):
                agv = self.latest_agvs.get(agv_id)
                if not agv: continue
                
                path_info = self.active_paths[agv_id]
                
                # Check if we need to issue more path
                self._check_and_update_path(agv, path_info)
                
                # Check arrival
                if self._check_arrival(agv, path_info):
                    agv_name = self._agv_name(agv)
                    self.log(f"AGV {agv_name} 到达目标 {path_info['target_node']}")
                    self.agv_travel_status[agv_id] = {
                        'status': 'reached',
                        'target_node': path_info['target_node']
                    }
                    del self.active_paths[agv_id]

    def _issue_path_segment(self, agv, path_info, first_issue=False):
        full_path = path_info['full_path']
        issued_count = path_info['issued_count']
        
        # Determine segment size
        remaining = len(full_path) - issued_count
        if remaining <= 0 and not first_issue: return False
        
        # Strategy: Send base_size base + horizon_size horizon
        base_size = min(self.base_size, remaining)
        horizon_size = min(self.horizon_size, remaining - base_size)
        
        seq_id = path_info['last_base_sequence_id']
        
        nodes = []
        edges = []
        
        current_idx = issued_count
        start_node_id = full_path[current_idx]['source'] if full_path else path_info['target_node'] # If empty path, start=target
        start_node = self._node_to_vda5050(start_node_id, seq_id, True)
        if not start_node:
            self.log(f"Node {start_node_id} not found in graph", 'ERROR')
            return False
        nodes.append(start_node)
        seq_id += 1
        
        # Base
        for i in range(base_size):
            edge_info = full_path[current_idx + i]
            edges.append(self._path_edge_to_vda5050(edge_info, seq_id, True))
            seq_id += 1
            target_node = self._node_to_vda5050(edge_info['target'], seq_id, True)
            if not target_node:
                self.log(f"Target node {edge_info['target']} not found in graph", 'ERROR')
                return False
            nodes.append(target_node)
            seq_id += 1
            
        last_base_seq_id = seq_id - 1
        
        # Horizon
        for i in range(horizon_size):
            edge_info = full_path[current_idx + base_size + i]
            edges.append(self._path_edge_to_vda5050(edge_info, seq_id, False))
            seq_id += 1
            target_node = self._node_to_vda5050(edge_info['target'], seq_id, False)
            if not target_node:
                self.log(f"Target node {edge_info['target']} not found in graph", 'ERROR')
                return False
            nodes.append(target_node)
            seq_id += 1
            
        # Update state
        path_info['issued_count'] += base_size
        path_info['last_base_sequence_id'] = last_base_seq_id
        
        order_update_id = path_info.get('order_update_id', -1) + 1
        path_info['order_update_id'] = order_update_id
        
        if first_issue:
            order_id = f"order_{time.time()}_{agv.name}"
            path_info['order_id'] = order_id
        else:
            order_id = path_info.get('order_id')

        self.log(f"AGV {agv.name} 下发路径: {order_id} {order_update_id} issued: {path_info['issued_count']} len: {len(path_info['full_path'])}")
        order_data = {
            'orderId': order_id,
            'orderUpdateId': order_update_id,
            'nodes': nodes,
            'edges': edges
        }
        
        with self.commands_lock:
            self.generated_commands.append({
                'type': 'SEND_ORDER',
                'agv_id': agv.id,
                'order': order_data
            })
            
        return True

    def _check_and_update_path(self, agv, path_info):
        """
        检查并更新路径：在决定是否下发新路径段之前，先验证 AGV 正在执行当前路径
        """
        # 1. 验证 AGV 已经收到路径：AGV 的 orderId 与路径的 orderId 一致
        path_order_id = path_info.get('order_id')
        if not path_order_id:
            # 如果 path_info 中没有记录 order_id，说明路径还没有下发完成，不更新
            return
        
        if not agv.orderId or agv.orderId != path_order_id:
            return
        
        # 2. 验证 AGV 的 base 的最后 edge 的 sequenceId 与 last_base_sequence_id 一致
        # 这确保 AGV 确实在执行我们规划的路径，而不是旧的路径
        released_edges = [e for e in agv.edgeStates if e.get('released')]

        if not agv.newBaseRequest:
            # 如果没有 released edges，说明 AGV 可能还没有开始执行路径
            if not released_edges:
                return
            
            # 找到 released edges 中 sequenceId 最大的（即最后一个 base edge）
            max_seq_id = max([e.get('sequenceId', -1) for e in released_edges])
            last_base_seq_id = path_info.get('last_base_sequence_id', -1)

            if abs(max_seq_id - last_base_seq_id) > 1:
                # sequenceId 不一致，说明 AGV 可能还在执行旧的路径
                # 这种情况下不应该下发新的路径段
                return
        else:
            if path_info.get('last_base_sequence_id') > agv.last_node_sequence_id:
                print(f"AGV {agv.name} 的 last_base_sequence_id {path_info.get('last_base_sequence_id')} 大于 last_node_sequence_id {agv.last_node_sequence_id}")
                return
        
        # 3. 验证通过后，检查是否需要下发新的路径段
        remaining_base_edges = len(released_edges)
        
        # 按剩余未走距离？
        # If running low on base edges, issue more
        if remaining_base_edges < 2 and path_info['issued_count'] < len(path_info['full_path']):
            self._issue_path_segment(agv, path_info, first_issue=False)

    def _check_arrival(self, agv, path_info):
        """
        检查 AGV 是否到达目标节点
        需要满足以下条件：
        1. 所有路径段都已下发
        2. 路径下发后至少经过一小段时间（防止立即误判）
        3. AGV 已经接受了 Order（有 orderId）
        3.1. AGV 的 orderId 与路径的 orderId 一致（确保检查的是正确的 Order）
        4. AGV 已经完成了所有 base 路径（newBaseRequest=True）
        5. 没有剩余的 released edges（已走完所有路径）
        6. AGV 位置到达目标节点（最近节点匹配或距离小于1.0米）
        """
        full_path = path_info['full_path']
        issued_count = path_info['issued_count']
        
        # 1. 必须已下发所有路径段
        if issued_count < len(full_path):
            return False
        
        # 2. 检查路径下发后是否经过足够时间（至少 0.2 秒，防止立即误判）
        issued_time = path_info.get('issued_time', 0)
        if time.time() - issued_time < 0.1:
            return False
        
        # 3. 确保 AGV 已经接受了 Order（有 orderId）
        if not agv.orderId:
            return False
        
        # 3.1. 验证 AGV 的 orderId 与路径的 orderId 一致
        # 这确保我们检查的是正确的 Order，而不是旧的或错误的 Order
        path_order_id = path_info.get('order_id')
        if path_order_id and agv.orderId != path_order_id:
            return False
        
        # 4. 对于非空路径：必须完成所有 base 路径
        # 'newBaseRequest' 表示 AGV 已经完成了当前 base 路径
        if not agv.newBaseRequest:
            return False
        
        # 5. 额外检查：确保没有剩余的 released edges（已走完所有路径）
        released_edges = [e for e in agv.edgeStates if e.get('released')]
        if len(released_edges) > 0:
            return False
        
        # 6. 检查 AGV 位置是否到达目标节点
        target_node = path_info['target_node']
        # 找到 AGV 当前位置最近的节点
        nearest_node = self._find_nearest_node(agv.position)
        
        # 如果最近节点就是目标节点，认为已到达
        if nearest_node == target_node:
            return True
        
        # 如果最近节点不是目标节点，计算到目标节点的距离
        # 如果距离足够近（比如小于 1.0 米），也认为已到达
        target_node_data = self.graph.get_node(target_node)
        if target_node_data:
            pos = agv.position
            dist = ((pos['x'] - target_node_data['x'])**2 + 
                    (pos['y'] - target_node_data['y'])**2)**0.5
            if dist < 0.2:  # 0.2米容差
                return True
        
        return False

    def _find_nearest_node(self, pos):
        if not self.graph: return None
        min_dist = float('inf')
        best_node = None
        for node_id, node in self.graph.nodes.items():
            dist = (pos['x'] - node['x'])**2 + (pos['y'] - node['y'])**2
            if dist < min_dist:
                min_dist = dist
                best_node = node_id
        return best_node

    def _path_edge_to_vda5050(self, edge, seq_id, released):
        """将路径边转换为 VDA5050 格式（参照 SimpleAlgorithm）"""
        return {
            'edgeId': edge.get('id', ''),
            'sequenceId': seq_id,
            'description': f"Edge to {edge.get('target')}",
            'released': released,
            'startNodeId': edge.get('source'),
            'endNodeId': edge.get('target'),
            'maxSpeed': edge.get('max_speed'),
            'distance': edge.get('length')
        }
        
    def _node_to_vda5050(self, node_id, seq_id, released):
        """将节点转换为 VDA5050 格式（参照 SimpleAlgorithm）"""
        node = self.graph.get_node(node_id)
        if not node:
            return None
        return {
            'nodeId': node['id'],
            'sequenceId': seq_id,
            'nodePosition': {
                'x': node.get('x', 0),
                'y': node.get('y', 0),
                'theta': node.get('theta', 0),
                'mapId': 'map_0' 
            },
            'released': released,
            'actions': [] # Can populate actions here based on node properties
        }

