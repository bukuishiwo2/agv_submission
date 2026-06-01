from collections import defaultdict
import copy
from typing import Any, Dict, Iterable, List, Optional, Tuple


class ReservationTable:
    """Time-expanded reservations for nodes, directed edges, and shared resources."""

    def __init__(self):
        self.node_at_t: Dict[int, Dict[str, str]] = defaultdict(dict)
        self.edge_at_t: Dict[int, Dict[Tuple[str, str], str]] = defaultdict(dict)
        self.resource_at_t: Dict[int, Dict[Tuple[Any, ...], str]] = defaultdict(dict)
        self.by_agv: Dict[str, List[Tuple[str, int, Tuple[Any, ...]]]] = defaultdict(list)

    def clear(self) -> None:
        self.node_at_t.clear()
        self.edge_at_t.clear()
        self.resource_at_t.clear()
        self.by_agv.clear()

    def snapshot(self):
        return (
            copy.deepcopy(dict(self.node_at_t)),
            copy.deepcopy(dict(self.edge_at_t)),
            copy.deepcopy(dict(self.resource_at_t)),
            copy.deepcopy(dict(self.by_agv)),
        )

    def restore(self, snapshot) -> None:
        node_at_t, edge_at_t, resource_at_t, by_agv = snapshot
        self.node_at_t = defaultdict(dict, {t: dict(v) for t, v in node_at_t.items()})
        self.edge_at_t = defaultdict(dict, {t: dict(v) for t, v in edge_at_t.items()})
        self.resource_at_t = defaultdict(dict, {t: dict(v) for t, v in resource_at_t.items()})
        self.by_agv = defaultdict(list, {agv_id: list(items) for agv_id, items in by_agv.items()})

    def clear_agv(self, agv_id: str) -> None:
        for kind, t, resource in self.by_agv.pop(agv_id, []):
            if kind == "node":
                self.node_at_t.get(t, {}).pop(resource[0], None)
            elif kind == "edge":
                self.edge_at_t.get(t, {}).pop((resource[0], resource[1]), None)
            elif kind == "resource":
                self.resource_at_t.get(t, {}).pop(resource, None)

    def reserve_path(self, agv_id: str, timed_nodes: List[str], graph, start_t: int = 0, safety_buffer: int = 1) -> None:
        if not timed_nodes:
            return
        self.clear_agv(agv_id)
        for idx, node_id in enumerate(timed_nodes):
            t = start_t + idx
            for bt in range(max(0, t - safety_buffer), t + safety_buffer + 1):
                self.node_at_t[bt][node_id] = agv_id
                self.by_agv[agv_id].append(("node", bt, (node_id,)))
            if idx == 0:
                continue
            prev = timed_nodes[idx - 1]
            if prev == node_id:
                continue
            edge_key = (prev, node_id)
            self.edge_at_t[t][edge_key] = agv_id
            self.by_agv[agv_id].append(("edge", t, edge_key))
            # Reserve the reverse edge for one extra tick around the move.
            for bt in range(max(0, t - safety_buffer), t + safety_buffer + 1):
                self.edge_at_t[bt][(node_id, prev)] = agv_id
                self.by_agv[agv_id].append(("edge", bt, (node_id, prev)))
            resource = graph.resource_for_move(prev, node_id)
            if resource[0] not in {"edge", "wait"}:
                for bt in range(max(0, t - safety_buffer), t + safety_buffer + 1):
                    self.resource_at_t[bt][resource] = agv_id
                    self.by_agv[agv_id].append(("resource", bt, resource))

    def can_move(self, agv_id: str, source: str, target: str, t: int, graph) -> bool:
        owner = self.node_at_t.get(t, {}).get(target)
        if owner and owner != agv_id:
            return False
        if source != target:
            edge_owner = self.edge_at_t.get(t, {}).get((source, target))
            if edge_owner and edge_owner != agv_id:
                return False
            reverse_owner = self.edge_at_t.get(t, {}).get((target, source))
            if reverse_owner and reverse_owner != agv_id:
                return False
            resource = graph.resource_for_move(source, target)
            resource_owner = self.resource_at_t.get(t, {}).get(resource)
            if resource_owner and resource_owner != agv_id:
                return False
        return True

    def first_blocker(self, agv_id: str, source: str, target: str, t: int, graph) -> Optional[str]:
        owner = self.node_at_t.get(t, {}).get(target)
        if owner and owner != agv_id:
            return owner
        reverse_owner = self.edge_at_t.get(t, {}).get((target, source))
        if reverse_owner and reverse_owner != agv_id:
            return reverse_owner
        resource = graph.resource_for_move(source, target)
        resource_owner = self.resource_at_t.get(t, {}).get(resource)
        if resource_owner and resource_owner != agv_id:
            return resource_owner
        return None

    def compact(self, min_t: int) -> None:
        for table in (self.node_at_t, self.edge_at_t, self.resource_at_t):
            for t in list(table.keys()):
                if t < min_t:
                    del table[t]
