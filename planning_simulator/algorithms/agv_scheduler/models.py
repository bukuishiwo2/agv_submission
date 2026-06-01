from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class AGVSnapshot:
    agv_id: str
    name: str
    node_id: Optional[str]
    position: Dict[str, float]
    status: str
    battery: float
    max_speed: float = 1.0
    length: float = 0.7
    width: float = 0.5
    carrying: bool = False


@dataclass
class TaskSnapshot:
    task_id: str
    name: str
    start_vertex: Optional[str]
    end_vertices: List[str]
    status: str
    priority: Any = "medium"
    deadline: Any = None
    created_at: Any = None
    agv_id: Optional[str] = None
    current_end_index: int = 0
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class RouteStep:
    node_id: str
    t: int


@dataclass
class RoutePlan:
    agv_id: str
    target_node: str
    nodes: List[str]
    edges: List[Dict[str, Any]]
    timed_nodes: List[RouteStep] = field(default_factory=list)
    task_id: Optional[str] = None
    phase: Optional[str] = None


@dataclass(frozen=True)
class Reservation:
    agv_id: str
    resource: Tuple[Any, ...]
    t: int


@dataclass
class BatteryPlan:
    risk: str
    estimated_after: float
    charge_node: Optional[str] = None


@dataclass
class Conflict:
    kind: str
    agv_ids: Tuple[str, ...]
    resource: Tuple[Any, ...]
    t: int
