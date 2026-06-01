import math
import queue
import threading
import time
from typing import Any, Dict, List, Optional

from .battery_manager import BatteryManager
from .config import SchedulerConfig
from .graph_adapter import GraphAdapter
from .task_optimizer import TaskOptimizer
from .traffic_manager import TrafficManager


class SmartTaskDispatcher(threading.Thread):
    def __init__(self, move_request_queue, agv_travel_status, log_cb=None, config: Optional[SchedulerConfig] = None):
        super().__init__(daemon=True)
        self.move_request_queue = move_request_queue
        self.agv_travel_status = agv_travel_status
        self.log_cb = log_cb
        self.config = config or SchedulerConfig()
        self.running = True
        self.paused = False
        self.graph = GraphAdapter(narrow_edge_width=self.config.narrow_edge_width)
        self.battery = BatteryManager(self.graph, self.config.low_battery_threshold, self.config.critical_battery_threshold)
        self.optimizer = TaskOptimizer(self.graph, self.config.merge_detour_ratio)
        self.traffic = TrafficManager(self.graph)
        self.agv_assignments: Dict[str, str] = {}
        self.generated_commands: List[Dict[str, Any]] = []
        self.commands_lock = threading.Lock()
        self.data_lock = threading.Lock()
        self.latest_agvs = {}
        self.latest_tasks: List[Dict[str, Any]] = []
        self.current_time = 0.0
        self.seen_submitted_tasks = set()
        self.enable_idle_parking = True
        self.metrics = {
            "traffic_limited": 0,
            "traffic_limited_reasons": {},
            "last_traffic_summary": {},
        }

    def update_data(self, agvs, tasks, graph, current_time=0.0):
        with self.data_lock:
            self.latest_agvs = agvs
            self.latest_tasks = tasks
            self.current_time = current_time
            if graph is not self.graph.graph:
                self.graph.update(graph)
                self.battery.graph = self.graph
                self.optimizer.graph = self.graph
                self.traffic.update_graph(self.graph)

    def get_commands(self):
        with self.commands_lock:
            commands = self.generated_commands[:]
            self.generated_commands.clear()
            return commands

    def reset(self):
        self.agv_assignments.clear()
        self.seen_submitted_tasks.clear()
        self.traffic.limited_reasons.clear()
        self.metrics = {"traffic_limited": 0, "traffic_limited_reasons": {}, "last_traffic_summary": {}}
        with self.commands_lock:
            self.generated_commands.clear()

    def log(self, msg, level="INFO"):
        if self.log_cb:
            self.log_cb(f"[SmartDispatcher] {msg}", level)

    def run(self):
        while self.running:
            if self.paused:
                time.sleep(0.5)
                continue
            try:
                self._run_cycle()
            except Exception as exc:
                self.log(f"dispatcher cycle failed: {exc}", "ERROR")
                import traceback
                traceback.print_exc()
            time.sleep(self.config.allocator_cycle_s)

    def _run_cycle(self):
        with self.data_lock:
            agvs = dict(self.latest_agvs)
            tasks = list(self.latest_tasks)
            current_time = self.current_time
        if not self.graph.graph:
            return
        self._log_submissions(tasks)
        self._monitor_assignments(agvs, tasks)
        self.traffic.update_snapshot(agvs, tasks, self.agv_assignments, self.agv_travel_status)
        self.metrics["last_traffic_summary"] = self.traffic.last_summary
        self._assign_pending(agvs, tasks, current_time)
        self._schedule_idle_charging(agvs)

    def _monitor_assignments(self, agvs, tasks):
        for agv_id, task_id in list(self.agv_assignments.items()):
            agv = agvs.get(agv_id)
            task = self._find_task(tasks, task_id)
            if not agv or not task:
                self._clear_assignment(agv_id)
                continue
            status = self.agv_travel_status.get(agv_id, {})
            if status.get("status") == "reached":
                self.agv_travel_status[agv_id] = {"status": "idle"}
                self._handle_arrival(agv, task, status)
            elif status.get("status") == "failed":
                self.log(f"{getattr(agv, 'name', agv_id)} planning failed: {status.get('reason')}", "WARN")
                self.agv_travel_status[agv_id] = {"status": "idle"}
                if task.get("status") not in {"completed", "submitted"}:
                    self._emit({"type": "UPDATE_TASK", "task_id": task_id, "updates": {"status": "submitted", "agv_id": None}})
                self._clear_assignment(agv_id, clear_paths=True)

    def _assign_pending(self, agvs, tasks, current_time):
        active_limit = self._active_assignment_limit(agvs)
        if len(self.agv_assignments) >= active_limit:
            return
        pending = [t for t in tasks if t.get("status") == "submitted" and t.get("id") not in set(self.agv_assignments.values())]
        if not pending:
            return
        pending.sort(key=lambda t: (self.optimizer.priority_value(t), self._deadline_seconds(t), t.get("created_at") or ""))
        if len(self.graph.nodes) > 40:
            pending = pending[: max(40, min(180, active_limit * 6))]
        idle_ids = [agv_id for agv_id, agv in agvs.items() if getattr(agv, "status", "idle") == "idle" and agv_id not in self.agv_assignments]

        if len(self.graph.nodes) > 40:
            self._assign_pending_batch(agvs, pending, idle_ids, active_limit)
            return

        reserved_hot_zones = set()
        for task in pending:
            if not idle_ids or len(self.agv_assignments) >= active_limit:
                return
            best_id = self._best_agv(idle_ids, agvs, task, reserved_hot_zones)
            if not best_id:
                continue
            self._assign(agvs[best_id], task)
            target_zone = self.traffic.zone_for_node((self._end_vertices(task) or [task.get("end_vertex")])[0])
            if target_zone:
                reserved_hot_zones.add(target_zone)
            idle_ids.remove(best_id)

    def _assign_pending_batch(self, agvs, pending, idle_ids, active_limit):
        pairs = []
        for task in pending:
            for agv_id in idle_ids:
                cost = self._candidate_cost(agvs[agv_id], task)
                if cost is None:
                    continue
                pairs.append((cost, agv_id, task))
        pairs.sort(key=lambda item: item[0])
        used_agvs = set()
        used_tasks = set()
        reserved_hot_zones = set()
        for cost, agv_id, task in pairs:
            if len(self.agv_assignments) >= active_limit:
                return
            task_id = task.get("id")
            if agv_id in used_agvs or task_id in used_tasks:
                continue
            target_zone = self.traffic.zone_for_node((self._end_vertices(task) or [task.get("end_vertex")])[0])
            if target_zone in reserved_hot_zones:
                continue
            decision = self._traffic_decision_for(agvs[agv_id], task)
            if decision and not decision.allowed:
                self._record_limit(task, agv_id, decision.reasons)
                continue
            self._assign(agvs[agv_id], task)
            used_agvs.add(agv_id)
            used_tasks.add(task_id)
            if target_zone:
                reserved_hot_zones.add(target_zone)

    def _candidate_cost(self, agv, task) -> Optional[float]:
        pickup = task.get("start_vertex")
        end_vertices = self._end_vertices(task)
        dropoff = end_vertices[0] if end_vertices else task.get("end_vertex")
        start = self._current_node(agv)
        if not start or not pickup:
            return None
        battery_plan = self.battery.plan_for_task(agv, start, pickup, dropoff)
        if battery_plan.risk == "danger":
            return None
        to_pickup = self.graph.distance(start, pickup)
        if to_pickup == float("inf"):
            return None
        task_leg = self.graph.distance(pickup, dropoff) if dropoff else 0.0
        decision = self._traffic_decision_for(agv, task)
        traffic_score = decision.score if decision else 0.0
        density_penalty = self._target_density_penalty(dropoff or pickup, self.latest_agvs)
        priority = self.optimizer.priority_value(task)
        deadline = self._deadline_seconds(task)
        deadline_bonus = 0.0 if deadline == float("inf") else max(0.0, 600.0 - deadline) * -0.02
        battery_penalty = {"safe": 0.0, "attention": 20.0, "risk": 100.0, "danger": 10000.0}[battery_plan.risk]
        return 0.45 * to_pickup + 0.10 * task_leg + 0.20 * traffic_score + 0.10 * density_penalty + 6.0 * priority + 0.10 * battery_penalty + deadline_bonus

    def _traffic_decision_for(self, agv, task):
        start = self._current_node(agv)
        pickup = task.get("start_vertex")
        end_vertices = self._end_vertices(task)
        dropoff = end_vertices[0] if end_vertices else task.get("end_vertex")
        route_nodes = self.traffic.path_nodes(self.graph, start, pickup, dropoff)
        return self.traffic.route_decision(route_nodes, task)

    def _best_agv(self, candidate_ids, agvs, task, reserved_hot_zones=None) -> Optional[str]:
        reserved_hot_zones = reserved_hot_zones or set()
        pickup = task.get("start_vertex")
        end_vertices = self._end_vertices(task)
        dropoff = end_vertices[0] if end_vertices else task.get("end_vertex")
        best_id = None
        best_cost = float("inf")
        for agv_id in candidate_ids:
            agv = agvs[agv_id]
            start = self._current_node(agv)
            if not start or not pickup:
                continue
            battery_plan = self.battery.plan_for_task(agv, start, pickup, dropoff)
            if battery_plan.risk == "danger":
                continue
            travel = self.graph.distance(start, pickup)
            if travel == float("inf"):
                continue
            traffic_decision = None
            if len(self.graph.nodes) > 40:
                route_nodes = self.traffic.path_nodes(self.graph, start, pickup, dropoff)
                traffic_decision = self.traffic.route_decision(route_nodes, task)
                target_zone = self.traffic.zone_for_node(dropoff or pickup)
                if target_zone in reserved_hot_zones:
                    traffic_decision.score += 25.0
                    traffic_decision.reasons.append(f"hotspot_batch_limit:{target_zone}")
                if not traffic_decision.allowed:
                    self._record_limit(task, agv_id, traffic_decision.reasons)
                    continue
                route_penalty = self._route_congestion_penalty(start, pickup, dropoff, agvs) + traffic_decision.score
                density_penalty = self._target_density_penalty(dropoff or pickup, agvs)
            else:
                route_penalty = 0.0
                density_penalty = 0.0
            priority_penalty = 10.0 * self.optimizer.priority_value(task)
            battery_penalty = {"safe": 0.0, "attention": 20.0, "risk": 100.0, "danger": 10000.0}[battery_plan.risk]
            load_penalty = len([1 for aid in self.agv_assignments if aid == agv_id]) * 5.0
            cost = 0.35 * travel + 0.20 * route_penalty + 0.15 * density_penalty + 0.15 * priority_penalty + 0.15 * battery_penalty + load_penalty
            if traffic_decision and traffic_decision.reasons:
                cost += min(60.0, 8.0 * len(traffic_decision.reasons))
            if cost < best_cost:
                best_cost = cost
                best_id = agv_id
        return best_id

    def _record_limit(self, task, agv_id: str, reasons: List[str]) -> None:
        self.metrics["traffic_limited"] = self.metrics.get("traffic_limited", 0) + 1
        for reason in reasons:
            self.metrics.setdefault("traffic_limited_reasons", {})
            self.metrics["traffic_limited_reasons"][reason] = self.metrics["traffic_limited_reasons"].get(reason, 0) + 1
        if self.metrics["traffic_limited"] <= 20 or self.metrics["traffic_limited"] % 100 == 0:
            self.log(f"traffic_limit task={task.get('name') or task.get('id')} agv={agv_id} reasons={reasons}", "INFO")

    def _route_congestion_penalty(self, start, pickup, dropoff, agvs) -> float:
        nodes = []
        for a, b in ((start, pickup), (pickup, dropoff)):
            if not a or not b:
                continue
            path = self.graph.shortest_path(a, b)
            if not path:
                continue
            for edge in path:
                nodes.append(edge.get("source"))
                nodes.append(edge.get("target"))
        if not nodes:
            return 0.0
        occupied = [self._current_node(agv) for agv in agvs.values()]
        occupied = [node for node in occupied if node]
        penalty = 0.0
        for node in set(nodes):
            degree = len(self.graph.neighbors(node))
            nearby = sum(1 for other in occupied if other == node or self.graph.euclidean(other, node) < 4.0)
            penalty += nearby * (4.0 if degree <= 2 else 2.0)
        narrow_steps = 0
        for a, b in zip(nodes, nodes[1:]):
            if self.graph.resource_for_move(a, b)[0] in {"narrow", "elevator"}:
                narrow_steps += 1
        return penalty + narrow_steps * 0.5

    def _target_density_penalty(self, target, agvs) -> float:
        if not target:
            return 0.0
        count = 0
        for agv in agvs.values():
            node = self._current_node(agv)
            if node and self.graph.euclidean(node, target) < 6.0:
                count += 1
        return float(count * count)

    def _active_assignment_limit(self, agvs) -> int:
        node_count = len(self.graph.nodes)
        narrow_count = sum(1 for resource in self.graph.resource_by_pair.values() if resource and resource[0] in {"narrow", "elevator"})
        if node_count <= 30 and narrow_count:
            return max(1, len(agvs))
        if node_count <= 80 and narrow_count > node_count:
            return max(1, min(3, len(agvs) // 2))
        if node_count > 200:
            return max(8, min(len(agvs), 20))
        return max(1, len(agvs))

    def _assign(self, agv, task):
        task_id = task["id"]
        agv_id = agv.id
        end_vertices = self.optimizer.ordered_end_vertices(task.get("start_vertex"), self._end_vertices(task))
        self.agv_assignments[agv_id] = task_id
        self._emit({"type": "UPDATE_TASK", "task_id": task_id, "updates": {"status": "assigned", "agv_id": agv_id, "current_end_index": 0}})
        self._emit({
            "type": "UPDATE_AGV_TASK_SNAPSHOT",
            "agv_id": agv_id,
            "task_snapshot": {
                "id": task_id,
                "name": task.get("name"),
                "status": "moving_to_pickup",
                "start_vertex": task.get("start_vertex"),
                "end_vertex": end_vertices[0] if end_vertices else task.get("end_vertex"),
                "end_vertices": end_vertices,
                "current_end_index": 0,
            },
        })
        self._emit({"type": "UPDATE_TASK", "task_id": task_id, "updates": {"status": "moving_to_pickup", "end_vertices": end_vertices}})
        self.agv_travel_status[agv_id] = {"status": "pre-planning"}
        self.move_request_queue.put({
            "agv_id": agv_id,
            "target_node": task.get("start_vertex"),
            "task_id": task_id,
            "phase": "pickup",
            "priority": task.get("priority"),
        })
        self.log(f"assigned {task.get('name') or task_id} to {getattr(agv, 'name', agv_id)}")

    def _handle_arrival(self, agv, task, travel_status):
        phase = self._arrival_phase(task, travel_status)
        end_vertices = self._end_vertices(task)
        if phase == "pickup":
            if not end_vertices:
                self._complete_task(agv, task)
                return
            self._move_to_dropoff(agv, task, end_vertices, 0)
        elif phase == "dropoff":
            idx = self._current_end_index(task, travel_status)
            next_idx = idx + 1
            if next_idx < len(end_vertices):
                self._move_to_dropoff(agv, task, end_vertices, next_idx)
            else:
                self._complete_task(agv, task)
        else:
            self.log(f"arrival for {task.get('id')} could not be resolved; target={travel_status.get('target_node')}", "WARN")

    def _move_to_dropoff(self, agv, task, end_vertices, index):
        target = end_vertices[index]
        task_id = task["id"]
        self._emit({"type": "UPDATE_TASK", "task_id": task_id, "updates": {"status": "moving_to_dropoff", "current_end_index": index}})
        self._emit({
            "type": "UPDATE_AGV_TASK_SNAPSHOT",
            "agv_id": agv.id,
            "task_snapshot": {
                "id": task_id,
                "name": task.get("name"),
                "status": "moving_to_dropoff",
                "start_vertex": task.get("start_vertex"),
                "end_vertex": target,
                "end_vertices": end_vertices,
                "current_end_index": index,
            },
        })
        self.agv_travel_status[agv.id] = {"status": "pre-planning"}
        self.move_request_queue.put({"agv_id": agv.id, "target_node": target, "task_id": task_id, "phase": "dropoff"})

    def _complete_task(self, agv, task):
        task_id = task["id"]
        self._emit({"type": "UPDATE_TASK", "task_id": task_id, "updates": {"status": "completed", "completed_at_sim": self.current_time}})
        self._emit({"type": "UPDATE_AGV_TASK_SNAPSHOT", "agv_id": agv.id, "task_snapshot": None})
        self._clear_assignment(agv.id, clear_paths=True)

    def _schedule_idle_charging(self, agvs):
        assigned = set(self.agv_assignments)
        for agv_id, agv in agvs.items():
            if agv_id in assigned or getattr(agv, "status", "idle") != "idle":
                continue
            node = self._current_node(agv)
            charger = self.battery.should_charge_when_idle(agv, node)
            if charger and charger != node and self.agv_travel_status.get(agv_id, {}).get("status") not in {"planning", "moving", "pre-planning", "reached"}:
                self.agv_travel_status[agv_id] = {"status": "pre-planning"}
                self.move_request_queue.put({"agv_id": agv_id, "target_node": charger, "task_id": "charge", "phase": "charge"})

    def _schedule_idle_parking(self, agvs, tasks):
        if not self.enable_idle_parking:
            return
        if len(self.graph.nodes) <= 40:
            return
        occupied = {}
        for agv_id, agv in agvs.items():
            node = self._current_node(agv)
            if node:
                occupied[node] = agv_id
        protected = set()
        for task in tasks:
            if task.get("status") in {"completed", "failed", "cancelled"}:
                continue
            if task.get("start_vertex"):
                protected.add(task.get("start_vertex"))
            protected.update(self._end_vertices(task))

        parked_this_cycle = 0
        max_parks = 2 if len(self.graph.nodes) > 40 else len(agvs)
        for agv_id, agv in agvs.items():
            if parked_this_cycle >= max_parks:
                return
            if agv_id in self.agv_assignments or getattr(agv, "status", "idle") != "idle":
                continue
            travel_state = self.agv_travel_status.get(agv_id, {}).get("status")
            if travel_state in {"planning", "moving", "pre-planning"}:
                continue
            node = self._current_node(agv)
            if not node:
                continue
            blocks_protected_target = node in protected
            if len(self.graph.nodes) > 40:
                if not self.traffic.is_blocking_node(node) and not blocks_protected_target:
                    continue
            elif len(self.graph.neighbors(node)) <= 1 and not blocks_protected_target:
                continue
            candidates = []
            fallback_candidates = []
            for leaf_id in self.graph.nodes:
                if len(self.graph.nodes) > 40:
                    if not self.traffic.is_buffer_node(leaf_id) or not self.traffic.can_accept_buffer(leaf_id):
                        continue
                elif len(self.graph.neighbors(leaf_id)) > 1:
                    continue
                if leaf_id in occupied or leaf_id == node:
                    continue
                cost = self.graph.distance(node, leaf_id)
                if cost == float("inf"):
                    continue
                if leaf_id in protected:
                    fallback_candidates.append((cost, leaf_id))
                else:
                    candidates.append((cost, leaf_id))
            if not candidates:
                candidates = fallback_candidates
            if not candidates:
                continue
            candidates.sort()
            target = candidates[0][1]
            self.agv_travel_status[agv_id] = {"status": "pre-planning"}
            self.move_request_queue.put({"agv_id": agv_id, "target_node": target, "task_id": "park", "phase": "park"})
            self.log(f"parking idle {getattr(agv, 'name', agv_id)} from {node} to {target} candidates={candidates[:5]}")
            parked_this_cycle += 1

    def _clear_assignment(self, agv_id, clear_paths=True):
        self.agv_assignments.pop(agv_id, None)
        self._emit({"type": "UPDATE_AGV_STATUS", "agv_id": agv_id, "status": "idle", "clear_paths": clear_paths})

    def _arrival_phase(self, task, travel_status) -> Optional[str]:
        target = travel_status.get("target_node")
        if target and target == task.get("start_vertex"):
            return "pickup"
        if target and target in self._end_vertices(task):
            return "dropoff"
        status = task.get("status")
        if status == "moving_to_pickup":
            return "pickup"
        if status == "moving_to_dropoff":
            return "dropoff"
        return None

    def _current_end_index(self, task, travel_status) -> int:
        target = travel_status.get("target_node")
        ends = self._end_vertices(task)
        if target in ends:
            return ends.index(target)
        try:
            return int(task.get("current_end_index", 0))
        except (TypeError, ValueError):
            return 0

    def _end_vertices(self, task) -> List[str]:
        ends = task.get("end_vertices")
        if isinstance(ends, list) and ends:
            return [v for v in ends if v]
        end = task.get("end_vertex")
        return [end] if end else []

    def _current_node(self, agv) -> Optional[str]:
        last_node = getattr(agv, "last_node_id", None)
        if last_node and self.graph.has_node(last_node):
            return last_node
        return self.graph.nearest_node(getattr(agv, "position", None))

    def _find_task(self, tasks, task_id):
        return next((t for t in tasks if t.get("id") == task_id), None)

    def _deadline_seconds(self, task) -> float:
        value = task.get("deadline")
        if not value:
            return float("inf")
        if isinstance(value, (int, float)):
            return float(value)
        try:
            parts = str(value).split(":")
            if len(parts) == 2:
                return int(parts[0]) * 60 + int(parts[1])
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        except Exception:
            return float("inf")
        return float("inf")

    def _log_submissions(self, tasks):
        for task in tasks:
            task_id = task.get("id")
            if task_id and task.get("status") == "submitted" and task_id not in self.seen_submitted_tasks:
                self.seen_submitted_tasks.add(task_id)
                self.log(f"received task {task.get('name') or task_id}")

    def _emit(self, command):
        with self.commands_lock:
            self.generated_commands.append(command)
