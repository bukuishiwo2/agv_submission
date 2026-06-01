import heapq
import math
import numpy as np

class Graph:
    def __init__(self):
        self.nodes = {} # id -> {x, y, z, ...}
        self.edges = {} # from_id -> [ {to_id, cost, length, ...} ]
        self.adjacency_matrix = None  # 邻接矩阵，存储所有点对之间的最短路径cost
        self.node_id_to_index = None  # 节点ID到矩阵索引的映射

    def add_vertex(self, v):
        self.nodes[v['id']] = v

    def add_edge(self, e):
        # e: {id, from, to, direction, length, cost, ...}
        f, t = e['from'], e['to']
        cost = e.get('cost') or e.get('length') or 1.0
        
        if f not in self.edges: self.edges[f] = []
        self.edges[f].append({
            'to': t,
            'cost': cost,
            'length': e.get('length', cost),
            'max_speed': e.get('max_speed', 1.0),
            'id': e['id']
        })

        if e.get('direction') == 'bidirectional':
            if t not in self.edges: self.edges[t] = []
            self.edges[t].append({
                'to': f,
                'cost': cost,
                'length': e.get('length', cost),
                'max_speed': e.get('max_speed', 1.0),
                'id': e['id']
            })

    def get_neighbors(self, node_id):
        return self.edges.get(node_id, [])

    def heuristic(self, u_id, v_id):
        if u_id not in self.nodes or v_id not in self.nodes:
            return 0
        return self.get_cost(u_id, v_id)
        
    def get_node(self, node_id):
        return self.nodes.get(node_id)
    
    def compute_adjacency_matrix(self):
        """
        计算图的邻接矩阵（所有点对之间的最短路径）
        使用Floyd-Warshall算法计算所有点对之间的最短距离
        结果保存在 self.adjacency_matrix 和 self.node_id_to_index 中
        """
        node_ids = sorted(self.nodes.keys())
        n = len(node_ids)
        self.node_id_to_index = {node_id: idx for idx, node_id in enumerate(node_ids)}
        
        # 初始化邻接矩阵，默认值为无穷大
        self.adjacency_matrix = [[float('inf')] * n for _ in range(n)]
        
        # 对角线元素设为0（节点到自身的cost为0）
        for i in range(n):
            self.adjacency_matrix[i][i] = 0.0
        
        # 填充直接边的位置
        for from_id, edges_list in self.edges.items():
            if from_id not in self.node_id_to_index:
                continue
            from_idx = self.node_id_to_index[from_id]
            for edge in edges_list:
                to_id = edge['to']
                if to_id in self.node_id_to_index:
                    to_idx = self.node_id_to_index[to_id]
                    cost = edge['cost']
                    # 如果已经有值，取最小值（处理多重边的情况）
                    self.adjacency_matrix[from_idx][to_idx] = min(
                        self.adjacency_matrix[from_idx][to_idx], cost
                    )
        
        # 使用Floyd-Warshall算法计算所有点对之间的最短路径
        for k in range(n):
            for i in range(n):
                for j in range(n):
                    # 如果通过中间节点k可以缩短路径
                    if self.adjacency_matrix[i][k] != float('inf') and \
                       self.adjacency_matrix[k][j] != float('inf'):
                        self.adjacency_matrix[i][j] = min(
                            self.adjacency_matrix[i][j],
                            self.adjacency_matrix[i][k] + self.adjacency_matrix[k][j]
                        )
        
        return self.adjacency_matrix, self.node_id_to_index
    
    def get_cost(self, from_id, to_id):
        """
        获取任意两点间的最短路径cost
        直接从保存的邻接矩阵中查询
        
        参数:
            from_id: 起始节点ID
            to_id: 目标节点ID
        
        返回:
            如果存在路径，返回cost（浮点数）
            如果不存在路径，返回None
        """
        # 如果邻接矩阵未计算，先计算
        if self.adjacency_matrix is None or self.node_id_to_index is None:
            self.compute_adjacency_matrix()
        
        if from_id not in self.node_id_to_index or to_id not in self.node_id_to_index:
            return None
        
        from_idx = self.node_id_to_index[from_id]
        to_idx = self.node_id_to_index[to_id]
        cost = self.adjacency_matrix[from_idx][to_idx]
        
        # 如果是无穷大，说明不存在路径
        if cost == float('inf'):
            return None
        
        return cost

def a_star_search(graph, start_id, goal_id):
    if start_id not in graph.nodes or goal_id not in graph.nodes:
        return None

    frontier = []
    heapq.heappush(frontier, (0, start_id))
    came_from = {start_id: None}
    cost_so_far = {start_id: 0}

    while frontier:
        _, current = heapq.heappop(frontier)

        if current == goal_id:
            break

        for edge in graph.get_neighbors(current):
            next_node = edge['to']
            new_cost = cost_so_far[current] + edge['cost']
            
            if next_node not in cost_so_far or new_cost < cost_so_far[next_node]:
                cost_so_far[next_node] = new_cost
                priority = new_cost + graph.heuristic(next_node, goal_id)
                heapq.heappush(frontier, (priority, next_node))
                came_from[next_node] = (current, edge['id']) # Store parent and edge used

    if goal_id not in came_from:
        return None

    # Reconstruct path
    path = []
    current = goal_id
    while current != start_id:
        parent_info = came_from[current]
        if parent_info is None: # Should not happen if path exists
            return None
        parent, edge_id = parent_info
        # Store edge with direction context
        path.append({'id': edge_id, 'source': parent, 'target': current})
        current = parent
    
    path.reverse()
    return path

