import heapq
import math
from typing import Any, Dict, Iterable, List, Optional, Tuple


class GraphAdapter:
    """Fast graph utilities layered over the simulator Graph object."""

    def __init__(self, graph=None, narrow_edge_width: float = 1.2):
        self.graph = graph
        self.narrow_edge_width = narrow_edge_width
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.adj: Dict[str, List[Dict[str, Any]]] = {}
        self.edge_by_pair: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.reverse_pair: Dict[str, Tuple[str, str]] = {}
        self.floors: Dict[Any, List[str]] = {}
        self.elevators: set[str] = set()
        self.chargers: set[str] = set()
        self.resource_by_pair: Dict[Tuple[str, str], Tuple[Any, ...]] = {}
        self._distance_cache: Dict[Tuple[str, str], float] = {}
        self._path_cache: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        if graph is not None:
            self.update(graph)

    def update(self, graph) -> None:
        self.graph = graph
        self.nodes = getattr(graph, "nodes", {}) or {}
        self.adj = {}
        self.edge_by_pair = {}
        self.reverse_pair = {}
        self.floors = {}
        self.elevators = set()
        self.chargers = set()
        self.resource_by_pair = {}
        self._distance_cache.clear()
        self._path_cache.clear()

        for node_id, node in self.nodes.items():
            floor = node.get("z", node.get("floor", 0))
            self.floors.setdefault(floor, []).append(node_id)
            node_type = str(node.get("type", "")).lower()
            action = str(node.get("action", "")).lower()
            if "elevator" in node_type or "elevator" in action:
                self.elevators.add(node_id)
            if "charging" in node_type or action == "charge":
                self.chargers.add(node_id)

        for from_id, edges in (getattr(graph, "edges", {}) or {}).items():
            for edge in edges:
                to_id = edge["to"]
                rich = dict(edge)
                rich["from"] = from_id
                rich.setdefault("source", from_id)
                rich.setdefault("target", to_id)
                rich.setdefault("cost", rich.get("length", 1.0) or 1.0)
                rich.setdefault("length", rich.get("cost", 1.0) or 1.0)
                rich.setdefault("max_speed", 1.0)
                self.adj.setdefault(from_id, []).append(rich)
                self.edge_by_pair[(from_id, to_id)] = rich
                self.reverse_pair[rich.get("id", f"{from_id}->{to_id}")] = (from_id, to_id)
                self.resource_by_pair[(from_id, to_id)] = self._resource_for_edge(from_id, to_id, rich)

    def has_node(self, node_id: str) -> bool:
        return node_id in self.nodes

    def get_node(self, node_id: str) -> Optional[Dict[str, Any]]:
        return self.nodes.get(node_id)

    def neighbors(self, node_id: str) -> List[Dict[str, Any]]:
        return self.adj.get(node_id, [])

    def edge(self, source: str, target: str) -> Optional[Dict[str, Any]]:
        return self.edge_by_pair.get((source, target))

    def resource_for_move(self, source: str, target: str) -> Tuple[Any, ...]:
        if source == target:
            return ("wait", source)
        return self.resource_by_pair.get((source, target), ("edge", source, target))

    def nearest_node(self, pos: Any) -> Optional[str]:
        if not pos or not self.nodes:
            return None
        px = pos.get("x", 0.0) if isinstance(pos, dict) else getattr(pos, "x", 0.0)
        py = pos.get("y", 0.0) if isinstance(pos, dict) else getattr(pos, "y", 0.0)
        pz = pos.get("z", None) if isinstance(pos, dict) else getattr(pos, "z", None)
        best_id = None
        best_dist = float("inf")
        for node_id, node in self.nodes.items():
            dz = 0.0
            if pz is not None:
                dz = 20.0 * float(pz - node.get("z", pz))
            dx = float(px - node.get("x", 0.0))
            dy = float(py - node.get("y", 0.0))
            dist = dx * dx + dy * dy + dz * dz
            if dist < best_dist:
                best_dist = dist
                best_id = node_id
        return best_id

    def distance(self, start: Optional[str], goal: Optional[str]) -> float:
        if not start or not goal:
            return float("inf")
        if start == goal:
            return 0.0
        key = (start, goal)
        if key in self._distance_cache:
            return self._distance_cache[key]
        path = self.shortest_path(start, goal)
        if path is None:
            cost = float("inf")
        else:
            cost = sum(float(e.get("cost", e.get("length", 1.0)) or 1.0) for e in path)
        self._distance_cache[key] = cost
        return cost

    def shortest_path(self, start: str, goal: str) -> Optional[List[Dict[str, Any]]]:
        if start not in self.nodes or goal not in self.nodes:
            return None
        if start == goal:
            return []
        key = (start, goal)
        if key in self._path_cache:
            return [dict(e) for e in self._path_cache[key]]

        frontier: List[Tuple[float, str]] = [(0.0, start)]
        came_from: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        cost_so_far = {start: 0.0}

        while frontier:
            _, current = heapq.heappop(frontier)
            if current == goal:
                break
            for edge in self.neighbors(current):
                nxt = edge["to"]
                new_cost = cost_so_far[current] + float(edge.get("cost", edge.get("length", 1.0)) or 1.0)
                if nxt not in cost_so_far or new_cost < cost_so_far[nxt]:
                    cost_so_far[nxt] = new_cost
                    heapq.heappush(frontier, (new_cost + self.euclidean(nxt, goal), nxt))
                    came_from[nxt] = (current, edge)

        if goal not in came_from:
            return None
        path: List[Dict[str, Any]] = []
        cur = goal
        while cur != start:
            parent, edge = came_from[cur]
            rich = dict(edge)
            rich["source"] = parent
            rich["target"] = cur
            path.append(rich)
            cur = parent
        path.reverse()
        self._path_cache[key] = [dict(e) for e in path]
        return path

    def euclidean(self, a: str, b: str) -> float:
        na = self.nodes.get(a)
        nb = self.nodes.get(b)
        if not na or not nb:
            return 0.0
        dz = 20.0 * float(na.get("z", 0.0) - nb.get("z", 0.0))
        return math.sqrt((na.get("x", 0.0) - nb.get("x", 0.0)) ** 2 + (na.get("y", 0.0) - nb.get("y", 0.0)) ** 2 + dz * dz)

    def closest_charger(self, start: Optional[str]) -> Optional[str]:
        if not start or not self.chargers:
            return None
        return min(self.chargers, key=lambda node_id: self.distance(start, node_id))

    def path_to_nodes(self, start: str, edges: Iterable[Dict[str, Any]]) -> List[str]:
        nodes = [start]
        for edge in edges:
            nodes.append(edge.get("target") or edge.get("to"))
        return nodes

    def _resource_for_edge(self, source: str, target: str, edge: Dict[str, Any]) -> Tuple[Any, ...]:
        width = float(edge.get("width", edge.get("properties", {}).get("width", 99.0)) or 99.0)
        unordered = tuple(sorted((source, target)))
        if source in self.elevators or target in self.elevators:
            return ("elevator", unordered)
        if width <= self.narrow_edge_width:
            return ("narrow", unordered)
        return ("edge", source, target)
