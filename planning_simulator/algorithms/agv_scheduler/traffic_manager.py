import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple


@dataclass
class TrafficDecision:
    allowed: bool
    score: float
    reasons: List[str] = field(default_factory=list)
    zones: List[str] = field(default_factory=list)


@dataclass
class HotspotContext:
    zone: str
    zone_type: str
    capacity: int
    active: int
    waiting: int
    targets: int
    score: float
    nodes: List[str] = field(default_factory=list)
    entry_nodes: List[str] = field(default_factory=list)
    exit_nodes: List[str] = field(default_factory=list)
    buffer_nodes: List[str] = field(default_factory=list)


class TrafficManager:
    """Region-level traffic accounting and admission control.

    The simulator maps do not provide semantic areas, so regions are inferred
    from node degree, edge resources, chargers, and a coarse spatial grid. This
    keeps the policy self-contained under algorithms/ while still giving the
    dispatcher a system-level view beyond single-route distance.
    """

    def __init__(self, graph=None, cell_size: float = 8.0):
        self.graph = graph
        self.cell_size = cell_size
        self.node_zone: Dict[str, str] = {}
        self.zone_type: Dict[str, str] = {}
        self.zone_nodes: Dict[str, List[str]] = defaultdict(list)
        self.zone_capacity: Dict[str, int] = {}
        self.active_counts: Counter = Counter()
        self.wait_counts: Counter = Counter()
        self.target_counts: Counter = Counter()
        self.future_counts: Counter = Counter()
        self.limited_reasons: Counter = Counter()
        self.last_summary: Dict[str, Any] = {}
        if graph is not None:
            self.update_graph(graph)

    def update_graph(self, graph) -> None:
        self.graph = graph
        self.node_zone.clear()
        self.zone_type.clear()
        self.zone_nodes.clear()
        self.zone_capacity.clear()
        if not graph or not getattr(graph, "nodes", None):
            return
        for node_id, node in graph.nodes.items():
            zone_type = self._classify_node(node_id)
            zone_id = self._zone_id(node_id, node, zone_type)
            self.node_zone[node_id] = zone_id
            self.zone_type[zone_id] = zone_type
            self.zone_nodes[zone_id].append(node_id)
        for zone_id, nodes in self.zone_nodes.items():
            self.zone_capacity[zone_id] = self._capacity_for(self.zone_type.get(zone_id, "main_corridor"), len(nodes))

    def update_snapshot(self, agvs: Dict[str, Any], tasks: Iterable[Dict[str, Any]], assignments: Dict[str, str], travel_status: Dict[str, Dict[str, Any]]) -> None:
        self.active_counts = Counter()
        self.wait_counts = Counter()
        self.target_counts = Counter()
        self.future_counts = Counter()
        for agv_id, agv in agvs.items():
            node = self._current_node(agv)
            zone = self.zone_for_node(node)
            if zone:
                status = getattr(agv, "status", "idle")
                if status == "working" or agv_id in assignments:
                    self.active_counts[zone] += 1
                else:
                    self.future_counts[zone] += 0
            state = travel_status.get(agv_id, {})
            target = state.get("target_node")
            target_zone = self.zone_for_node(target)
            if target_zone and state.get("status") in {"planning", "pre-planning", "moving"}:
                self.target_counts[target_zone] += 1
            if state.get("reason") or state.get("status") == "planning":
                if zone:
                    self.wait_counts[zone] += 1
        for task in tasks:
            if task.get("status") in {"submitted", "assigned", "moving_to_pickup", "moving_to_dropoff"}:
                for node in [task.get("start_vertex"), task.get("end_vertex")]:
                    zone = self.zone_for_node(node)
                    if zone:
                        self.target_counts[zone] += 1
        self.last_summary = self.summary(top_n=12)

    def route_decision(self, nodes: List[str], task: Optional[Dict[str, Any]] = None) -> TrafficDecision:
        zones = [self.zone_for_node(node) for node in nodes if self.zone_for_node(node)]
        if not zones:
            return TrafficDecision(True, 0.0, [], [])
        unique_zones = list(dict.fromkeys(zones))
        score = 0.0
        reasons: List[str] = []
        blocked = False
        for zone in unique_zones:
            cap = max(1, self.zone_capacity.get(zone, 3))
            load = self.active_counts[zone] + 0.6 * self.target_counts[zone] + 0.8 * self.wait_counts[zone]
            ztype = self.zone_type.get(zone, "main_corridor")
            ratio = load / cap
            if ztype in {"narrow_resource", "intersection"}:
                score += ratio * 12.0
            elif ztype in {"pickup_hotspot", "dropoff_hotspot"}:
                score += ratio * 9.0
            else:
                score += ratio * 6.0
            if load >= cap + 8 and ztype in {"narrow_resource", "intersection", "dropoff_hotspot", "pickup_hotspot"}:
                blocked = True
                reason = f"{ztype}:{zone} load={load:.1f}/cap={cap}"
                reasons.append(reason)
                self.limited_reasons[reason] += 1
        if len(unique_zones) > 16:
            score += 4.0
        return TrafficDecision(not blocked, score, reasons, unique_zones)

    def path_nodes(self, graph, *points: Optional[str]) -> List[str]:
        nodes: List[str] = []
        clean = [p for p in points if p]
        for start, goal in zip(clean, clean[1:]):
            path = graph.shortest_path(start, goal)
            if path is None:
                continue
            if not nodes:
                nodes.append(start)
            for edge in path:
                target = edge.get("target") or edge.get("to")
                if target:
                    nodes.append(target)
        return nodes

    def zone_for_node(self, node_id: Optional[str]) -> Optional[str]:
        if not node_id:
            return None
        return self.node_zone.get(node_id)

    def is_buffer_node(self, node_id: str) -> bool:
        zone = self.zone_for_node(node_id)
        return bool(zone and self.zone_type.get(zone) in {"buffer_parking", "charger"})

    def is_blocking_node(self, node_id: Optional[str]) -> bool:
        zone = self.zone_for_node(node_id)
        return bool(zone and self.zone_type.get(zone) in {"main_corridor", "narrow_resource", "intersection"})

    def can_accept_buffer(self, node_id: str) -> bool:
        zone = self.zone_for_node(node_id)
        if not zone:
            return False
        cap = max(1, self.zone_capacity.get(zone, 1))
        return self.active_counts[zone] + self.target_counts[zone] < cap

    def summary(self, top_n: int = 10) -> Dict[str, Any]:
        rows = []
        all_zones = set(self.zone_type) | set(self.active_counts) | set(self.wait_counts) | set(self.target_counts)
        for zone in all_zones:
            cap = self.zone_capacity.get(zone, 1)
            active = self.active_counts[zone]
            waiting = self.wait_counts[zone]
            targets = self.target_counts[zone]
            score = (active + waiting + 0.6 * targets) / max(1, cap)
            if active or waiting or targets:
                rows.append({
                    "zone": zone,
                    "type": self.zone_type.get(zone, "unknown"),
                    "capacity": cap,
                    "active": active,
                    "waiting": waiting,
                    "targets": targets,
                    "score": round(score, 2),
                })
        rows.sort(key=lambda item: item["score"], reverse=True)
        return {
            "zone_count": len(self.zone_type),
            "top_congested": rows[:top_n],
            "limited_reasons": dict(self.limited_reasons.most_common(12)),
        }

    def hotspots(self, min_score: float = 2.5) -> List[HotspotContext]:
        contexts: List[HotspotContext] = []
        for row in self.summary(top_n=32).get("top_congested", []):
            if row.get("type") not in {"narrow_resource", "intersection", "main_corridor"}:
                continue
            cap = max(1, int(row.get("capacity", 1)))
            waiting = int(row.get("waiting", 0))
            targets = int(row.get("targets", 0))
            score = float(row.get("score", 0.0))
            if targets <= cap * 2 and score < min_score:
                continue
            zone = row["zone"]
            contexts.append(self.hotspot_context(zone, row=row))
        return contexts

    def hotspot_context(self, zone: str, row: Optional[Dict[str, Any]] = None) -> HotspotContext:
        nodes = list(self.zone_nodes.get(zone, []))
        node_set = set(nodes)
        entries = set()
        exits = set()
        buffers = []
        if self.graph:
            for node_id in nodes:
                for edge in self.graph.neighbors(node_id):
                    nxt = edge.get("to")
                    if nxt and nxt not in node_set:
                        exits.add(node_id)
                        entries.add(nxt)
            for node_id in self.graph.nodes:
                if not self.is_buffer_node(node_id):
                    continue
                if self.zone_for_node(node_id) in {zone}:
                    continue
                if any(self.graph.euclidean(node_id, ref) <= 12.0 for ref in nodes[:8]):
                    buffers.append(node_id)
        row = row or {}
        return HotspotContext(
            zone=zone,
            zone_type=self.zone_type.get(zone, row.get("type", "unknown")),
            capacity=int(row.get("capacity", self.zone_capacity.get(zone, 1))),
            active=int(row.get("active", self.active_counts[zone])),
            waiting=int(row.get("waiting", self.wait_counts[zone])),
            targets=int(row.get("targets", self.target_counts[zone])),
            score=float(row.get("score", 0.0)),
            nodes=nodes,
            entry_nodes=sorted(entries),
            exit_nodes=sorted(exits),
            buffer_nodes=sorted(buffers),
        )

    def _classify_node(self, node_id: str) -> str:
        if not self.graph:
            return "main_corridor"
        if node_id in getattr(self.graph, "chargers", set()):
            return "charger"
        degree = len(self.graph.neighbors(node_id))
        if degree <= 1:
            return "buffer_parking"
        incident_resources = []
        for edge in self.graph.neighbors(node_id):
            incident_resources.append(self.graph.resource_for_move(node_id, edge.get("to")))
        if any(resource[0] in {"elevator", "narrow"} for resource in incident_resources):
            if degree >= 3:
                return "intersection"
            return "narrow_resource"
        if degree >= 3:
            return "intersection"
        return "main_corridor"

    def _zone_id(self, node_id: str, node: Dict[str, Any], zone_type: str) -> str:
        if zone_type in {"buffer_parking", "charger"}:
            return f"{zone_type}:{node_id}"
        floor = node.get("z", node.get("floor", 0))
        ix = math.floor(float(node.get("x", 0.0)) / self.cell_size)
        iy = math.floor(float(node.get("y", 0.0)) / self.cell_size)
        return f"{zone_type}:{floor}:{ix}:{iy}"

    def _capacity_for(self, zone_type: str, node_count: int) -> int:
        if zone_type == "charger":
            return 1
        if zone_type == "buffer_parking":
            return 1
        if zone_type == "narrow_resource":
            return max(2, min(4, node_count // 2 + 1))
        if zone_type == "intersection":
            return max(2, min(5, node_count // 2 + 1))
        if zone_type in {"pickup_hotspot", "dropoff_hotspot"}:
            return 4
        return max(3, min(6, node_count // 2 + 1))

    def _current_node(self, agv) -> Optional[str]:
        node = getattr(agv, "last_node_id", None)
        if node and self.graph and self.graph.has_node(node):
            return node
        if self.graph:
            return self.graph.nearest_node(getattr(agv, "position", None))
        return None
