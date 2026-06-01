from .base import BaseAlgorithm
from common.graph import Graph, a_star_search
import math
import time

class SimpleAlgorithm(BaseAlgorithm):
    def __init__(self, log_cb=None):
        super().__init__(log_cb)
        self.agv_assignments = {} # agv_id -> task_id
        self.agv_full_paths = {} # agv_id -> {full_path, issued_count, task_id, phase, last_base_sequence_id}

    def init_map(self, paths):
        self.graph = Graph()
        for path in paths:
            for v in path.get('vertices', []):
                self.graph.add_vertex(v)
            for e in path.get('edges', []):
                self.graph.add_edge(e)
        self.graph.compute_adjacency_matrix()

    def reset(self):
        super().reset()
        self.agv_assignments.clear()
        self.agv_full_paths.clear()

    def process(self, agvs, tasks, current_time, action_configs=None):
        """
        :param agvs: Dict[str, AGV]
        :return: List[Dict] commands
        """
        commands = []
        if not self.graph:
            return commands

        # 1. 记录新提交的任务
        self._log_task_submissions(tasks)

        # 2. 监控执行中的任务
        self._monitor_running_tasks(agvs, tasks, commands, current_time)

        # 3. 处理任务分配（这个要放到后面，因为要确保任务分配后，AGV才能开始执行）
        self._process_assignments(agvs, tasks, commands)

        return commands

    def _task_name(self, task):
        return task.get('name') or task.get('id', '未命名任务')
        
    def _agv_name(self, agv):
        return agv.name or agv.id

    def _process_assignments(self, agvs, tasks, commands):
        # 筛选待分配任务
        pending_tasks = [t for t in tasks if t['status'] == 'submitted']
        assigned_task_ids = set(self.agv_assignments.values())
        unassigned_tasks = [t for t in pending_tasks if t['id'] not in assigned_task_ids]
        
        unassigned_tasks.sort(key=self._parse_start_time)
        
        idle_agvs = []
        for agv_id, agv in agvs.items():
            # 注意：这里我们读取AGV状态，但不修改它
            if agv.status == 'idle' and agv_id not in self.agv_assignments:
                idle_agvs.append(agv_id)
        
        for task in unassigned_tasks:
            if not idle_agvs:
                break
            
            # 寻找最近的空闲 AGV
            best_agv_id = None
            min_dist = float('inf')
            start_node_id = task['start_vertex']
            
            for agv_id in idle_agvs:
                agv = agvs[agv_id]
                dist = self._get_distance_from_agv_to_node(agv, start_node_id)
                if dist < min_dist:
                    min_dist = dist
                    best_agv_id = agv_id
            
            if best_agv_id:
                self._assign_task_to_agv(agvs[best_agv_id], task, commands)
                idle_agvs.remove(best_agv_id)

    def _assign_task_to_agv(self, agv, task, commands):
        agv_id = agv.id
        self.log(f"任务 {self._task_name(task)} 分配给 AGV {self._agv_name(agv)}")
        
        self.agv_assignments[agv_id] = task['id']
        
        # 产生命令：更新任务状态
        commands.append({
            'type': 'UPDATE_TASK',
            'task_id': task['id'],
            'updates': {'status': 'assigned', 'agv_id': agv_id}
        })
        
        # 规划路径: AGV -> 取货点
        nearest_node = self.find_nearest_node(agv.position)
        if nearest_node:
            self._plan_and_issue_path(
                agv=agv,
                task=task,
                agv_id=agv_id,
                start_node=nearest_node,
                target_node=task['start_vertex'],
                order_id_suffix='pickup',
                phase='pickup',
                update_task_status_to='moving_to_pickup',
                commands=commands,
                no_path_msg=f"AGV {self._agv_name(agv)} 无法到达任务起点，未找到路径"
            )
        else:
            self.log(f"AGV {self._agv_name(agv)} 附近无节点，无法规划路径", level='WARN')

    def _monitor_running_tasks(self, agvs, tasks, commands, current_time):
        for agv_id, task_id in list(self.agv_assignments.items()):
            agv = agvs.get(agv_id)
            if not agv: continue 
            
            task = next((t for t in tasks if t['id'] == task_id), None)
            if not task:
                self._clear_assignment(agv_id, commands)
                continue

            # VDA5050: 路径更新检查
            if agv_id in self.agv_full_paths:
                self._check_and_update_path(agv, agv_id, commands)

            # 业务逻辑状态推进
            self._update_agv_task_logic(agv, task, commands, current_time)

    def _plan_and_issue_path(self, agv, task, agv_id, start_node, target_node, 
                            order_id_suffix, phase, update_task_status_to,
                            commands, no_path_msg):
        
        # 检查起点和终点是否相同
        if start_node == target_node:
            # AGV 已经在目标位置，生成一个只包含起始节点的 Order
            seq_id = 0
            nodes = []
            edges = []
            
            start_v = self.graph.get_node(start_node)
            if not start_v:
                if no_path_msg: self.log(no_path_msg, level='WARN')
                return False
            
            nodes.append(self._node_to_vda5050(start_v, seq_id, True))
            
            self.agv_full_paths[agv_id] = {
                'full_path': [],  # 空路径
                'issued_count': 0,
                'task_id': task['id'],
                'phase': phase,
                'last_base_sequence_id': seq_id
            }
        else:
            full_path_edges = a_star_search(self.graph, start_node, target_node)
            if full_path_edges is None:
                if no_path_msg: self.log(no_path_msg, level='WARN')
                return False
            
            base_size = min(3, len(full_path_edges))
            horizon_size = min(3, len(full_path_edges) - base_size)
            
            # 初始 SequenceId
            seq_id = 0
            nodes = []
            edges = []
            
            # 添加起始节点 (SequenceId=0)
            start_v = self.graph.get_node(start_node)
            nodes.append(self._node_to_vda5050(start_v, seq_id, True))
            seq_id += 1
            
            # 生成 Base 部分
            for i in range(base_size):
                edge_info = full_path_edges[i]
                # Edge
                edges.append(self._path_edge_to_vda5050(edge_info, seq_id, True))
                seq_id += 1
                # Target Node
                target_v = self.graph.get_node(edge_info['target'])
                nodes.append(self._node_to_vda5050(target_v, seq_id, True))
                seq_id += 1
            
            # 记录最后一个 Base 的 SequenceId，用于 Update 时衔接
            last_base_seq_id = seq_id - 1

            # 生成 Horizon 部分
            for i in range(horizon_size):
                edge_info = full_path_edges[base_size + i]
                # Edge
                edges.append(self._path_edge_to_vda5050(edge_info, seq_id, False))
                seq_id += 1
                # Target Node
                target_v = self.graph.get_node(edge_info['target'])
                nodes.append(self._node_to_vda5050(target_v, seq_id, False))
                seq_id += 1
            
            self.agv_full_paths[agv_id] = {
                'full_path': full_path_edges,
                'issued_count': base_size, # 已释放的边数量
                'task_id': task['id'],
                'phase': phase,
                'last_base_sequence_id': last_base_seq_id
            }
        
        # 生成 Order（起点=终点时，nodes 只有一个节点，edges 为空）
        order_data = {
            'orderId': f"order_{time.time()}_{agv.name}",
            'orderUpdateId': 0,
            'nodes': nodes,
            'edges': edges
        }
        
        # 产生命令：发送 Order
        commands.append({
            'type': 'SEND_ORDER',
            'agv_id': agv_id,
            'order': order_data
        })
        
        if update_task_status_to:
            commands.append({
                'type': 'UPDATE_TASK',
                'task_id': task['id'],
                'updates': {'status': update_task_status_to}
            })
            
            # 同时更新 AGV 上的任务快照 (App负责执行)
            commands.append({
                'type': 'UPDATE_AGV_TASK_SNAPSHOT',
                'agv_id': agv_id,
                'task_snapshot': {
                    'id': task['id'],
                    'name': self._task_name(task),
                    'status': update_task_status_to,
                    'start_vertex': task.get('start_vertex'),
                    'end_vertex': task.get('end_vertex'),  # 向后兼容
                    'end_vertices': self._get_end_vertices(task),  # 新格式
                    'current_end_index': self._get_current_end_index(task)
                }
            })

        return True

    def _check_and_update_path(self, agv, agv_id, commands):
        if agv_id not in self.agv_full_paths: return
        
        path_info = self.agv_full_paths[agv_id]
        full_path_edges = path_info['full_path']
        issued_count = path_info['issued_count']
        last_base_seq_id = path_info.get('last_base_sequence_id', 0)
        
        # 检查是否需要下发新的路径
        # agv.edgeStates 包含了所有边 (released & unreleased)
        # 因为 AGV 现在会删除走过的边，所以 released_edges 的数量直接反映了剩余的 Base 边数
        
        released_edges = [e for e in agv.edgeStates if e.get('released')]
        remaining_base_edges = len(released_edges)
        
        if remaining_base_edges < 2:
            if issued_count < len(full_path_edges):
                remaining_path = full_path_edges[issued_count:]
                
                # 下发策略: 
                # 取接下来的一段作为新的 Base (例如3条边)
                # 再取一段作为 Horizon
                
                base_size = min(3, len(remaining_path))
                new_base_path = remaining_path[:base_size]
                
                horizon_size = min(3, len(remaining_path) - base_size)
                new_horizon_path = remaining_path[base_size:base_size + horizon_size] if horizon_size > 0 else []

                nodes = []
                edges = []
                
                # SequenceId 从上一个 Base 的末尾继续，这样覆盖掉之前的 Horizon
                seq_id = last_base_seq_id + 1
                
                # 第一个 node 应该是第一个 Edge 的 source
                if base_size > 0:
                    first_edge = new_base_path[0]
                    source_node = self.graph.get_node(first_edge['source'])
                    if source_node:
                        nodes.append(self._node_to_vda5050(source_node, seq_id, True))
                        seq_id += 1
                
                # Base 部分
                for i in range(base_size):
                    edge_info = new_base_path[i]
                    # Edge
                    edges.append(self._path_edge_to_vda5050(edge_info, seq_id, True))
                    seq_id += 1
                    # Target Node
                    target_v = self.graph.get_node(edge_info['target'])
                    nodes.append(self._node_to_vda5050(target_v, seq_id, True))
                    seq_id += 1
                
                # 更新 last_base_sequence_id 到新的 Base 末尾
                new_last_base_seq_id = seq_id - 1

                # Horizon 部分
                for i in range(horizon_size):
                    edge_info = new_horizon_path[i]
                    # Edge
                    edges.append(self._path_edge_to_vda5050(edge_info, seq_id, False))
                    seq_id += 1
                    # Target Node
                    target_v = self.graph.get_node(edge_info['target'])
                    nodes.append(self._node_to_vda5050(target_v, seq_id, False))
                    seq_id += 1
                
                order_data = {
                    'orderId': agv.orderId,
                    'orderUpdateId': agv.orderUpdateId + 1,
                    'nodes': nodes,
                    'edges': edges
                }
                
                commands.append({
                    'type': 'SEND_ORDER',
                    'agv_id': agv_id,
                    'order': order_data
                })
                
                path_info['issued_count'] = issued_count + base_size
                path_info['last_base_sequence_id'] = new_last_base_seq_id
                self.log(f"AGV {self._agv_name(agv)} 路径追加下发")

    def _get_end_vertices(self, task):
        """获取任务的终点列表（支持多个终点）"""
        # 优先使用 end_vertices 数组（新格式）
        if 'end_vertices' in task and isinstance(task['end_vertices'], list) and len(task['end_vertices']) > 0:
            return task['end_vertices']
        # 向后兼容：使用单个 end_vertex
        elif 'end_vertex' in task and task['end_vertex']:
            return [task['end_vertex']]
        return []
    
    def _get_current_end_index(self, task):
        """获取当前正在前往的终点索引"""
        return task.get('current_end_index', 0)
    
    def _update_agv_task_logic(self, agv, task, commands, current_time):
        if agv.wait_until is not None:
            return
            
        target_node_id = None
        if task['status'] == 'moving_to_pickup':
            target_node_id = task['start_vertex']
        elif task['status'] == 'moving_to_dropoff':
            # 支持多个终点
            end_vertices = self._get_end_vertices(task)
            current_end_index = self._get_current_end_index(task)
            if end_vertices and current_end_index < len(end_vertices):
                target_node_id = end_vertices[current_end_index]
            else:
                target_node_id = task.get('end_vertex')  # 向后兼容
        
        if not target_node_id: return
        
        if not agv.orderId:
            return
        
        # 检查是否还有剩余路径未下发
        agv_id = agv.id
        has_remaining_path = False
        if agv_id in self.agv_full_paths:
            path_info = self.agv_full_paths[agv_id]
            has_remaining_path = path_info['issued_count'] < len(path_info['full_path'])
        print(f"agv {agv_id} {self.agv_full_paths[agv_id]['issued_count']}, {len(self.agv_full_paths[agv_id]['full_path'])}")
        # 到达判定: base完成 (newBaseRequest) + 无剩余未下发 + 有有效的 Order
        # agv.newBaseRequest 表示当前 released edges 已经走完
        # 如果还有未下发的路径，说明还没到最终目的地
        # 必须确保 AGV 有 Order，避免误判空状态为任务完成
        
        if agv.newBaseRequest and not has_remaining_path and agv.orderId:
            # 还需要确认当前位置是否真的是目标节点
            # (简化判定: 如果 base 走完了且没有更多路径，那就是到了)
            
            def complete_task(log_level, message, include_snapshot=False):
                """Shared completion logic for pickup/dropoff."""
                self.log(message, log_level)
                commands.append({
                    'type': 'UPDATE_TASK',
                    'task_id': task['id'],
                    'updates': {
                        'status': 'completed',
                        'completed_at_sim': current_time
                    }
                })
                if include_snapshot:
                    commands.append({
                        'type': 'UPDATE_AGV_TASK_SNAPSHOT',
                        'agv_id': agv_id,
                        'task_snapshot': None
                    })

            def reset_agv_path():
                if agv_id in self.agv_full_paths:
                    del self.agv_full_paths[agv_id]

            def plan_dropoff(end_vertices, end_index, start_node, order_suffix, no_path_msg):
                reset_agv_path()
                commands.append({
                    'type': 'UPDATE_TASK',
                    'task_id': task['id'],
                    'updates': {
                        'status': 'moving_to_dropoff',
                        'current_end_index': end_index
                    }
                })
                self._plan_and_issue_path(
                    agv=agv,
                    task=task,
                    agv_id=agv_id,
                    start_node=start_node,
                    target_node=end_vertices[end_index],
                    order_id_suffix=order_suffix,
                    phase='dropoff',
                    update_task_status_to='moving_to_dropoff',
                    commands=commands,
                    no_path_msg=no_path_msg
                )

            if task['status'] == 'moving_to_pickup':
                self.log(f"AGV {self._agv_name(agv)} 到达取货点")
                
                # 获取终点列表
                end_vertices = self._get_end_vertices(task)
                if not end_vertices:
                    complete_task('INFO', f"Task {task['id']} has no end vertices, marking as completed", include_snapshot=True)
                    return
                
                # 规划第一个 Dropoff
                current_end_index = 0
                plan_dropoff(
                    end_vertices=end_vertices,
                    end_index=current_end_index,
                    start_node=task['start_vertex'],
                    order_suffix='dropoff',
                    no_path_msg=f"任务 {self._task_name(task)} 未找到送货路径"
                )
                    
            elif task['status'] == 'moving_to_dropoff':
                # 获取终点列表和当前索引
                end_vertices = self._get_end_vertices(task)
                current_end_index = self._get_current_end_index(task)
                
                if not end_vertices:
                    complete_task('WARN', f"Task {task['id']} has no end vertices, marking as completed")
                    return
                
                # 检查是否还有更多终点
                next_end_index = current_end_index + 1
                if next_end_index < len(end_vertices):
                    # 还有更多终点，前往下一个
                    next_end_vertex = end_vertices[next_end_index]
                    self.log(f"AGV {self._agv_name(agv)} 到达送货点 {current_end_index + 1}/{len(end_vertices)}，前往下一个送货点 {next_end_index + 1}/{len(end_vertices)}")
                    plan_dropoff(
                        end_vertices=end_vertices,
                        end_index=next_end_index,
                        start_node=end_vertices[current_end_index],  # 从当前终点出发
                        order_suffix=f'dropoff_{next_end_index}',
                        no_path_msg=f"任务 {self._task_name(task)} 未找到到下一个送货点的路径"
                    )
                else:
                    # 所有终点都已完成
                    complete_task('INFO', f"AGV {self._agv_name(agv)} 完成任务 {self._task_name(task)}")
                
                commands.append({
                    'type': 'UPDATE_AGV_TASK_SNAPSHOT',
                    'agv_id': agv_id,
                    'task_snapshot': None # Clear task
                })
                
                self._clear_assignment(agv_id, commands)

    def _clear_assignment(self, agv_id, commands):
        """清除任务分配，并将AGV状态设置为idle"""
        if agv_id in self.agv_assignments:
            del self.agv_assignments[agv_id]
        if agv_id in self.agv_full_paths:
            del self.agv_full_paths[agv_id]
        
        # 通过命令设置AGV状态为idle，并清理路径
        commands.append({
            'type': 'UPDATE_AGV_STATUS',
            'agv_id': agv_id,
            'status': 'idle',
            'clear_paths': True
        })

    # ... helpers ...
    def _log_task_submissions(self, tasks):
        for task in tasks:
            task_id = task.get('id')
            if not task_id: continue
            if task.get('status') == 'submitted' and task_id not in self.seen_submitted_tasks:
                self.seen_submitted_tasks.add(task_id)
                self.log(f"收到任务: {self._task_name(task)}")

    def _get_distance_from_agv_to_node(self, agv, node_id):
        pos = agv.position
        if node_id in self.graph.nodes:
            node = self.graph.nodes[node_id]
            return math.sqrt((pos['x'] - node['x'])**2 + (pos['y'] - node['y'])**2)
        return float('inf')

    def find_nearest_node(self, pos):
        if not self.graph: return None
        min_dist = float('inf')
        best_node = None
        for node_id, node in self.graph.nodes.items():
            dist = math.sqrt((pos['x'] - node['x'])**2 + (pos['y'] - node['y'])**2)
            if dist < min_dist:
                min_dist = dist
                best_node = node_id
        return best_node

    def _parse_start_time(self, task):
        start_time = task.get('start_time', '')
        if not start_time: return float('inf')
        try:
            parts = start_time.split(':')
            return int(parts[0]) * 60 + int(parts[1])
        except: return float('inf')

    def _path_edge_to_vda5050(self, edge, seq_id, released):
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
        
    def _node_to_vda5050(self, node, seq_id, released):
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
