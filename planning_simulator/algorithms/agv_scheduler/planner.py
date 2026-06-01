import heapq
import queue
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .config import SchedulerConfig
from .deadlock import DeadlockDetector
from .graph_adapter import GraphAdapter
from .models import RoutePlan, RouteStep
from .reservation_table import ReservationTable
from .traffic_manager import TrafficManager
from .vda_order import VDAOrderBuilder


class SmartPathPlanner(threading.Thread):
    """Rolling horizon path planner with conservative reservation checks."""

    def __init__(self, move_request_queue, agv_travel_status, log_cb=None, config: Optional[SchedulerConfig] = None):
        super().__init__(daemon=True)
        self.move_request_queue = move_request_queue
        self.agv_travel_status = agv_travel_status
        self.log_cb = log_cb
        self.config = config or SchedulerConfig()
        self.running = True
        self.paused = False
        self.graph = GraphAdapter(narrow_edge_width=self.config.narrow_edge_width)
        self.traffic = TrafficManager(self.graph)
        self.reservations = ReservationTable()
        self.deadlock = DeadlockDetector(self.config.deadlock_wait_threshold)
        self.order_builder = VDAOrderBuilder(self.graph, self.config.base_size, self.config.horizon_size)
        self.active_paths: Dict[str, Dict[str, Any]] = {}
        self.pending_delayed: List[Tuple[float, Dict[str, Any]]] = []
        self.generated_commands: List[Dict[str, Any]] = []
        self.commands_lock = threading.Lock()
        self.data_lock = threading.Lock()
        self.latest_agvs = {}
        self.wait_records: Dict[str, Dict[str, Any]] = {}
        self.in_batch_planning = False
        self.metrics = {
            "batch_triggers": 0,
            "batch_success": 0,
            "batch_failed": 0,
            "batch_sizes": [],
            "batch_failure_reasons": {},
            "hotspot_triggers": 0,
            "hotspot_success": 0,
            "hotspot_failed": 0,
            "hotspot_batches": [],
        }

    def update_data(self, agvs, graph):
        with self.data_lock:
            self.latest_agvs = agvs
            if graph is not self.graph.graph:
                self.graph.update(graph)
                self.traffic.update_graph(self.graph)
                self.order_builder.graph = self.graph

    def get_commands(self):
        with self.commands_lock:
            commands = self.generated_commands[:]
            self.generated_commands.clear()
            return commands

    def reset(self):
        self.active_paths.clear()
        self.pending_delayed.clear()
        self.reservations.clear()
        self.deadlock.reset()
        self.order_builder.reset()
        self.wait_records.clear()
        self.in_batch_planning = False
        self.metrics = {
            "batch_triggers": 0,
            "batch_success": 0,
            "batch_failed": 0,
            "batch_sizes": [],
            "batch_failure_reasons": {},
            "hotspot_triggers": 0,
            "hotspot_success": 0,
            "hotspot_failed": 0,
            "hotspot_batches": [],
        }
        with self.commands_lock:
            self.generated_commands.clear()

    def log(self, msg, level="INFO"):
        if self.log_cb:
            self.log_cb(f"[SmartPlanner] {msg}", level)

    def run(self):
        while self.running:
            if self.paused:
                time.sleep(0.5)
                continue
            try:
                self._process_delayed()
                self._process_requests()
                self._monitor_paths()
            except Exception as exc:
                self.log(f"planner cycle failed: {exc}", "ERROR")
                import traceback
                traceback.print_exc()
            time.sleep(self.config.planner_cycle_s)

    def _process_delayed(self):
        now = time.time()
        ready = [item for item in self.pending_delayed if item[0] <= now]
        self.pending_delayed = [item for item in self.pending_delayed if item[0] > now]
        for _, req in ready:
            self._handle_move_request(req)

    def _process_requests(self):
        requests = []
        while not self.move_request_queue.empty():
            try:
                requests.append(self.move_request_queue.get_nowait())
            except queue.Empty:
                break
        if not requests:
            return
        if len(self.graph.nodes) > 40 and len(requests) >= 4:
            self._handle_batch_requests(requests, reason="queue")
            return
        for req in requests:
            self._handle_move_request(req)

    def _handle_batch_requests(self, requests: List[Dict[str, Any]], reason: str = "queue") -> None:
        if self.in_batch_planning:
            for req in requests:
                self.pending_delayed.append((time.time() + 0.2, req))
            return
        self.in_batch_planning = True
        try:
            self._handle_batch_requests_inner(requests, reason)
        finally:
            self.in_batch_planning = False

    def _handle_batch_requests_inner(self, requests: List[Dict[str, Any]], reason: str = "queue") -> None:
        batch = requests[:20]
        rest = requests[20:]
        self.metrics["batch_triggers"] += 1
        self.metrics["batch_sizes"].append(len(batch))
        with self.data_lock:
            agvs = dict(self.latest_agvs)

        def score(req: Dict[str, Any]) -> Tuple[int, float, str]:
            phase = req.get("phase") or ""
            priority = {"urgent": 0, "high": 1, "medium": 2, "low": 3}.get(str(req.get("priority", "medium")).lower(), 2)
            agv = agvs.get(req.get("agv_id"))
            start = self._current_node(agv) if agv else None
            target = req.get("target_node")
            dist = self.graph.distance(start, target) if start and target else float("inf")
            task_bias = 0 if phase in {"dropoff", "pickup"} else 2
            return (priority + task_bias, dist, req.get("agv_id", ""))

        batch.sort(key=score)
        self.log(f"batch_planning trigger={reason} size={len(batch)} agvs={[req.get('agv_id') for req in batch]}")
        if len(self.graph.nodes) > 40:
            planned = self._local_whca_batch(batch, agvs, reason=reason)
            if planned:
                for req in rest:
                    self.pending_delayed.append((time.time() + 0.2, req))
                return
        success_before = self.metrics["batch_success"]
        failed_before = self.metrics["batch_failed"]
        for req in batch:
            before_status = dict(self.agv_travel_status.get(req.get("agv_id"), {}))
            self._handle_move_request(req)
            after = self.agv_travel_status.get(req.get("agv_id"), {})
            if after.get("status") in {"moving", "reached"}:
                self.metrics["batch_success"] += 1
            elif after.get("status") == "failed":
                self.metrics["batch_failed"] += 1
                reason_text = after.get("reason", "failed")
                self.metrics["batch_failure_reasons"][reason_text] = self.metrics["batch_failure_reasons"].get(reason_text, 0) + 1
            elif before_status != after:
                self.metrics["batch_failed"] += 1
                reason_text = after.get("reason", "deferred")
                self.metrics["batch_failure_reasons"][reason_text] = self.metrics["batch_failure_reasons"].get(reason_text, 0) + 1
        self.log(
            f"batch_planning result size={len(batch)} success={self.metrics['batch_success'] - success_before} "
            f"failed={self.metrics['batch_failed'] - failed_before} failures={self.metrics['batch_failure_reasons']}"
        )
        for req in rest:
            self.pending_delayed.append((time.time() + 0.2, req))

    def _local_whca_batch(self, requests: List[Dict[str, Any]], agvs: Dict[str, Any], reason: str = "queue") -> bool:
        context = self._hotspot_context_for_requests(requests, agvs)
        if not context:
            return False
        batch = [req for req in requests if agvs.get(req.get("agv_id")) and self.graph.has_node(req.get("target_node"))]
        if len(batch) < 4:
            return False
        batch = self._augment_hotspot_batch(batch, agvs, context)
        batch = batch[:20]
        window = min(40, max(20, self.config.planning_window + 8))
        before_score = context.score
        self.metrics["hotspot_triggers"] += 1
        self.log(
            f"hotspot_batch trigger={reason} zone={context.zone} type={context.zone_type} "
            f"size={len(batch)} window={window} nodes={context.nodes[:8]} entries={context.entry_nodes[:6]} buffers={context.buffer_nodes[:6]}"
        )
        attempts = [
            self._priority_order(batch, agvs, context, mode="task"),
            self._priority_order(batch, agvs, context, mode="wait"),
            self._priority_order(batch, agvs, context, mode="evacuate"),
        ]
        failures: List[str] = []
        snapshot = self.reservations.snapshot()
        old_window = self.config.planning_window
        old_order_state = dict(self.order_builder.order_state)
        old_active_subset = {req.get("agv_id"): dict(self.active_paths.get(req.get("agv_id"), {})) for req in batch if req.get("agv_id") in self.active_paths}
        try:
            self.config.planning_window = window
            for attempt_index, ordered in enumerate(attempts, start=1):
                self.reservations.restore(snapshot)
                plans: List[Tuple[Dict[str, Any], Any, str, RoutePlan, List[str]]] = []
                failed_reason = None
                for req in ordered:
                    agv_id = req.get("agv_id")
                    agv = agvs.get(agv_id)
                    start = self._current_node(agv) if agv else None
                    target = req.get("target_node")
                    if not agv or not start or not target:
                        failed_reason = "missing agv/start/target"
                        break
                    self.reservations.clear_agv(agv_id)
                    timed = self._reservation_astar(agv_id, start, target)
                    if not timed:
                        failed_reason = f"no window path {start}->{target}"
                        break
                    wait_idx = self._first_internal_wait(timed)
                    if wait_idx is not None:
                        if wait_idx <= 1:
                            failed_reason = "reserved start wait"
                            break
                        use_timed = timed[:wait_idx]
                    else:
                        use_timed = timed
                    nodes = self._remove_waits([step.node_id for step in use_timed])
                    if len(nodes) < 2:
                        failed_reason = "no executable segment"
                        break
                    edges = self._nodes_to_edges(nodes)
                    if edges is None:
                        failed_reason = "edge conversion failed"
                        break
                    plan = RoutePlan(
                        agv_id=agv_id,
                        target_node=nodes[-1],
                        nodes=nodes,
                        edges=edges,
                        timed_nodes=use_timed,
                        task_id=req.get("task_id"),
                        phase=req.get("phase"),
                    )
                    safety_buffer = 1
                    self.reservations.reserve_path(agv_id, [step.node_id for step in use_timed], self.graph, safety_buffer=safety_buffer)
                    plans.append((req, agv, target, plan, [step.node_id for step in use_timed]))
                if failed_reason:
                    failures.append(f"attempt{attempt_index}:{failed_reason}")
                    continue
                for req, agv, final_target, plan, timed_nodes in plans:
                    agv_id = req["agv_id"]
                    self.deadlock.mark_moving(agv_id)
                    self.wait_records.pop(agv_id, None)
                    self.active_paths[agv_id] = {
                        "full_path": plan.edges,
                        "target_node": plan.target_node,
                        "final_target_node": final_target if plan.target_node != final_target else None,
                        "original_req": dict(req),
                        "task_id": req.get("task_id"),
                        "phase": req.get("phase"),
                        "issued_time": time.time(),
                        "start_node": self._current_node(agv),
                    }
                    self.order_builder.order_state.pop(agv_id, None)
                    order = self.order_builder.build_initial(agv, plan.edges, plan.target_node)
                    if not order:
                        failures.append("order build failed")
                        raise RuntimeError("order build failed")
                    self._send_order(agv_id, order)
                    self.agv_travel_status[agv_id] = {"status": "moving", "target_node": final_target}
                self.metrics["batch_success"] += len(plans)
                self.metrics["hotspot_success"] += 1
                after_score = max(0.0, before_score - 0.2 * len(plans))
                self.metrics["hotspot_batches"].append({
                    "zone": context.zone,
                    "size": len(plans),
                    "window": window,
                    "success": True,
                    "reason": reason,
                    "before_score": before_score,
                    "after_score_est": round(after_score, 2),
                    "waiting": context.waiting,
                    "targets": context.targets,
                })
                self.log(f"hotspot_batch result zone={context.zone} success size={len(plans)} before_score={before_score:.2f} after_score_est={after_score:.2f}")
                return True
            self.reservations.restore(snapshot)
            self.order_builder.order_state = old_order_state
            for agv_id, info in old_active_subset.items():
                self.active_paths[agv_id] = info
            self.metrics["batch_failed"] += len(batch)
            self.metrics["hotspot_failed"] += 1
            reason_text = ";".join(failures[-3:]) or "unknown"
            self.metrics["batch_failure_reasons"][reason_text] = self.metrics["batch_failure_reasons"].get(reason_text, 0) + 1
            self.metrics["hotspot_batches"].append({
                "zone": context.zone,
                "size": len(batch),
                "window": window,
                "success": False,
                "reason": reason,
                "failure": reason_text,
                "before_score": before_score,
                "waiting": context.waiting,
                "targets": context.targets,
            })
            self.log(f"hotspot_batch result zone={context.zone} failed reasons={failures}", "WARN")
            return False
        except Exception as exc:
            self.reservations.restore(snapshot)
            self.order_builder.order_state = old_order_state
            self.metrics["hotspot_failed"] += 1
            self.metrics["batch_failure_reasons"][str(exc)] = self.metrics["batch_failure_reasons"].get(str(exc), 0) + 1
            return False
        finally:
            self.config.planning_window = old_window

    def _hotspot_context_for_requests(self, requests: List[Dict[str, Any]], agvs: Dict[str, Any]):
        self.traffic.active_counts.clear()
        self.traffic.wait_counts.clear()
        self.traffic.target_counts.clear()
        for agv_id, agv in agvs.items():
            node = self._current_node(agv)
            zone = self.traffic.zone_for_node(node)
            if zone and getattr(agv, "status", "") == "working":
                self.traffic.active_counts[zone] += 1
        for waiter, rec in self.wait_records.items():
            node = self._current_node(agvs.get(waiter)) if agvs.get(waiter) else None
            zone = self.traffic.zone_for_node(node)
            if zone:
                self.traffic.wait_counts[zone] += 1
            target_zone = self.traffic.zone_for_node(rec.get("target"))
            if target_zone:
                self.traffic.target_counts[target_zone] += 1
        for req in requests:
            agv = agvs.get(req.get("agv_id"))
            start = self._current_node(agv) if agv else None
            route_nodes = self.traffic.path_nodes(self.graph, start, req.get("target_node"))
            for zone in dict.fromkeys(self.traffic.zone_for_node(node) for node in route_nodes if self.traffic.zone_for_node(node)):
                self.traffic.target_counts[zone] += 1
        hotspots = self.traffic.hotspots(min_score=2.0)
        if not hotspots:
            return None
        return hotspots[0]

    def _priority_order(self, requests: List[Dict[str, Any]], agvs: Dict[str, Any], context, mode: str) -> List[Dict[str, Any]]:
        now = time.time()

        def key(req: Dict[str, Any]):
            agv_id = req.get("agv_id")
            agv = agvs.get(agv_id)
            phase = req.get("phase") or ""
            priority = {"urgent": 0, "high": 1, "medium": 2, "low": 3}.get(str(req.get("priority", "medium")).lower(), 2)
            wait_age = now - self.wait_records.get(agv_id, {}).get("since", now)
            start = self._current_node(agv) if agv else None
            target = req.get("target_node")
            dist = self.graph.distance(start, target) if start and target else 9999.0
            in_hotspot = 0 if start in set(context.entry_nodes + context.exit_nodes + context.nodes) else 1
            loaded_bias = 0 if phase == "dropoff" else 1
            if mode == "wait":
                return (-wait_age, loaded_bias, priority, dist)
            if mode == "evacuate":
                return (in_hotspot, loaded_bias, priority, dist)
            return (loaded_bias, priority, -wait_age, dist)

        return sorted(requests, key=key)

    def _augment_hotspot_batch(self, requests: List[Dict[str, Any]], agvs: Dict[str, Any], context) -> List[Dict[str, Any]]:
        seen = {req.get("agv_id") for req in requests}
        augmented = list(requests)
        hotspot_nodes = set(context.nodes) | set(context.entry_nodes) | set(context.exit_nodes)
        hotspot_zone = context.zone

        for agv_id, rec in list(self.wait_records.items()):
            if agv_id in seen or agv_id not in agvs:
                continue
            target = rec.get("target")
            node = self._current_node(agvs[agv_id])
            if self.traffic.zone_for_node(target) == hotspot_zone or node in hotspot_nodes:
                augmented.append({"agv_id": agv_id, "target_node": target, "task_id": "retry", "phase": "retry"})
                seen.add(agv_id)
            if len(augmented) >= 20:
                return augmented

        buffer_nodes = [node for node in context.buffer_nodes if node not in self._occupied_nodes()]
        for agv_id, agv in agvs.items():
            if agv_id in seen or len(augmented) >= 20:
                break
            if getattr(agv, "status", "") != "idle":
                continue
            node = self._current_node(agv)
            if node not in hotspot_nodes:
                continue
            target = self._nearest_buffer(node, buffer_nodes)
            if target:
                augmented.append({"agv_id": agv_id, "target_node": target, "task_id": "park", "phase": "park", "priority": "low"})
                seen.add(agv_id)

        # Vehicles that have reached a base request point can be safely given a
        # fresh order without interrupting edge execution. Use this only to
        # reroute vehicles already targeting the hotspot.
        for agv_id, info in list(self.active_paths.items()):
            if agv_id in seen or len(augmented) >= 20:
                break
            agv = agvs.get(agv_id)
            if not agv or not getattr(agv, "newBaseRequest", False):
                continue
            target = info.get("final_target_node") or info.get("target_node")
            if self.traffic.zone_for_node(target) == hotspot_zone:
                req = dict(info.get("original_req") or {})
                req["agv_id"] = agv_id
                req["target_node"] = target
                augmented.append(req)
                seen.add(agv_id)
        return augmented

    def _nearest_buffer(self, start: Optional[str], buffers: List[str]) -> Optional[str]:
        if not start:
            return None
        best = None
        best_cost = float("inf")
        for node in buffers[:20]:
            cost = self.graph.distance(start, node)
            if cost < best_cost:
                best_cost = cost
                best = node
        return best

    def _handle_move_request(self, req):
        agv_id = req["agv_id"]
        target_node = req["target_node"]
        self.agv_travel_status[agv_id] = {"status": "planning", "target_node": target_node}
        with self.data_lock:
            agv = self.latest_agvs.get(agv_id)
        if not agv or not self.graph.has_node(target_node):
            self.agv_travel_status[agv_id] = {"status": "failed", "reason": "missing agv or target", "target_node": target_node}
            return

        start_node = self._current_node(agv)
        if not start_node:
            self.agv_travel_status[agv_id] = {"status": "failed", "reason": "no start node", "target_node": target_node}
            return

        if start_node == target_node:
            self.agv_travel_status[agv_id] = {"status": "reached", "target_node": target_node}
            return

        route_target = self._temporary_buffer_target(agv_id, start_node, target_node)
        first_blocker = None if req.get("force") else self._first_step_blocker(agv_id, start_node, route_target)
        if first_blocker:
            self.pending_delayed.append((time.time() + 0.5, req))
            self.deadlock.mark_waiting(agv_id, time.time())
            self.wait_records[agv_id] = {
                "blocker": first_blocker,
                "resource": ("first_step", start_node, route_target),
                "target": target_node,
                "since": time.time(),
            }
            self.log(f"waiting_graph edge {agv_id}->{first_blocker} resource=first_step {start_node}->{route_target}")
            self.agv_travel_status[agv_id] = {"status": "planning", "target_node": target_node, "reason": f"first step blocked by {first_blocker}"}
            self._resolve_wait_graph()
            return
        plan = self._plan_route(agv_id, start_node, route_target, req, ignore_reservations=bool(req.get("force")))
        if not plan:
            if route_target != target_node:
                self.pending_delayed.append((time.time() + 0.5, req))
                self.agv_travel_status[agv_id] = {"status": "planning", "target_node": target_node, "reason": "waiting for buffer"}
                return
            self.agv_travel_status[agv_id] = {"status": "failed", "reason": f"no path {start_node}->{target_node}", "target_node": target_node}
            return

        if not plan.edges and plan.target_node == start_node and target_node != start_node:
            self.pending_delayed.append((time.time() + 0.5, req))
            self.deadlock.mark_waiting(agv_id, time.time())
            self.wait_records.setdefault(agv_id, {"blocker": None, "resource": ("reservation", start_node, target_node), "target": target_node, "since": time.time()})
            self._resolve_wait_graph()
            self.agv_travel_status[agv_id] = {"status": "planning", "target_node": target_node, "reason": "reserved start wait"}
            return

        if plan.timed_nodes and plan.timed_nodes[0].t > 0:
            wait_s = min(3.0, 0.2 * plan.timed_nodes[0].t)
            self.pending_delayed.append((time.time() + wait_s, req))
            self.deadlock.mark_waiting(agv_id, time.time())
            self.wait_records.setdefault(agv_id, {"blocker": None, "resource": ("timed_wait", start_node, target_node), "target": target_node, "since": time.time()})
            self._resolve_wait_graph()
            return

        self.deadlock.mark_moving(agv_id)
        self.wait_records.pop(agv_id, None)
        active_target = plan.target_node
        final_target_override = target_node if route_target != target_node else None
        self.active_paths[agv_id] = {
            "full_path": plan.edges,
            "target_node": active_target,
            "final_target_node": final_target_override or (target_node if active_target != target_node else None),
            "original_req": dict(req),
            "task_id": req.get("task_id"),
            "phase": req.get("phase"),
            "issued_time": time.time(),
            "start_node": start_node,
        }
        timed_node_ids = [step.node_id for step in plan.timed_nodes] or self.graph.path_to_nodes(start_node, plan.edges)
        safety_buffer = 1 if len(self.graph.nodes) > 40 else 0
        self.reservations.reserve_path(agv_id, timed_node_ids[: self.config.planning_window + 1], self.graph, safety_buffer=safety_buffer)
        order = self.order_builder.build_initial(agv, plan.edges, active_target)
        if not order:
            self.agv_travel_status[agv_id] = {"status": "failed", "reason": "order build failed", "target_node": target_node}
            return
        self._send_order(agv.id, order)
        self.agv_travel_status[agv_id] = {"status": "moving", "target_node": target_node}

    def _temporary_buffer_target(self, agv_id: str, start_node: str, target_node: str) -> str:
        if len(self.graph.nodes) > 40:
            return target_node
        occupied = self._occupied_nodes(exclude_agv=agv_id)
        owner = occupied.get(target_node)
        if not owner:
            return target_node
        active_targets = {info.get("target_node") for info in self.active_paths.values()}
        active_targets.update(info.get("final_target_node") for info in self.active_paths.values())
        candidates = []
        for node_id in self.graph.nodes:
            degree = len(self.graph.neighbors(node_id))
            if degree > 1:
                continue
            if node_id in occupied or node_id in active_targets or node_id in {start_node, target_node}:
                continue
            path = self.graph.shortest_path(start_node, node_id)
            if path:
                candidates.append((len(path), self.graph.distance(start_node, node_id), node_id))
        if not candidates:
            return target_node
        candidates.sort()
        buffer_node = candidates[0][2]
        self.log(f"{agv_id} target {target_node} occupied by {owner}; using buffer {buffer_node}")
        return buffer_node

    def _first_step_blocker(self, agv_id: str, start_node: str, target_node: str) -> Optional[str]:
        if len(self.graph.nodes) > 40 or start_node == target_node:
            return None
        path = self.graph.shortest_path(start_node, target_node)
        if not path:
            return None
        first_target = path[0].get("target")
        return self._occupied_nodes(exclude_agv=agv_id).get(first_target)

    def _occupied_nodes(self, exclude_agv: Optional[str] = None) -> Dict[str, str]:
        occupied = {}
        with self.data_lock:
            agvs = dict(self.latest_agvs)
        for other_id, agv in agvs.items():
            if other_id == exclude_agv:
                continue
            node_id = getattr(agv, "last_node_id", None)
            if not node_id or not self.graph.has_node(node_id):
                node_id = self.graph.nearest_node(getattr(agv, "position", None))
            if node_id:
                occupied[node_id] = other_id
        return occupied

    def _plan_route(self, agv_id: str, start_node: str, target_node: str, req: Dict[str, Any], ignore_reservations: bool = False) -> Optional[RoutePlan]:
        timed_nodes = self._reservation_astar(agv_id, start_node, target_node, ignore_reservations=ignore_reservations)
        if timed_nodes:
            first_wait = self._first_internal_wait(timed_nodes)
            if first_wait is not None:
                if first_wait == 1:
                    return RoutePlan(agv_id=agv_id, target_node=start_node, nodes=[start_node], edges=[], timed_nodes=timed_nodes[:2], task_id=req.get("task_id"), phase=req.get("phase"))
                partial_nodes = [step.node_id for step in timed_nodes[:first_wait]]
                partial_nodes = self._remove_waits(partial_nodes)
                if len(partial_nodes) >= 2:
                    edges = self._nodes_to_edges(partial_nodes)
                    if edges is not None:
                        return RoutePlan(agv_id=agv_id, target_node=partial_nodes[-1], nodes=partial_nodes, edges=edges, timed_nodes=timed_nodes[:first_wait], task_id=req.get("task_id"), phase=req.get("phase"))

            compact_nodes = self._remove_waits([step.node_id for step in timed_nodes])
            edges = self._nodes_to_edges(compact_nodes)
            if edges is not None:
                return RoutePlan(agv_id=agv_id, target_node=target_node, nodes=compact_nodes, edges=edges, timed_nodes=timed_nodes, task_id=req.get("task_id"), phase=req.get("phase"))

        edges = self.graph.shortest_path(start_node, target_node)
        if edges is None:
            return None
        nodes = self.graph.path_to_nodes(start_node, edges)
        return RoutePlan(agv_id=agv_id, target_node=target_node, nodes=nodes, edges=edges, task_id=req.get("task_id"), phase=req.get("phase"))

    def _reservation_astar(self, agv_id: str, start: str, goal: str, ignore_reservations: bool = False) -> Optional[List[RouteStep]]:
        horizon = self.config.planning_window
        frontier: List[Tuple[float, int, str]] = [(self.graph.euclidean(start, goal), 0, start)]
        came_from: Dict[Tuple[str, int], Optional[Tuple[str, int]]] = {(start, 0): None}
        cost_so_far = {(start, 0): 0.0}
        best_goal: Optional[Tuple[str, int]] = None

        while frontier:
            _, t, node = heapq.heappop(frontier)
            state = (node, t)
            if node == goal:
                best_goal = state
                break
            if t >= horizon:
                continue

            candidates = list(self.graph.neighbors(node))
            candidates.append({"to": node, "cost": 0.5, "id": f"wait:{node}", "source": node, "target": node})
            for edge in candidates:
                nxt = edge["to"]
                nt = t + 1
                if not ignore_reservations and not self.reservations.can_move(agv_id, node, nxt, nt, self.graph):
                    continue
                next_state = (nxt, nt)
                move_cost = float(edge.get("cost", 1.0) or 1.0)
                if nxt == node:
                    move_cost = 0.5
                new_cost = cost_so_far[state] + move_cost + self._congestion_penalty(node, nxt, nt)
                if next_state not in cost_so_far or new_cost < cost_so_far[next_state]:
                    cost_so_far[next_state] = new_cost
                    priority = new_cost + self.graph.euclidean(nxt, goal)
                    heapq.heappush(frontier, (priority, nt, nxt))
                    came_from[next_state] = state

        if best_goal is None:
            return None
        path: List[RouteStep] = []
        cur = best_goal
        while cur is not None:
            node, t = cur
            path.append(RouteStep(node, t))
            cur = came_from[cur]
        path.reverse()
        return path

    def _congestion_penalty(self, source: str, target: str, t: int) -> float:
        resource = self.graph.resource_for_move(source, target)
        if resource[0] in {"narrow", "elevator"}:
            return 2.0
        return 0.0

    def _remove_waits(self, nodes: List[str]) -> List[str]:
        compact: List[str] = []
        for node in nodes:
            if not compact or compact[-1] != node:
                compact.append(node)
        return compact

    def _first_internal_wait(self, timed_nodes: List[RouteStep]) -> Optional[int]:
        for idx in range(1, len(timed_nodes)):
            if timed_nodes[idx].node_id == timed_nodes[idx - 1].node_id:
                return idx
        return None

    def _nodes_to_edges(self, nodes: List[str]) -> Optional[List[Dict[str, Any]]]:
        edges: List[Dict[str, Any]] = []
        for source, target in zip(nodes, nodes[1:]):
            edge = self.graph.edge(source, target)
            if not edge:
                return None
            rich = dict(edge)
            rich["source"] = source
            rich["target"] = target
            edges.append(rich)
        return edges

    def _monitor_paths(self):
        with self.data_lock:
            agvs = dict(self.latest_agvs)
        for agv_id in list(self.active_paths.keys()):
            agv = agvs.get(agv_id)
            if not agv:
                self.active_paths.pop(agv_id, None)
                self.reservations.clear_agv(agv_id)
                continue
            info = self.active_paths[agv_id]
            self._maybe_extend_order(agv, info)
            if self._has_arrived(agv, info):
                target = info["target_node"]
                self.active_paths.pop(agv_id, None)
                self.reservations.clear_agv(agv_id)
                self.order_builder.order_state.pop(agv_id, None)
                final_target = info.get("final_target_node")
                if final_target:
                    req = dict(info.get("original_req") or {})
                    req["target_node"] = final_target
                    self.pending_delayed.append((time.time() + 0.05, req))
                    self.agv_travel_status[agv_id] = {"status": "planning", "target_node": final_target}
                    self.log(f"{getattr(agv, 'name', agv_id)} reached wait point {target}, replanning to {final_target}")
                    continue
                if info.get("task_id") in {"park", "charge"}:
                    self._emit_status_idle(agv_id)
                self.agv_travel_status[agv_id] = {"status": "reached", "target_node": target}
                self.log(f"{getattr(agv, 'name', agv_id)} reached {target}")
        self._resolve_wait_graph()

    def _maybe_extend_order(self, agv, info: Dict[str, Any]) -> None:
        full_path = info["full_path"]
        if self.order_builder.issued_count(agv.id) >= len(full_path):
            return
        if self.order_builder.order_id(agv.id) != getattr(agv, "orderId", None):
            return
        released_edges = [e for e in getattr(agv, "edgeStates", []) if e.get("released")]
        if getattr(agv, "newBaseRequest", False):
            order = self.order_builder.build_update(agv, full_path, first_issue=False)
            if order:
                self._send_order(agv.id, order)

    def _has_arrived(self, agv, info: Dict[str, Any]) -> bool:
        if self.order_builder.issued_count(agv.id) < len(info["full_path"]):
            return False
        if time.time() - info.get("issued_time", 0.0) < 0.1:
            return False
        if self.order_builder.order_id(agv.id) and getattr(agv, "orderId", None) != self.order_builder.order_id(agv.id):
            return False
        if not getattr(agv, "newBaseRequest", False):
            return False
        if [e for e in getattr(agv, "edgeStates", []) if e.get("released")]:
            return False
        target = info["target_node"]
        if getattr(agv, "last_node_id", None) == target:
            return True
        nearest = self.graph.nearest_node(getattr(agv, "position", None))
        if nearest == target:
            return True
        node = self.graph.get_node(target)
        pos = getattr(agv, "position", None)
        if node and pos:
            dx = pos.get("x", 0.0) - node.get("x", 0.0)
            dy = pos.get("y", 0.0) - node.get("y", 0.0)
            return dx * dx + dy * dy < 0.04
        return False

    def _send_order(self, agv_id: str, order: Dict[str, Any]) -> None:
        with self.commands_lock:
            self.generated_commands.append({"type": "SEND_ORDER", "agv_id": agv_id, "order": order})

    def _resolve_wait_graph(self) -> None:
        if len(self.graph.nodes) <= 40:
            return
        now = time.time()
        waits_for = {waiter: rec.get("blocker") for waiter, rec in self.wait_records.items() if rec.get("blocker")}
        if waits_for:
            self.log(f"waiting_graph {waits_for}")
        cycle = self.deadlock.find_cycle(waits_for) if waits_for else []
        stale = [agv_id for agv_id, rec in self.wait_records.items() if now - rec.get("since", now) >= 2.0]
        if len(stale) >= 8 and not self.in_batch_planning:
            related = []
            for agv_id in stale[:8]:
                rec = self.wait_records.get(agv_id, {})
                if rec.get("blocker") is None:
                    continue
                target = rec.get("target")
                if target:
                    related.append({"agv_id": agv_id, "target_node": target, "task_id": "retry", "phase": "retry"})
            if related:
                self._handle_batch_requests(related, reason="wait_graph")
                return
        candidates = list(cycle or stale)
        for waiter in candidates:
            blocker = self.wait_records.get(waiter, {}).get("blocker")
            if not blocker:
                continue
            if self._force_blocker_to_buffer(blocker, waiter):
                self.wait_records.pop(waiter, None)
                break

    def _force_blocker_to_buffer(self, blocker_id: str, waiter_id: str) -> bool:
        with self.data_lock:
            agvs = dict(self.latest_agvs)
        blocker = agvs.get(blocker_id)
        if not blocker:
            return False
        blocker_task = getattr(blocker, "current_task", None)
        blocker_status = getattr(blocker, "status", "")
        if blocker_id in self.active_paths and self.active_paths[blocker_id].get("task_id") not in {"park", "charge"}:
            return False
        if blocker_task and blocker_status == "working":
            return False
        start = self._current_node(blocker)
        if not start:
            return False
        candidates = self._buffer_candidates(start, exclude_agv=blocker_id)
        self.log(f"blocker={blocker_id} waiter={waiter_id} buffer_candidates={candidates[:6]}")
        for _, node_id in candidates:
            req = {"agv_id": blocker_id, "target_node": node_id, "task_id": "park", "phase": "park", "force": True}
            plan = self._plan_route(blocker_id, start, node_id, req, ignore_reservations=True)
            if not plan or not plan.edges:
                continue
            self.log(f"selected_yield blocker={blocker_id} waiter={waiter_id} buffer={node_id} window={[step.t for step in plan.timed_nodes] if plan.timed_nodes else 'direct'}")
            self.reservations.clear_agv(blocker_id)
            self.active_paths.pop(blocker_id, None)
            self.order_builder.order_state.pop(blocker_id, None)
            self._handle_move_request(req)
            return True
        self.log(f"yield_failed blocker={blocker_id} waiter={waiter_id} reason=no feasible buffer", "WARN")
        return False

    def _buffer_candidates(self, start: str, exclude_agv: Optional[str] = None) -> List[Tuple[float, str]]:
        occupied = self._occupied_nodes(exclude_agv=exclude_agv)
        active_nodes = set()
        for info in self.active_paths.values():
            active_nodes.add(info.get("target_node"))
            active_nodes.add(info.get("final_target_node"))
            for edge in info.get("full_path", []):
                active_nodes.add(edge.get("source"))
                active_nodes.add(edge.get("target"))
        candidates = []
        fallback = []
        for node_id in self.graph.nodes:
            if node_id == start or node_id in occupied:
                continue
            degree = len(self.graph.neighbors(node_id))
            if degree > 1:
                continue
            path = self.graph.shortest_path(start, node_id)
            if not path:
                continue
            first = path[0].get("target")
            if first in occupied:
                continue
            score = self.graph.distance(start, node_id)
            item = (score, node_id)
            if node_id in active_nodes:
                fallback.append(item)
            else:
                candidates.append(item)
        return sorted(candidates or fallback)

    def _emit_status_idle(self, agv_id: str) -> None:
        with self.commands_lock:
            self.generated_commands.append({"type": "UPDATE_AGV_STATUS", "agv_id": agv_id, "status": "idle", "clear_paths": True})

    def _current_node(self, agv) -> Optional[str]:
        last_node = getattr(agv, "last_node_id", None)
        if last_node and self.graph.has_node(last_node):
            return last_node
        node_states = getattr(agv, "nodeStates", []) or []
        if node_states:
            for node in node_states:
                if node.get("released"):
                    node_id = node.get("nodeId")
                    if node_id and self.graph.has_node(node_id):
                        return node_id
        return self.graph.nearest_node(getattr(agv, "position", None))
