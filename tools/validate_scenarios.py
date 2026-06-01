#!/usr/bin/env python3
import argparse
import copy
import json
import math
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT / "planning_simulator"
sys.path.insert(0, str(SIM))

from algorithms.threaded_algorithm import ThreadedAlgorithm  # noqa: E402
from simulation.agv import AGV  # noqa: E402
from common.graph import Graph  # noqa: E402


def parse_time_to_seconds(value):
    if not value:
        return None
    parts = str(value).split(":")
    try:
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    except ValueError:
        return None
    return None


def build_graph(paths):
    graph = Graph()
    for path in paths:
        for vertex in path.get("vertices", []):
            graph.add_vertex(vertex)
        for edge in path.get("edges", []):
            graph.add_edge(edge)
    return graph


def auto_submit(tasks, sim_time):
    submitted = 0
    for task in tasks:
        if task.get("status") != "pending":
            continue
        start = parse_time_to_seconds(task.get("start_time"))
        if start is None or start <= sim_time:
            task["status"] = "submitted"
            submitted += 1
    return submitted


def distance(a, b):
    return math.hypot(a.position.get("x", 0.0) - b.position.get("x", 0.0), a.position.get("y", 0.0) - b.position.get("y", 0.0))


def collision_count(agvs):
    count = 0
    ids = list(agvs)
    pairs = []
    for i, aid in enumerate(ids):
        for bid in ids[i + 1:]:
            a = agvs[aid]
            b = agvs[bid]
            threshold = (max(a.length, a.width) + max(b.length, b.width)) * 0.45
            if distance(a, b) < max(0.35, threshold):
                count += 1
                pairs.append((aid, bid))
    return count, pairs


def apply_command(cmd, agvs, tasks, metrics):
    typ = cmd.get("type")
    if typ == "UPDATE_TASK":
        for task in tasks:
            if task.get("id") == cmd.get("task_id"):
                task.update(cmd.get("updates", {}))
                return
    if typ == "SEND_ORDER":
        agv = agvs.get(cmd.get("agv_id"))
        if agv and not agv.accept_order(cmd.get("order", {})):
            metrics["order_rejections"] += 1
    elif typ == "UPDATE_AGV_TASK_SNAPSHOT":
        agv = agvs.get(cmd.get("agv_id"))
        if agv:
            agv.current_task = cmd.get("task_snapshot")
    elif typ == "UPDATE_AGV_STATUS":
        agv = agvs.get(cmd.get("agv_id"))
        if agv:
            agv.status = cmd.get("status", agv.status)
            if cmd.get("clear_paths"):
                agv.clear_paths_and_reset()


def run_scene(scene_name, duration, dt, max_wall_s, sleep_per_tick):
    scene_path = SIM / "data" / "scen" / scene_name / "scene.json"
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    graph = build_graph(scene.get("paths", []))
    agvs = {data["id"]: AGV(copy.deepcopy(data)) for data in scene.get("agvs", [])}
    tasks = [copy.deepcopy(task) for task in scene.get("tasks", [])]
    action_configs = scene.get("actionConfigs", {})
    battery_config = scene.get("batteryConfig", {"chargeRate": 1.0, "idleConsumption": 0.1, "workingConsumption": 0.5})

    logs = []

    def log_cb(message, level="INFO"):
        logs.append({"level": level, "message": message})

    algo = ThreadedAlgorithm(log_cb=log_cb)
    algo.init_map(scene.get("paths", []))
    metrics = Counter()
    wait_samples = defaultdict(int)
    last_position = {}
    last_moved_at = {}
    stagnant = set()
    collision_pairs = Counter()
    status_counts = Counter()
    start_wall = time.time()
    sim_time = 0.0

    try:
        while sim_time < duration and time.time() - start_wall < max_wall_s:
            auto_submit(tasks, sim_time)
            commands = algo.process(agvs, tasks, sim_time, action_configs)
            for cmd in commands:
                apply_command(cmd, agvs, tasks, metrics)
                if cmd.get("type") == "SEND_ORDER":
                    metrics["orders"] += 1

            for agv_id, agv in agvs.items():
                before = dict(agv.position)
                agv.update_physics(dt, graph, action_configs, sim_time, battery_config, agvs)
                moved = math.hypot(agv.position.get("x", 0.0) - before.get("x", 0.0), agv.position.get("y", 0.0) - before.get("y", 0.0)) > 1e-3
                if moved:
                    last_moved_at[agv_id] = sim_time
                elif agv.status == "working":
                    wait_samples[agv_id] += 1
                    if sim_time - last_moved_at.get(agv_id, sim_time) > 60:
                        stagnant.add(agv_id)
                status_counts[agv.status] += 1

            c, pairs = collision_count(agvs)
            if c:
                metrics["collision_ticks"] += 1
                for pair in pairs:
                    collision_pairs[pair] += 1

            completed = sum(1 for t in tasks if t.get("status") == "completed")
            if completed == len(tasks) and tasks:
                break
            sim_time += dt
            if sleep_per_tick > 0:
                time.sleep(sleep_per_tick)

    finally:
        algo.set_paused(True)

    task_status = Counter(task.get("status", "unknown") for task in tasks)
    avg_wait_s = (sum(wait_samples.values()) * dt / max(1, len(agvs))) if agvs else 0.0
    errors = [entry for entry in logs if entry["level"] in {"WARN", "ERROR"}]
    diagnostics = algo.diagnostics() if hasattr(algo, "diagnostics") else {}
    return {
        "scene": scene_name,
        "simulated_seconds": round(sim_time, 2),
        "wall_seconds": round(time.time() - start_wall, 2),
        "tasks_total": len(tasks),
        "tasks_completed": task_status.get("completed", 0),
        "task_status": dict(task_status),
        "orders_sent": metrics["orders"],
        "order_rejections": metrics["order_rejections"],
        "collision_ticks": metrics["collision_ticks"],
        "collision_pairs": {f"{a}|{b}": n for (a, b), n in collision_pairs.most_common(10)},
        "stagnant_agvs": sorted(stagnant),
        "avg_wait_seconds_per_agv": round(avg_wait_s, 2),
        "status_sample_counts": dict(status_counts),
        "warnings_errors": errors[:30],
        "diagnostics": diagnostics,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenes", nargs="+", default=["swap", "string", "revert", "lixun"])
    parser.add_argument("--duration", type=float, default=600.0)
    parser.add_argument("--dt", type=float, default=0.2)
    parser.add_argument("--max-wall-s", type=float, default=180.0)
    parser.add_argument("--sleep-per-tick", type=float, default=0.005)
    parser.add_argument("--output", default=str(ROOT / "validation_report.json"))
    args = parser.parse_args()

    results = [run_scene(scene, args.duration, args.dt, args.max_wall_s, args.sleep_per_tick) for scene in args.scenes]
    Path(args.output).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
