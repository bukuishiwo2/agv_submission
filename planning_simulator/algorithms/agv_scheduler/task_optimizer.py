from typing import Any, Dict, List


class TaskOptimizer:
    """Conservative optimizer. It never mutates simulator task objects directly."""

    def __init__(self, graph, merge_detour_ratio: float = 0.20):
        self.graph = graph
        self.merge_detour_ratio = merge_detour_ratio

    def ordered_end_vertices(self, start_vertex: str, end_vertices: List[str]) -> List[str]:
        remaining = [v for v in end_vertices if v]
        ordered: List[str] = []
        current = start_vertex
        while remaining:
            nxt = min(remaining, key=lambda v: self.graph.distance(current, v))
            ordered.append(nxt)
            remaining.remove(nxt)
            current = nxt
        return ordered

    def priority_value(self, task: Dict[str, Any]) -> int:
        value = str(task.get("priority", "medium")).lower()
        if value in {"1", "urgent", "emergency", "high"}:
            return 0
        if value in {"2", "medium", "normal"}:
            return 1
        return 2

    def can_merge(self, current_route_cost: float, inserted_route_cost: float) -> bool:
        if current_route_cost <= 0:
            return False
        return inserted_route_cost <= current_route_cost * (1.0 + self.merge_detour_ratio)
