from dataclasses import dataclass


@dataclass
class SchedulerConfig:
    base_size: int = 3
    horizon_size: int = 8
    planning_window: int = 24
    max_cycle_ms: int = 300
    deadlock_wait_threshold: float = 20.0
    merge_detour_ratio: float = 0.20
    low_battery_threshold: float = 30.0
    critical_battery_threshold: float = 5.0
    opportunity_battery_threshold: float = 60.0
    narrow_edge_width: float = 1.2
    allocator_cycle_s: float = 0.25
    planner_cycle_s: float = 0.05
