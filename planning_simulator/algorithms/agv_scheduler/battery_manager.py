from typing import Optional

from .models import BatteryPlan


class BatteryManager:
    def __init__(self, graph, low_threshold: float = 30.0, critical_threshold: float = 5.0):
        self.graph = graph
        self.low_threshold = low_threshold
        self.critical_threshold = critical_threshold

    def estimate_consumption(self, start_node: Optional[str], target_node: Optional[str], loaded: bool = False) -> float:
        if not start_node or not target_node:
            return 0.0
        distance = self.graph.distance(start_node, target_node)
        if distance == float("inf"):
            return 100.0
        rate = 0.018 if loaded else 0.012
        return max(0.5, distance * rate)

    def plan_for_task(self, agv, start_node: Optional[str], pickup: Optional[str], dropoff: Optional[str]) -> BatteryPlan:
        battery = float(getattr(agv, "battery", 100.0))
        consumption = self.estimate_consumption(start_node, pickup, False)
        consumption += self.estimate_consumption(pickup, dropoff, True)
        charger = self.graph.closest_charger(dropoff or pickup or start_node)
        if charger:
            consumption += self.estimate_consumption(dropoff or pickup or start_node, charger, False)
        estimated_after = battery - consumption
        if estimated_after < self.critical_threshold:
            risk = "danger"
        elif estimated_after < 15.0:
            risk = "risk"
        elif estimated_after < self.low_threshold:
            risk = "attention"
        else:
            risk = "safe"
        return BatteryPlan(risk=risk, estimated_after=estimated_after, charge_node=charger)

    def should_charge_when_idle(self, agv, node_id: Optional[str]) -> Optional[str]:
        if float(getattr(agv, "battery", 100.0)) >= self.low_threshold:
            return None
        return self.graph.closest_charger(node_id)
