from .base import BaseAlgorithm
from common.graph import Graph
from .agv_scheduler import SmartPathPlanner, SmartTaskDispatcher
from .agv_scheduler.config import SchedulerConfig
from .mapf_planner import MapfPathPlanner
import algorithms.mapf_planner as mapf_module
import queue

PLANNER_ECBS = 'ecbs'
PLANNER_SIMPLE = 'simple'
PLANNER_SMART = 'smart'


class ThreadedAlgorithm(BaseAlgorithm):
    def __init__(self, log_cb=None, debug_mapf=False, planner_type=PLANNER_SMART):
        super().__init__(log_cb)
        
        # Communication channels
        self.move_request_queue = queue.Queue()
        self.agv_travel_status = {} # Shared dict
        self.planner_type = planner_type
        self.config = SchedulerConfig()
        self.log_cb = log_cb
        
        # Components
        self.task_allocator = SmartTaskDispatcher(
            self.move_request_queue,
            self.agv_travel_status,
            log_cb,
            config=self.config,
        )
        self.path_planner = SmartPathPlanner(
            self.move_request_queue,
            self.agv_travel_status,
            log_cb,
            config=self.config,
        )
        
        self.threads_started = False
        self.graph = None

    def init_map(self, paths):
        self.graph = Graph()
        for path in paths:
            for v in path.get('vertices', []):
                self.graph.add_vertex(v)
            for e in path.get('edges', []):
                self.graph.add_edge(e)
                self._enrich_graph_edge(e)
        # Do not build the simulator's all-pairs Floyd matrix here. Private
        # scenes can contain thousands of nodes, so the smart scheduler uses
        # on-demand Dijkstra/A* caches in GraphAdapter instead.
        if not self.threads_started and self._looks_like_single_passing_branch():
            mapf_module.ECBS_STANDALONE_AVAILABLE = False
            self.path_planner = MapfPathPlanner(
                self.move_request_queue,
                self.agv_travel_status,
                self.log_cb,
                base_size=self.config.base_size,
                horizon_size=3,
            )
            if self.log_cb:
                self.log_cb("[ThreadedAlgorithm] using MAPF planner for single-branch passing scenario", "INFO")
            self.task_allocator.enable_idle_parking = False
        if not self.threads_started:
            self.task_allocator.start()
            self.path_planner.start()
            self.threads_started = True

    def _looks_like_single_passing_branch(self):
        node_count = len(self.graph.nodes)
        if node_count > 30:
            return False
        degree = {node_id: 0 for node_id in self.graph.nodes}
        seen_edges = set()
        for source, edges in self.graph.edges.items():
            for edge in edges:
                target = edge.get('to')
                key = tuple(sorted((source, target))) + (edge.get('id'),)
                if key in seen_edges:
                    continue
                seen_edges.add(key)
                degree[source] = degree.get(source, 0) + 1
                degree[target] = degree.get(target, 0) + 1
        leaves = sum(1 for value in degree.values() if value == 1)
        branches = sum(1 for value in degree.values() if value > 2)
        return leaves == 3 and branches == 1

    def _enrich_graph_edge(self, edge):
        """Preserve simulator edge metadata that common.Graph.add_edge drops."""
        def update_one(source, target):
            for stored in self.graph.edges.get(source, []):
                if stored.get('to') == target and stored.get('id') == edge.get('id'):
                    stored['width'] = edge.get('width')
                    stored['direction'] = edge.get('direction')
                    stored['action'] = edge.get('action')
                    stored['properties'] = edge.get('properties', {})

        update_one(edge.get('from'), edge.get('to'))
        if edge.get('direction') == 'bidirectional':
            update_one(edge.get('to'), edge.get('from'))

    def reset(self):
        super().reset()
        
        # Clear queues
        while not self.move_request_queue.empty():
            try: self.move_request_queue.get_nowait()
            except queue.Empty: break
            
        self.agv_travel_status.clear()
        
        # Reset component state
        self.task_allocator.reset()
        self.path_planner.reset()

    def set_paused(self, paused):
        """设置所有线程的暂停状态"""
        if self.threads_started:
            self.task_allocator.paused = paused
            self.path_planner.paused = paused

    def process(self, agvs, tasks, current_time, action_configs=None):
        if not self.graph:
            return []

        # 1. Update thread data snapshots
        # We pass references/copies. Since AGV objects are mutable, passing the dict of objects is risky 
        # if threads modify them. But threads only read AGV state (position, status). 
        # Commands are used to modify state in the main thread app.py.
        # So it is safe enough for simulation.
        self.task_allocator.update_data(agvs, tasks, self.graph, current_time)
        self.path_planner.update_data(agvs, self.graph)
        
        # 2. Collect generated commands
        commands = []
        commands.extend(self.task_allocator.get_commands())
        commands.extend(self.path_planner.get_commands())
        
        return commands

    def diagnostics(self):
        return {
            "traffic": getattr(self.task_allocator, "metrics", {}),
            "planner": getattr(self.path_planner, "metrics", {}),
        }
