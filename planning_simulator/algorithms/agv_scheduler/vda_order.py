import time
import itertools
from typing import Any, Dict, List, Optional


class VDAOrderBuilder:
    def __init__(self, graph, base_size: int = 3, horizon_size: int = 8):
        self.graph = graph
        self.base_size = base_size
        self.horizon_size = horizon_size
        self.order_state: Dict[str, Dict[str, Any]] = {}
        self._order_counter = itertools.count()

    def reset(self) -> None:
        self.order_state.clear()

    def build_initial(self, agv, full_path: List[Dict[str, Any]], target_node: str) -> Optional[Dict[str, Any]]:
        state = {
            "order_id": f"order_{int(time.time() * 1000)}_{next(self._order_counter)}_{getattr(agv, 'id', 'agv')}",
            "update_id": -1,
            "issued_count": 0,
            "next_seq": 0,
            "last_base_seq": 0,
            "target_node": target_node,
        }
        self.order_state[agv.id] = state
        return self.build_update(agv, full_path, first_issue=True)

    def build_update(self, agv, full_path: List[Dict[str, Any]], first_issue: bool = False) -> Optional[Dict[str, Any]]:
        state = self.order_state.get(agv.id)
        if not state:
            return self.build_initial(agv, full_path, full_path[-1]["target"] if full_path else getattr(agv, "last_node_id", ""))

        issued = int(state.get("issued_count", 0))
        remaining = len(full_path) - issued
        if remaining <= 0 and not first_issue:
            return None

        base_count = min(self.base_size, max(remaining, 0))
        horizon_count = min(self.horizon_size, max(remaining - base_count, 0))

        if full_path:
            start_node_id = full_path[issued]["source"] if issued < len(full_path) else full_path[-1]["target"]
        else:
            start_node_id = state.get("target_node") or self._current_node(agv)
        seq = int(state.get("next_seq", 0))
        if not first_issue and seq > 0:
            # Re-send only stitching node with the sequence id already assigned to it.
            seq = int(state.get("last_base_seq", seq))

        nodes = [self._node(start_node_id, seq, True)]
        if nodes[0] is None:
            return None
        seq += 1
        edges = []

        for offset in range(base_count):
            edge = full_path[issued + offset]
            edges.append(self._edge(edge, seq, True))
            seq += 1
            nodes.append(self._node(edge["target"], seq, True))
            seq += 1

        last_base_seq = seq - 1 if nodes else state.get("last_base_seq", 0)

        for offset in range(horizon_count):
            edge = full_path[issued + base_count + offset]
            edges.append(self._edge(edge, seq, False))
            seq += 1
            nodes.append(self._node(edge["target"], seq, False))
            seq += 1

        if any(n is None for n in nodes) or any(e is None for e in edges):
            return None

        state["issued_count"] = issued + base_count
        state["update_id"] = int(state.get("update_id", -1)) + 1
        state["next_seq"] = seq
        state["last_base_seq"] = last_base_seq

        return {
            "orderId": state["order_id"],
            "orderUpdateId": state["update_id"],
            "nodes": nodes,
            "edges": edges,
        }

    def issued_count(self, agv_id: str) -> int:
        return int(self.order_state.get(agv_id, {}).get("issued_count", 0))

    def order_id(self, agv_id: str) -> Optional[str]:
        return self.order_state.get(agv_id, {}).get("order_id")

    def last_base_sequence_id(self, agv_id: str) -> int:
        return int(self.order_state.get(agv_id, {}).get("last_base_seq", 0))

    def _current_node(self, agv) -> Optional[str]:
        return getattr(agv, "last_node_id", None) or self.graph.nearest_node(getattr(agv, "position", None))

    def _node(self, node_id: str, seq: int, released: bool) -> Optional[Dict[str, Any]]:
        node = self.graph.get_node(node_id)
        if not node:
            return None
        actions = []
        action = node.get("action")
        if action:
            actions.append({
                "actionId": f"{node_id}_{seq}_{action}",
                "actionType": action,
                "blockingType": "HARD" if action in {"pick", "drop", "charge", "call_elevator"} else "SOFT",
            })
        return {
            "nodeId": node_id,
            "sequenceId": seq,
            "nodePosition": {
                "x": node.get("x", 0.0),
                "y": node.get("y", 0.0),
                "theta": node.get("theta", 0.0),
                "mapId": f"map_{node.get('z', 0)}",
            },
            "released": released,
            "actions": actions,
        }

    def _edge(self, edge: Dict[str, Any], seq: int, released: bool) -> Dict[str, Any]:
        return {
            "edgeId": edge.get("id", f"{edge.get('source')}->{edge.get('target')}"),
            "sequenceId": seq,
            "description": f"{edge.get('source')}->{edge.get('target')}",
            "released": released,
            "startNodeId": edge.get("source"),
            "endNodeId": edge.get("target"),
            "maxSpeed": edge.get("max_speed", 1.0),
            "distance": edge.get("length", edge.get("cost", 1.0)),
        }
