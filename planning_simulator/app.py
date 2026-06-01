#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AGV仿真器后端服务
"""

from flask import Flask, render_template, request, jsonify, send_from_directory
from flask_cors import CORS
import json
import os
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple
import uuid
import re
import random
import threading
import time
import logging
from simulation.agv import AGV
from simulation.real_agv import create_agv, RealAGV
from algorithms.threaded_algorithm import ThreadedAlgorithm

# VDA5050 MQTT客户端（可选）
vda5050_client = None
try:
    from vda5050 import VDA5050Client
    from vda5050.structs import to_dict
    VDA5050_AVAILABLE = True
except ImportError:
    VDA5050_AVAILABLE = False
    print("警告: VDA5050模块未安装，真实AGV模式不可用")

app = Flask(__name__, static_folder='static', template_folder='templates')
CORS(app)

# 加载配置文件
def load_config():
    config_path = 'config.json'
    if os.path.exists(config_path):
        with open(config_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    else:
        # 默认配置
        return {
            'data': {
                'paths_dir': 'data/paths',
                'maps_dir': 'data/maps',
                'agvs_dir': 'data/agvs'
            },
            'server': {
                'host': '0.0.0.0',
                'port': 5000,
                'debug': False
            }
        }

config = load_config()

# 数据存储目录
SCENE_DIR = config['data'].get('scen_dir', 'data/scen')

# 确保目录存在
os.makedirs(SCENE_DIR, exist_ok=True)

# 内存中的AGV状态
agv_states: Dict[str, Any] = {}
# 当前加载的场景缓存（只保留单个场景）
current_scene_name: Optional[str] = None
current_scene_cache: Dict[str, Any] = {}
# 当前仿真场景状态
active_scene_name: Optional[str] = None
simulation_paused: bool = False
# 场景仿真倍速
DEFAULT_SIM_SPEED = 1.0
MIN_SIM_SPEED = 0.1
MAX_SIM_SPEED = 20.0
SIM_LOOP_INTERVAL = 0.1  # 目标循环间隔 (秒)
current_sim_speed = DEFAULT_SIM_SPEED
# 内存中的日志
simulation_logs: List[Dict[str, Any]] = []

# VDA5050 MQTT配置（从环境变量或配置文件读取）
VDA5050_MQTT_BROKER = os.environ.get('VDA5050_MQTT_BROKER', '172.16.160.207')
VDA5050_MQTT_PORT = int(os.environ.get('VDA5050_MQTT_PORT', '1883'))
VDA5050_MANUFACTURER = os.environ.get('VDA5050_MANUFACTURER', 'YUNJI')


def get_cached_scene(scene_name: str) -> Optional[Dict[str, Any]]:
    """获取内存中缓存的场景"""
    if not scene_name:
        return None
    if scene_name == current_scene_name:
        return current_scene_cache
    return None


def set_scene_cache(scene_name: str, scene_data: Dict[str, Any]):
    """写入单场景缓存"""
    global current_scene_name, current_scene_cache
    if not scene_name:
        return
    current_scene_name = scene_name
    current_scene_cache = scene_data


def get_loaded_scene_state(require_paths: bool = False) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """获取当前加载的场景及其数据"""
    scene_name = current_scene_name
    if not scene_name:
        return None, None
    scene = get_cached_scene(scene_name)
    if scene is None:
        scene = load_scene_data(scene_name, use_cache_if_active=False)
        set_scene_cache(scene_name, scene)
    if require_paths:
        scene.setdefault('paths', [])
    return scene_name, scene


def touch_scene_metadata(scene: Dict[str, Any], scene_name: str):
    """更新场景的元信息时间戳，并确保缓存被更新"""
    scene['name'] = scene_name
    scene.setdefault('created_at', datetime.now().isoformat())
    scene['updated_at'] = datetime.now().isoformat()
    # 确保修改后的场景数据被写回缓存
    set_scene_cache(scene_name, scene)


def parse_positive_float(value, default: float = 1.0) -> float:
    """解析浮点数并保证为正值"""
    try:
        parsed = float(value)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def parse_sim_time_text(value) -> Optional[float]:
    """将 MM:SS / HH:MM:SS / 数值秒 解析为秒。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)

    text = str(value).strip()
    if not text:
        return None

    try:
        return float(text)
    except ValueError:
        pass

    parts = text.split(':')
    try:
        if len(parts) == 2:
            minutes, seconds = parts
            return float(minutes) * 60 + float(seconds)
        if len(parts) == 3:
            hours, minutes, seconds = parts
            return float(hours) * 3600 + float(minutes) * 60 + float(seconds)
    except ValueError:
        return None
    return None


def append_simulation_log(message: str, level: str = 'INFO', source: str = 'Simulation'):
    """写入一条仿真日志。"""
    log_entry = {
        'timestamp': datetime.now().isoformat(),
        'level': level,
        'message': message,
        'source': source
    }
    simulation_logs.append(log_entry)
    if len(simulation_logs) > 1000:
        simulation_logs.pop(0)


def auto_submit_ready_tasks(scene_data: Dict[str, Any], sim_time: float) -> List[str]:
    """根据后端仿真时间自动提交已到开始时间的任务。"""
    submitted_task_ids = []
    for task in scene_data.get('tasks', []):
        if task.get('status') != 'pending':
            continue

        start_seconds = parse_sim_time_text(task.get('start_time'))
        if start_seconds is None:
            continue
        if start_seconds > sim_time:
            continue

        task['status'] = 'submitted'
        submitted_task_ids.append(task.get('id'))
        append_simulation_log(
            f"任务自动提交: {task.get('name') or task.get('id')} (t={sim_time:.1f}s)",
            source='Simulation',
        )

    return submitted_task_ids


def get_scene_sim_speed(scene_name: str = None) -> float:
    """获取当前场景的仿真倍速"""
    if scene_name and active_scene_name and scene_name != active_scene_name:
        return DEFAULT_SIM_SPEED
    return current_sim_speed


def set_scene_sim_speed(scene_name: str, speed: float) -> float:
    """设置场景仿真倍速并返回实际生效的值"""
    global current_sim_speed
    if active_scene_name and scene_name and scene_name != active_scene_name:
        return current_sim_speed
    clamped = max(MIN_SIM_SPEED, min(MAX_SIM_SPEED, parse_positive_float(speed, DEFAULT_SIM_SPEED)))
    current_sim_speed = clamped
    return current_sim_speed


def is_simulation_active(scene_name: str = None) -> bool:
    """判断仿真是否在运行（可选限定场景）"""
    if scene_name:
        return active_scene_name == scene_name
    return active_scene_name is not None


def is_simulation_paused(scene_name: str = None) -> bool:
    """判断仿真是否已暂停"""
    if scene_name and scene_name != active_scene_name:
        return False
    return simulation_paused


def mark_simulation_active(scene_name: str, scene_state: Dict[str, Any] = None):
    """标记场景已进入仿真模式，并确保缓存最新状态"""
    global active_scene_name, simulation_paused, current_sim_speed, algorithm
    if not scene_name:
        return
    previously_active = active_scene_name
    active_scene_name = scene_name
    simulation_paused = False
    # 同步算法线程的暂停状态
    if algorithm and hasattr(algorithm, 'set_paused'):
        algorithm.set_paused(False)
    if previously_active != scene_name:
        current_sim_speed = DEFAULT_SIM_SPEED
    if scene_state is None:
        # 优先使用缓存中的数据，只有在缓存中没有数据时才从文件加载
        cached_scene = get_cached_scene(scene_name)
        if cached_scene is not None:
            scene_state = cached_scene
        else:
            scene_state = load_scene_data(scene_name, use_cache_if_active=False)
            set_scene_cache(scene_name, scene_state)
    else:
        # 如果提供了scene_state，直接使用并更新缓存
        set_scene_cache(scene_name, scene_state)


def update_scene_cache(scene_name: str, scene_data: Dict[str, Any]):
    """更新场景缓存（用于仿真运行时同步任务状态）"""
    if scene_name:
        set_scene_cache(scene_name, scene_data)

# 仿真时间状态
current_sim_time = 0.0

def run_simulation_loop():
    """仿真循环线程"""
    global algorithm, current_sim_time
    loop_scene_name = None
    print("仿真循环线程已启动")
    last_tick_time = time.perf_counter()
    current_sim_time = 0.0
    
    while True:
        try:
            active_scene = active_scene_name
            
            if not active_scene:
                if loop_scene_name:
                    if algorithm: algorithm.reset()
                    loop_scene_name = None
                    current_sim_time = 0.0
                time.sleep(0.5)
                last_tick_time = time.perf_counter()
                continue
            
            # 切换场景或首次加载
            if loop_scene_name != active_scene:
                loop_scene_name = active_scene
                if algorithm:
                    algorithm.reset()
                    # Load map and init graph
                    scene_data = load_scene_data(active_scene)
                    paths = scene_data.get('paths', [])
                    algorithm.init_map(paths)
                    print(f"算法已加载场景: {active_scene}")
                    current_sim_time = 0.0 # 重置仿真时间
            
            if not algorithm:
                time.sleep(1)
                last_tick_time = time.perf_counter()
                continue
            
            # Check if paused and sync with algorithm threads
            is_paused = is_simulation_paused(active_scene)
            if hasattr(algorithm, 'set_paused'):
                algorithm.set_paused(is_paused)
            
            if is_paused:
                time.sleep(0.5)
                last_tick_time = time.perf_counter()
                continue

            # 获取当前数据
            # 仿真运行时总是优先从缓存获取 (load_scene_data 已经处理了)
            scene_data = load_scene_data(active_scene)
            tasks = scene_data.get('tasks', [])
            action_configs = scene_data.get('actionConfigs', {})
            battery_config = scene_data.get('batteryConfig', {
                'chargeRate': 1.0,
                'idleConsumption': 0.1,
                'workingConsumption': 0.5
            })
            
            # 步进
            loop_start = time.perf_counter()
            real_dt = loop_start - last_tick_time
            if real_dt <= 0:
                real_dt = SIM_LOOP_INTERVAL
            last_tick_time = loop_start
            sim_speed = get_scene_sim_speed(active_scene)
            dt = real_dt * sim_speed
            current_sim_time += dt

            # 1. 到时任务由后端自动提交，避免依赖前端页面活跃状态
            submitted_task_ids = auto_submit_ready_tasks(scene_data, current_sim_time)
            updated_task_ids = set(submitted_task_ids)

            # 2. 算法决策 (Tasks -> AGVs logic)
            # agv_states is Dict[str, AGV]
            commands = algorithm.process(agv_states, tasks, current_sim_time, action_configs)

            updated_agv_ids = set()
            
            # Apply commands
            for cmd in commands:
                cmd_type = cmd.get('type')
                
                if cmd_type == 'UPDATE_TASK':
                    task_id = cmd.get('task_id')
                    updates = cmd.get('updates', {})
                    for t in tasks:
                        if t['id'] == task_id:
                            t.update(updates)
                            updated_task_ids.add(task_id)
                            break
                            
                elif cmd_type == 'SEND_ORDER':
                    agv_id = cmd.get('agv_id')
                    order_data = cmd.get('order')
                    if agv_id in agv_states:
                        agv = agv_states[agv_id]
                        # 统一接口：adapter内部会根据模式选择处理方式
                        if agv.accept_order(order_data):
                            updated_agv_ids.add(agv_id)
                            
                elif cmd_type == 'UPDATE_AGV_TASK_SNAPSHOT':
                    agv_id = cmd.get('agv_id')
                    snapshot = cmd.get('task_snapshot')
                    if agv_id in agv_states:
                        agv_states[agv_id].current_task = snapshot
                        updated_agv_ids.add(agv_id)
                        
                elif cmd_type == 'UPDATE_AGV_STATUS':
                    agv_id = cmd.get('agv_id')
                    status = cmd.get('status')
                    clear_paths = cmd.get('clear_paths', False)
                    if agv_id in agv_states:
                        agv = agv_states[agv_id]
                        agv.status = status
                        if clear_paths:
                            agv.clear_paths_and_reset()
                        updated_agv_ids.add(agv_id)

            # 3. 物理更新 (仅仿真AGV需要)
            has_physics_updates = False
            for agv in agv_states.values():
                # 只对仿真AGV进行物理更新，真实AGV的状态由MQTT state消息更新
                # 真实AGV的update_physics会返回False，所以可以直接调用
                if not isinstance(agv, RealAGV):
                    if agv.update_physics(dt, algorithm.graph, action_configs, current_sim_time, battery_config, agv_states):
                        updated_agv_ids.add(agv.id)
                        has_physics_updates = True

            # 如果有更新，刷新缓存
            if updated_task_ids or updated_agv_ids or has_physics_updates:
                # 同步 AGV 状态回 Scene Data (for API/Cache)
                # 注意：scene_data['agvs'] 是一个 list of dicts
                # 我们需要更新这个 list
                scene_agvs_map = {a['id']: a for a in scene_data.get('agvs', [])}
                for agv_id in updated_agv_ids:
                    if agv_id in agv_states:
                        # update dict in scene_data
                        agv_obj = agv_states[agv_id]
                        if agv_id in scene_agvs_map:
                            scene_agvs_map[agv_id].update(agv_obj.to_dict())
                        else:
                            # add new? (通常不会在仿真中新增 AGV，除非动态添加)
                            pass
                
                update_scene_cache(active_scene, scene_data)
            
            elapsed = time.perf_counter() - loop_start
            sleep_time = max(0.0, SIM_LOOP_INTERVAL - elapsed)
            time.sleep(sleep_time)
            
        except Exception as e:
            print(f"Simulation Loop Error: {e}")
            import traceback
            traceback.print_exc()
            time.sleep(1)

def _on_agv_state_update(agv_id: str, state):
    """处理从MQTT接收到的AGV State更新（直接使用State实例）"""
    if agv_id in agv_states:
        agv = agv_states[agv_id]
        if isinstance(agv, RealAGV):
            agv.update_from_state(state)
            # 标记需要更新
            global updated_agv_ids
            updated_agv_ids = updated_agv_ids if 'updated_agv_ids' in globals() else set()
            updated_agv_ids.add(agv_id)


def init_vda5050_client(broker_host: str = None, broker_port: int = None, manufacturer: str = None) -> bool:
    """初始化VDA5050 MQTT客户端"""
    global vda5050_client
    
    if not VDA5050_AVAILABLE:
        print("警告: VDA5050模块未安装，无法初始化MQTT客户端")
        return False
    
    # 如果已有客户端且已连接，先断开
    if vda5050_client is not None:
        if vda5050_client.is_connected:
            print("检测到已有MQTT连接，先断开旧连接...")
            vda5050_client.disconnect()
        vda5050_client = None
    
    try:
        broker_host = broker_host or VDA5050_MQTT_BROKER
        broker_port = broker_port or VDA5050_MQTT_PORT
        manufacturer = manufacturer or VDA5050_MANUFACTURER
        
        # 创建MQTT客户端（会自动生成唯一的client_id）
        vda5050_client = VDA5050Client(
            broker_host=broker_host,
            broker_port=broker_port,
            manufacturer=manufacturer,
            qos=0
        )
        
        if vda5050_client.connect():
            print(f"VDA5050 MQTT客户端已连接到 {broker_host}:{broker_port}")
            
            return True
        else:
            print(f"警告: 无法连接到VDA5050 MQTT broker {broker_host}:{broker_port}")
            return False
            
    except Exception as e:
        print(f"错误: 初始化VDA5050 MQTT客户端失败: {e}")
        import traceback
        traceback.print_exc()
        return False


def sync_agv_state_from_scene(scene_data: Dict[str, Any]):
    """同步场景中的AGV到内存状态"""
    if not scene_data or 'agvs' not in scene_data:
        return
    
    # 如果内存中没有AGV，则从场景中加载
    for agv_data in scene_data.get('agvs', []):
        agv_id = agv_data.get('id')
        if not agv_id:
            continue
            
        if agv_id not in agv_states:
            # 初始化内存状态为 AGV 对象
            # 确保默认值
            if 'name' not in agv_data: agv_data['name'] = f'AGV_{agv_id[:8]}'
            if 'position' not in agv_data: agv_data['position'] = {'x': 0, 'y': 0, 'z': 0}
            
            agv_states[agv_id] = create_agv(agv_id, agv_data, vda5050_client, _on_agv_state_update)

def normalize_agv_current_task(agv: Any):
    """确保AGV的current_task包含任务名"""
    # 对于 AGV 对象，我们在其属性中处理，或者在此处直接修改其内部 dict
    # 但最好是在 API 返回前做一次转换。
    # AGV 对象内部应该尽量保持数据干净。
    pass # 移至 API 序列化时处理

def sanitize_filename(value: str, default: str = 'agv') -> str:
    if not value:
        return default
    safe = "".join(c for c in value if c.isalnum() or c in (' ', '-', '_')).strip()
    safe = safe.replace(' ', '_')
    return safe or default


def persist_agv_config(agv: Any, skip_if_simulating: bool = True):
    """兼容占位：AGV 配置仅保存在场景缓存/内存，不再写文件"""
    return


def get_scene_directory(name: str) -> str:
    safe_name = sanitize_filename(name, 'scene')
    directory = os.path.join(SCENE_DIR, safe_name)
    os.makedirs(directory, exist_ok=True)
    return directory


def get_scene_file(name: str) -> str:
    return os.path.join(get_scene_directory(name), 'scene.json')


def load_scene_data(name: str, use_cache_if_active: bool = True) -> Dict[str, Any]:
    """加载场景文件（仿真运行时优先使用缓存）"""
    # 如果仿真运行中且使用缓存，优先从缓存读取
    cached_scene = get_cached_scene(name)
    if use_cache_if_active and is_simulation_active(name) and cached_scene is not None:
        return cached_scene
    
    # 否则从文件加载
    scene_file = get_scene_file(name)
    if os.path.exists(scene_file):
        with open(scene_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
    else:
        data = {
            'name': name,
            'paths': [],
            'agvs': [],
            'tasks': [],
            'created_at': datetime.now().isoformat(),
            'updated_at': datetime.now().isoformat()
        }
    data.setdefault('paths', [])
    data.setdefault('agvs', [])
    data.setdefault('tasks', [])
    data.setdefault('name', name)
    data.setdefault('created_at', datetime.now().isoformat())
    data.setdefault('updated_at', datetime.now().isoformat())

    # 兼容旧场景，补齐AGV最大速度
    for agv in data.get('agvs', []):
        if isinstance(agv, dict):
            agv.setdefault('max_speed', 1.0)
    
    # 如果仿真运行中，更新缓存
    if use_cache_if_active and is_simulation_active(name):
        set_scene_cache(name, data)
    
    return data


def save_scene_data(name: str, scene: Dict[str, Any], skip_if_simulating: bool = True, force_save: bool = False) -> Dict[str, Any]:
    """保存场景数据
    
    Args:
        name: 场景名称
        scene: 场景数据
        skip_if_simulating: 如果仿真正在运行，是否跳过保存（默认True）
        force_save: 是否强制保存（默认False，只有显式调用时才保存）
    
    Returns:
        场景数据
    """
    # 如果仿真正在运行，只更新缓存，不保存到文件
    if skip_if_simulating and is_simulation_active(name):
        scene['name'] = name
        scene.setdefault('created_at', datetime.now().isoformat())
        scene['updated_at'] = datetime.now().isoformat()
        set_scene_cache(name, scene)
        return scene
    
    # 只有force_save=True时才保存到文件
    if not force_save:
        # 只更新缓存，不保存到文件
        scene['name'] = name
        scene.setdefault('created_at', datetime.now().isoformat())
        scene['updated_at'] = datetime.now().isoformat()
        if is_simulation_active(name):
            set_scene_cache(name, scene)
        return scene
    
    # 强制保存到文件
    scene_file = get_scene_file(name)
    scene['name'] = name
    scene.setdefault('created_at', datetime.now().isoformat())
    scene['updated_at'] = datetime.now().isoformat()
    with open(scene_file, 'w', encoding='utf-8') as f:
        json.dump(scene, f, ensure_ascii=False, indent=2)
    
    # 如果仿真运行中，同时更新缓存
    if is_simulation_active(name):
        set_scene_cache(name, scene)
    
    return scene


def list_scenes() -> List[Dict[str, Any]]:
    scenes = []
    for entry in sorted(os.listdir(SCENE_DIR)):
        scene_dir = os.path.join(SCENE_DIR, entry)
        if not os.path.isdir(scene_dir):
            continue
        scene_file = os.path.join(scene_dir, 'scene.json')
        if os.path.exists(scene_file):
            try:
                with open(scene_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                scenes.append({
                    'name': data.get('name', entry),
                    'path_count': len(data.get('paths', [])),
                    'agv_count': len(data.get('agvs', [])),
                    'task_count': len(data.get('tasks', [])),
                    'updated_at': data.get('updated_at'),
                    'created_at': data.get('created_at')
                })
            except Exception:
                continue
    return scenes


def parse_map_yaml(filepath):
    """解析Simple Map YAML"""
    try:
        with open(filepath, 'r') as f:
            content = f.read()
            # Simple regex parsing
            res_match = re.search(r'resolution:\s*([\d\.]+)', content)
            resolution = float(res_match.group(1)) if res_match else 0.05
            
            # Origin parsing
            origin_vals = re.findall(r'-\s*([-\d\.]+)', content)
            if len(origin_vals) >= 3:
                origin = {'x': float(origin_vals[0]), 'y': float(origin_vals[1]), 'z': float(origin_vals[2])}
            else:
                origin = {'x': 0, 'y': 0, 'z': 0}
            
            return {'resolution': resolution, 'origin': origin}
    except:
        return {'resolution': 0.05, 'origin': {'x': 0, 'y': 0, 'z': 0}}



@app.route('/')
def index():
    """主页"""
    return render_template('index.html')


@app.route('/api/app/state', methods=['GET'])
def get_app_state():
    """获取应用当前全局状态"""
    try:
        active_scene = active_scene_name
        is_running = active_scene is not None
        is_paused = is_simulation_paused()
        speed = get_scene_sim_speed(active_scene) if active_scene else DEFAULT_SIM_SPEED
        
        return jsonify({
            'success': True,
            'state': {
                'active_scene': active_scene,
                'is_simulation_running': is_running,
                'is_simulation_paused': is_paused,
                'simulation_speed': speed,
                'current_sim_time': current_sim_time
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/config', methods=['GET'])
def get_config():
    """获取配置"""
    return jsonify({
        'success': True,
        'config': {
            'map': config.get('map', {}),
            'data': config.get('data', {})
        }
    })


@app.route('/api/paths', methods=['GET'])
def get_paths():
    """获取所有路径"""
    try:
        scene_name, scene = get_loaded_scene_state(require_paths=True)
        if not scene_name or scene is None:
            return jsonify({'success': False, 'error': '当前没有活动场景'}), 400
        return jsonify({'success': True, 'scene_name': scene_name, 'paths': scene.get('paths', [])})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/paths/<path_id>', methods=['GET'])
def get_path(path_id):
    """获取指定路径"""
    try:
        scene_name, scene = get_loaded_scene_state(require_paths=True)
        if not scene_name or scene is None:
            return jsonify({'success': False, 'error': '当前没有活动场景'}), 400
        for path in scene.get('paths', []):
            if path.get('id') == path_id:
                return jsonify({'success': True, 'path': path, 'scene_name': scene_name})
        return jsonify({'success': False, 'error': '路径不存在'}), 404
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/paths', methods=['POST'])
def save_path():
    """保存路径"""
    try:
        data = request.json or {}
        scene_name, scene = get_loaded_scene_state(require_paths=True)
        if not scene_name or scene is None:
            return jsonify({'success': False, 'error': '当前没有活动场景'}), 400
        
        # 验证必要字段
        if 'vertices' not in data or 'edges' not in data:
            return jsonify({'success': False, 'error': '缺少必要字段'}), 400
        
        # 使用用户输入的名称作为文件名，如果没有则使用默认名称
        name = data.get('name', f'path_{datetime.now().strftime("%Y%m%d_%H%M%S")}')
        # 清理文件名中的特殊字符
        safe_name = "".join(c for c in name if c.isalnum() or c in (' ', '-', '_')).strip()
        if not safe_name:
            safe_name = f'path_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
        
        path_id = data.get('id') or safe_name
        
        # 添加元数据
        path_data = {
            'id': path_id,
            'name': name,
            'floor': data.get('floor', 0),
            'vertices': data['vertices'],
            'edges': data['edges'],
            'created_at': datetime.now().isoformat(),
            'updated_at': datetime.now().isoformat()
        }
        
        paths = [p for p in scene.get('paths', []) if p.get('id') != path_id]
        paths.append(path_data)
        scene['paths'] = paths
        touch_scene_metadata(scene, scene_name)
        
        return jsonify({'success': True, 'path_id': path_id, 'path': path_data, 'scene_name': scene_name})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/paths/<path_id>', methods=['PUT'])
def update_path(path_id):
    """更新路径"""
    try:
        data = request.json or {}
        scene_name, scene = get_loaded_scene_state(require_paths=True)
        if not scene_name or scene is None:
            return jsonify({'success': False, 'error': '当前没有活动场景'}), 400
        
        target = None
        for path in scene.get('paths', []):
            if path.get('id') == path_id:
                target = path
                break
        if not target:
            return jsonify({'success': False, 'error': '路径不存在'}), 404
        
        target.update({
            'name': data.get('name', target.get('name')),
            'floor': data.get('floor', target.get('floor')),
            'vertices': data.get('vertices', target.get('vertices')),
            'edges': data.get('edges', target.get('edges')),
            'updated_at': datetime.now().isoformat()
        })
        
        touch_scene_metadata(scene, scene_name)
        
        return jsonify({'success': True, 'path': target, 'scene_name': scene_name})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/paths/<path_id>', methods=['DELETE'])
def delete_path(path_id):
    """删除路径"""
    try:
        scene_name, scene = get_loaded_scene_state(require_paths=True)
        if not scene_name or scene is None:
            return jsonify({'success': False, 'error': '当前没有活动场景'}), 400
        
        original_len = len(scene.get('paths', []))
        scene['paths'] = [p for p in scene.get('paths', []) if p.get('id') != path_id]
        if len(scene['paths']) == original_len:
            return jsonify({'success': False, 'error': '路径不存在'}), 404
        
        touch_scene_metadata(scene, scene_name)
        return jsonify({'success': True, 'scene_name': scene_name})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/vertices/<vertex_id>', methods=['PUT'])
def update_vertex_global(vertex_id):
    """全局更新vertex（更新所有包含该vertex的路径）"""
    try:
        data = request.json or {}
        scene_name, scene = get_loaded_scene_state(require_paths=True)
        if not scene_name or scene is None:
            return jsonify({'success': False, 'error': '当前没有活动场景'}), 400
        updated_paths = []
        
        for path in scene.get('paths', []):
            updated = False
            for vertex in path.get('vertices', []):
                if vertex.get('id') == vertex_id:
                    if 'x' in data:
                        vertex['x'] = data['x']
                    if 'y' in data:
                        vertex['y'] = data['y']
                    if 'z' in data:
                        vertex['z'] = data['z']
                    if 'type' in data:
                        vertex['type'] = data['type']
                    if 'action' in data:
                        vertex['action'] = data['action']
                    if 'properties' in data:
                        vertex['properties'] = data['properties']
                    updated = True
                    break
            if updated:
                path['updated_at'] = datetime.now().isoformat()
                updated_paths.append(path.get('id'))
        
        if updated_paths:
            touch_scene_metadata(scene, scene_name)
        
        return jsonify({
            'success': True,
            'updated_paths': updated_paths,
            'scene_name': scene_name,
            'message': f'已更新 {len(updated_paths)} 个路径中的vertex {vertex_id}'
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/edges/<edge_id>', methods=['PUT'])
def update_edge_global(edge_id):
    """全局更新edge（更新所有包含该edge的路径）"""
    try:
        data = request.json or {}
        scene_name, scene = get_loaded_scene_state(require_paths=True)
        if not scene_name or scene is None:
            return jsonify({'success': False, 'error': '当前没有活动场景'}), 400
        updated_paths = []
        
        for path in scene.get('paths', []):
            updated = False
            for edge in path.get('edges', []):
                if edge.get('id') == edge_id:
                    for key in ['direction', 'length', 'cost', 'max_speed', 'width', 'action']:
                        if key in data:
                            edge[key] = data[key]
                    updated = True
                    break
            if updated:
                path['updated_at'] = datetime.now().isoformat()
                updated_paths.append(path.get('id'))
        
        if updated_paths:
            touch_scene_metadata(scene, scene_name)
        
        return jsonify({
            'success': True,
            'updated_paths': updated_paths,
            'scene_name': scene_name,
            'message': f'已更新 {len(updated_paths)} 个路径中的edge {edge_id}'
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/vertices/<vertex_id>', methods=['DELETE'])
def delete_vertex_global(vertex_id):
    """全局删除vertex（从所有路径中删除）"""
    try:
        scene_name, scene = get_loaded_scene_state(require_paths=True)
        if not scene_name or scene is None:
            return jsonify({'success': False, 'error': '当前没有活动场景'}), 400
        updated_paths = []
        
        for path in scene.get('paths', []):
            original_vertex_count = len(path.get('vertices', []))
            path['vertices'] = [v for v in path.get('vertices', []) if v.get('id') != vertex_id]
            
            original_edge_count = len(path.get('edges', []))
            path['edges'] = [
                e for e in path.get('edges', [])
                if e.get('from') != vertex_id and e.get('to') != vertex_id
            ]
            
            if len(path['vertices']) < original_vertex_count or len(path['edges']) < original_edge_count:
                path['updated_at'] = datetime.now().isoformat()
                updated_paths.append(path.get('id'))
        
        if updated_paths:
            touch_scene_metadata(scene, scene_name)
        
        return jsonify({
            'success': True,
            'updated_paths': updated_paths,
            'scene_name': scene_name,
            'message': f'已从 {len(updated_paths)} 个路径中删除vertex {vertex_id}'
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/vertices/insert', methods=['POST'])
def insert_vertex_in_edge():
    """在edge中插入vertex"""
    try:
        data = request.json or {}
        edge_id = data.get('edge_id')
        vertex_data = data.get('vertex')
        path_id = data.get('path_id')
        
        if not edge_id or not vertex_data or not path_id:
            return jsonify({'success': False, 'error': '缺少必要参数'}), 400
        
        scene_name, scene = get_loaded_scene_state(require_paths=True)
        if not scene_name or scene is None:
            return jsonify({'success': False, 'error': '当前没有活动场景'}), 400
        
        path_data = None
        for path in scene.get('paths', []):
            if path.get('id') == path_id:
                path_data = path
                break
        if not path_data:
            return jsonify({'success': False, 'error': '路径不存在'}), 404
        
        edge = None
        edge_index = -1
        for i, e in enumerate(path_data.get('edges', [])):
            if e.get('id') == edge_id:
                edge = e
                edge_index = i
                break
        
        if not edge:
            return jsonify({'success': False, 'error': 'Edge不存在'}), 404
        
        path_data.setdefault('vertices', []).append(vertex_data)
        
        import time
        timestamp = int(time.time() * 1000)
        new_edge1_id = f"E{timestamp}{hash(edge['id']) % 1000}"
        new_edge2_id = f"E{timestamp + 1}{hash(edge['id']) % 1000}"
        
        # 创建两个新edges替换原来的edge
        new_edge1 = {
            'id': new_edge1_id,
            'from': edge['from'],
            'to': vertex_data['id'],
            'direction': edge.get('direction', 'bidirectional'),
            'length': data.get('length1', 0),
            'cost': data.get('cost1', 0),
            'max_speed': edge.get('max_speed', 1.5),
            'width': edge.get('width', 0.6),
            'action': edge.get('action')
        }
        
        new_edge2 = {
            'id': new_edge2_id,
            'from': vertex_data['id'],
            'to': edge['to'],
            'direction': edge.get('direction', 'bidirectional'),
            'length': data.get('length2', 0),
            'cost': data.get('cost2', 0),
            'max_speed': edge.get('max_speed', 1.5),
            'width': edge.get('width', 0.6),
            'action': edge.get('action')
        }
        
        # 替换edge
        path_edges = path_data.setdefault('edges', [])
        path_edges[edge_index] = new_edge1
        path_edges.insert(edge_index + 1, new_edge2)
        
        path_data['updated_at'] = datetime.now().isoformat()
        touch_scene_metadata(scene, scene_name)
        
        return jsonify({
            'success': True,
            'path': path_data,
            'scene_name': scene_name,
            'message': f'已在edge {edge_id} 中插入vertex {vertex_data["id"]}'
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/agvs', methods=['GET'])
def get_agvs():
    """获取所有AGV状态"""
    agv_list = []
    for agv in agv_states.values():
        # normalize_agv_current_task is handled inside AGV object logic mostly, 
        # or we can check it before serialization if needed.
        # But better: relying on AGV.to_dict()
        agv_list.append(agv.to_dict())
    return jsonify({'success': True, 'agvs': agv_list})


@app.route('/api/agvs/<agv_id>', methods=['GET'])
def get_agv(agv_id):
    """获取指定AGV状态"""
    if agv_id not in agv_states:
        return jsonify({'success': False, 'error': 'AGV不存在'}), 404
    agv = agv_states[agv_id]
    return jsonify({'success': True, 'agv': agv.to_dict()})


@app.route('/api/agvs', methods=['POST'])
def create_agv_api():
    """创建AGV"""
    try:
        data = request.json
        agv_id = data.get('id') or str(uuid.uuid4())

        default_length = 0.7
        default_width = 0.5
        length = float(data.get('length', data.get('dimensions', {}).get('length', default_length)) if isinstance(data.get('dimensions', {}), dict) else data.get('length', default_length))
        width = float(data.get('width', data.get('dimensions', {}).get('width', default_width)) if isinstance(data.get('dimensions', {}), dict) else data.get('width', default_width))
        max_speed = parse_positive_float(data.get('max_speed'), 1.0)
        dimensions = {
            'length': length,
            'width': width
        }
        
        agv_data = {
            'id': agv_id,
            'name': data.get('name', f'AGV_{agv_id[:8]}'),
            'position': data.get('position', {'x': 0, 'y': 0, 'z': 0}),
            'orientation': data.get('orientation', 0),
            'status': data.get('status', 'idle'),  # idle, moving, charging, error
            'battery': data.get('battery', 100),
            'current_path': data.get('current_path'),
            'current_task': data.get('current_task'),
            'length': length,
            'width': width,
            'dimensions': dimensions,
            'max_speed': max_speed,
            'created_at': datetime.now().isoformat(),
            'updated_at': datetime.now().isoformat()
        }
        
        # 如果提供了battery_config,则添加到agv_data中
        if 'battery_config' in data and data['battery_config'] is not None:
            agv_data['battery_config'] = data['battery_config']
        
        agv_states[agv_id] = create_agv(agv_id, agv_data, vda5050_client, _on_agv_state_update)

        # 同步更新场景缓存中的AGV数据
        scene_name = current_scene_name
        if scene_name:
            cached_scene = get_cached_scene(scene_name)
            if cached_scene is not None:
                scene_agvs = cached_scene.get('agvs', [])
                # 检查是否已存在
                agv_exists = False
                for scene_agv in scene_agvs:
                    if scene_agv.get('id') == agv_id:
                        scene_agv.update(agv_states[agv_id].to_dict())
                        agv_exists = True
                        break
                if not agv_exists:
                    scene_agvs.append(agv_states[agv_id].to_dict())
                cached_scene['agvs'] = scene_agvs
                touch_scene_metadata(cached_scene, scene_name)

        persist_agv_config(agv_states[agv_id])
        
        return jsonify({'success': True, 'agv': agv_states[agv_id].to_dict()})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/agvs/<agv_id>', methods=['PUT'])
def update_agv(agv_id):
    """更新AGV状态"""
    try:
        if agv_id not in agv_states:
            return jsonify({'success': False, 'error': 'AGV不存在'}), 404
        
        data = request.json
        agv = agv_states[agv_id]

        # 更新字段
        if 'position' in data:
            agv.position = data['position']
        if 'orientation' in data:
            agv.orientation = data['orientation']
        if 'status' in data:
            agv.status = data['status']
        if 'battery' in data:
            agv.battery = data['battery']
        if 'current_path' in data:
            agv.current_path = data['current_path']
        if 'current_task' in data:
            agv.current_task = data['current_task']
        if 'name' in data:
            agv.name = data['name']
        if 'max_speed' in data:
            agv.max_speed = parse_positive_float(data['max_speed'], agv.max_speed)

        length = data.get('length')
        width = data.get('width')
        if isinstance(data.get('dimensions'), dict):
            length = data['dimensions'].get('length', length)
            width = data['dimensions'].get('width', width)

        if length is not None:
            agv.length = float(length)
        if width is not None:
            agv.width = float(width)
        if length is not None or width is not None:
            agv.dimensions = {
                'length': agv.length,
                'width': agv.width
            }
        
        # 更新电耗配置
        if 'battery_config' in data:
            battery_config_data = data['battery_config']
            # 如果传入null或空对象,表示清除AGV自己的配置,使用全局配置
            if battery_config_data is None or (isinstance(battery_config_data, dict) and not battery_config_data):
                agv.battery_config = None
            elif isinstance(battery_config_data, dict):
                # 验证并设置电耗配置
                agv.battery_config = {
                    'chargeRate': float(battery_config_data.get('chargeRate', 1.0)),
                    'idleConsumption': float(battery_config_data.get('idleConsumption', 0.1)),
                    'workingConsumption': float(battery_config_data.get('workingConsumption', 0.5))
                }
        
        agv.updated_at = datetime.now().isoformat()

        # 同步更新场景缓存中的AGV数据
        scene_name = current_scene_name
        if scene_name:
            cached_scene = get_cached_scene(scene_name)
            if cached_scene is not None:
                # 更新场景缓存中的AGV数据
                scene_agvs = cached_scene.get('agvs', [])
                agv_updated = False
                for scene_agv in scene_agvs:
                    if scene_agv.get('id') == agv_id:
                        scene_agv.update(agv.to_dict())
                        agv_updated = True
                        break
                if not agv_updated:
                    # 如果场景缓存中没有这个AGV，添加它
                    scene_agvs.append(agv.to_dict())
                cached_scene['agvs'] = scene_agvs
                touch_scene_metadata(cached_scene, scene_name)

        # 不自动保存AGV配置，只在创建时保存
        # persist_agv_config(agv)
        
        return jsonify({'success': True, 'agv': agv.to_dict()})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/agvs/<agv_id>', methods=['DELETE'])
def delete_agv(agv_id):
    """删除AGV"""
    if agv_id not in agv_states:
        return jsonify({'success': False, 'error': 'AGV不存在'}), 404
    
    del agv_states[agv_id]
    
    # 同步更新场景缓存中的AGV数据
    scene_name = current_scene_name
    if scene_name:
        cached_scene = get_cached_scene(scene_name)
        if cached_scene is not None:
            scene_agvs = cached_scene.get('agvs', [])
            cached_scene['agvs'] = [a for a in scene_agvs if a.get('id') != agv_id]
            touch_scene_metadata(cached_scene, scene_name)
    
    return jsonify({'success': True})


@app.route('/api/scenes', methods=['GET'])
def get_scenes():
    """获取场景列表"""
    return jsonify({'success': True, 'scenes': list_scenes()})


@app.route('/api/scenes', methods=['POST'])
def create_or_update_scene():
    """创建或覆盖场景（不自动保存，需要显式调用保存接口）"""
    try:
        data = request.json or {}
        name = data.get('name')
        if not name:
            return jsonify({'success': False, 'error': '缺少场景名称'}), 400
        
        # 如果该场景正在仿真中，不允许修改
        if is_simulation_active(name):
            return jsonify({'success': False, 'error': '场景正在仿真中，无法修改'}), 400
        
        scene = load_scene_data(name, use_cache_if_active=False)
        if 'paths' in data:
            scene['paths'] = data['paths']
        if 'agvs' in data:
            scene['agvs'] = data['agvs']
        if 'tasks' in data:
            scene['tasks'] = data['tasks']
        if 'actionConfigs' in data:
            scene['actionConfigs'] = data['actionConfigs']
        if 'batteryConfig' in data:
            scene['batteryConfig'] = data['batteryConfig']
        # 不自动保存，只更新内存缓存
        scene['name'] = name
        scene.setdefault('created_at', datetime.now().isoformat())
        scene['updated_at'] = datetime.now().isoformat()
        set_scene_cache(name, scene)
        return jsonify({'success': True, 'scene': scene, 'message': '场景已更新（未保存到文件，请点击保存按钮）'})
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/scenes/<scene_name>', methods=['GET'])
def get_scene(scene_name):
    """获取指定场景"""
    try:
        cached_scene = get_cached_scene(scene_name)
        # 优先从缓存读取（如果存在），这样可以获取到最新生成的任务等数据
        if cached_scene is not None:
            scene = cached_scene
        else:
            scene = load_scene_data(scene_name, use_cache_if_active=False)
            if not is_simulation_active(scene_name):
                sync_agv_state_from_scene(scene)
            set_scene_cache(scene_name, scene)
        return jsonify({'success': True, 'scene': scene})
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/scenes/<scene_name>', methods=['PUT'])
def update_scene(scene_name):
    """更新场景内容（不自动保存，需要显式调用保存接口）"""
    try:
        # 如果该场景正在仿真中，不允许修改
        if is_simulation_active(scene_name):
            return jsonify({'success': False, 'error': '场景正在仿真中，无法修改'}), 400
        
        data = request.json or {}
        cached_scene = get_cached_scene(scene_name)
        if cached_scene is not None:
            scene = cached_scene.copy()
        else:
            scene = load_scene_data(scene_name, use_cache_if_active=False)
        
        if 'paths' in data:
            scene['paths'] = data['paths']
        if 'agvs' in data:
            scene['agvs'] = data['agvs']
        if 'tasks' in data:
            scene['tasks'] = data['tasks']
        if 'actionConfigs' in data:
            scene['actionConfigs'] = data['actionConfigs']
        if 'batteryConfig' in data:
            scene['batteryConfig'] = data['batteryConfig']
        # 不自动保存，只更新内存缓存
        scene['name'] = scene_name
        scene.setdefault('created_at', datetime.now().isoformat())
        scene['updated_at'] = datetime.now().isoformat()
        set_scene_cache(scene_name, scene)
        return jsonify({'success': True, 'scene': scene, 'message': '场景已更新（未保存到文件，请点击保存按钮）'})
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/scenes/<scene_name>/maps', methods=['GET'])
def get_scene_maps(scene_name):
    """获取场景地图配置"""
    try:
        scene_dir = get_scene_directory(scene_name)
        maps = {}
        if os.path.exists(scene_dir):
            for entry in os.listdir(scene_dir):
                subdir = os.path.join(scene_dir, entry)
                if os.path.isdir(subdir):
                    map_yaml = os.path.join(subdir, 'map.yaml')
                    map_png = os.path.join(subdir, 'map.png')
                    if os.path.exists(map_yaml) and os.path.exists(map_png):
                        info = parse_map_yaml(map_yaml)
                        maps[entry] = {
                            'image': f'/api/scenes/{scene_name}/assets/{entry}/map.png',
                            'origin': info['origin'],
                            'resolution': info['resolution'],
                            'floor': entry  # 使用文件夹名作为楼层标识
                        }
        return jsonify({'success': True, 'maps': maps})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/scenes/<scene_name>/assets/<path:filename>')
def serve_scene_asset(scene_name, filename):
    """提供场景资源文件"""
    scene_dir = get_scene_directory(scene_name)
    return send_from_directory(scene_dir, filename)


@app.route('/api/scenes/<scene_name>/tasks/generate', methods=['POST'])
def generate_tasks(scene_name):
    """生成随机任务"""
    try:
        data = request.json
        count = int(data.get('count', 5))
        duration = float(data.get('duration', 10)) # minutes
        
        # 获取优先级分布（可选）
        priority_dist = data.get('priority_distribution', {})
        priority_low = priority_dist.get('low', 33)
        priority_medium = priority_dist.get('medium', 34)
        priority_high = priority_dist.get('high', 33)
        
        # 验证优先级分布总和是否为100
        if priority_low + priority_medium + priority_high != 100:
            # 如果不为100，使用随机选择
            priority_dist = None
        
        # 终点数量范围（允许0个终点，最大5个）
        end_count_range = data.get('end_vertex_count_range', {})
        end_min = max(0, min(5, int(end_count_range.get('min', 1))))
        end_max = max(end_min, min(5, int(end_count_range.get('max', end_min))))

        # 优先使用缓存数据，确保包含之前生成的任务
        cached_scene = get_cached_scene(scene_name)
        if cached_scene is not None:
            scene = cached_scene
        else:
            scene = load_scene_data(scene_name, use_cache_if_active=False)
            # 如果缓存中没有，加载后更新缓存
            set_scene_cache(scene_name, scene)
        paths = scene.get('paths', [])
        
        # 收集所有节点
        all_vertices = []
        for path in paths:
            all_vertices.extend(path.get('vertices', []))
            
        if len(all_vertices) < 1:
            return jsonify({'success': False, 'error': '场景中节点数量不足(至少1个)，无法生成任务'}), 400
            
        new_tasks = []
        existing_count = len(scene.get('tasks', []))
        
        # 获取截止时间范围（可选）
        deadline_range = data.get('deadline_range', {})
        deadline_min = deadline_range.get('min', 0)  # 分钟
        deadline_max = deadline_range.get('max', 0)  # 分钟
        use_deadline = deadline_min > 0 and deadline_max > 0 and deadline_min <= deadline_max
        
        for i in range(count):
            # 随机开始时间 (秒)
            start_offset = random.uniform(0, duration * 60)
            # 格式化为 MM:SS
            start_time_str = f"{int(start_offset // 60):02d}:{int(start_offset % 60):02d}"
            
            # 计算截止时间（如果设置了deadline范围）
            deadline_str = ''
            if use_deadline:
                # 随机选择deadline相对于start_time的时间（分钟）
                deadline_offset_minutes = random.uniform(deadline_min, deadline_max)
                deadline_total_seconds = start_offset + deadline_offset_minutes * 60
                deadline_str = f"{int(deadline_total_seconds // 60):02d}:{int(deadline_total_seconds % 60):02d}"
            
            # 随机起点
            start_node = random.choice(all_vertices)
            
            # 随机终点数量
            end_count = random.randint(end_min, end_max)
            end_vertices = []
            if end_count > 0:
                candidates = [v for v in all_vertices if v.get('id') != start_node.get('id')]
                if len(candidates) >= end_count:
                    end_vertices = random.sample(candidates, end_count)
                else:
                    # 候选不足时允许包含起点或重复
                    end_vertices = [random.choice(all_vertices) for _ in range(end_count)]
                end_vertices = [v['id'] for v in end_vertices if v and v.get('id')]
            
            # 根据优先级分布选择优先级
            if priority_dist:
                # 使用加权随机选择
                rand_val = random.randint(1, 100)
                if rand_val <= priority_low:
                    priority = 'low'
                elif rand_val <= priority_low + priority_medium:
                    priority = 'medium'
                else:
                    priority = 'high'
            else:
                # 随机选择
                priority = random.choice(['low', 'medium', 'high'])
                
            task = {
                'id': f"T{datetime.now().strftime('%Y%m%d%H%M%S')}_{i}",
                'name': f'Task-{existing_count + i + 1}',
                'start_vertex': start_node['id'],
                'end_vertex': end_vertices[0] if end_vertices else '',  # 向后兼容：保留单个终点字段
                'end_vertices': end_vertices,  # 新格式：终点数组，可能为空
                'priority': priority,
                'start_time': start_time_str,
                'deadline': deadline_str, 
                'status': 'pending',
                'created_at': datetime.now().isoformat()
            }
            new_tasks.append(task)
            
        # 如果该场景正在仿真中，不允许修改
        if is_simulation_active(scene_name):
            return jsonify({'success': False, 'error': '场景正在仿真中，无法生成任务'}), 400
        
        # 添加到场景
        scene.setdefault('tasks', [])
        scene['tasks'].extend(new_tasks)
        # 不自动保存，只更新内存缓存
        scene['name'] = scene_name
        scene.setdefault('created_at', datetime.now().isoformat())
        scene['updated_at'] = datetime.now().isoformat()
        set_scene_cache(scene_name, scene)
        
        # 返回新生成的任务和完整的场景数据，方便前端直接更新
        return jsonify({
            'success': True, 
            'tasks': new_tasks, 
            'scene': scene,  # 返回完整场景数据，前端可以直接使用
            'message': '任务已生成（未保存到文件，请点击保存按钮）'
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/simulate/move', methods=['POST'])
def simulate_move():
    """模拟AGV移动"""
    try:
        data = request.json
        agv_id = data.get('agv_id')
        target_position = data.get('target_position')
        
        if not agv_id or not target_position:
            return jsonify({'success': False, 'error': '缺少必要参数'}), 400
        
        if agv_id not in agv_states:
            return jsonify({'success': False, 'error': f'AGV {agv_id} 不存在'}), 404
        
        # 更新AGV位置
        agv = agv_states[agv_id]
        agv.position = target_position
        agv.status = 'moving'
        agv.updated_at = datetime.now().isoformat()
        
        return jsonify({'success': True, 'agv': agv.to_dict()})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== 仿真接口 ====================

@app.route('/api/scenes/<scene_name>/tasks/<task_id>/submit', methods=['POST'])
def submit_task(scene_name, task_id):
    """提交任务（RESTful接口）"""
    try:
        # 如果仿真运行中，直接使用内存缓存（仿真开始后已经加载了场景）
        if is_simulation_active(scene_name):
            cached_scene = get_cached_scene(scene_name)
            if cached_scene is None:
                scene = load_scene_data(scene_name)
                set_scene_cache(scene_name, scene)
            else:
                scene = cached_scene
        else:
            # 仿真未运行时，从文件加载并同步AGV状态
            scene = load_scene_data(scene_name)
            sync_agv_state_from_scene(scene)
        
        # 更新任务状态
        task_updated = False
        for t in scene.get('tasks', []):
            if t['id'] == task_id:
                t['status'] = 'submitted'
                task_updated = True
                break
        
        if not task_updated:
            return jsonify({'success': False, 'error': '任务不存在'}), 404
        
        # 不自动保存，只更新内存缓存
        scene['name'] = scene_name
        scene.setdefault('created_at', datetime.now().isoformat())
        scene['updated_at'] = datetime.now().isoformat()
        set_scene_cache(scene_name, scene)
        
        return jsonify({'success': True, 'message': '任务已提交'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/simulation/paths', methods=['GET'])
def get_sim_paths():
    """获取算法计算的所有AGV路径（RESTful接口）"""
    paths = {}
    for agv_id, agv in agv_states.items():
        if agv.edgeStates:
            paths[agv_id] = agv.edgeStates
    return jsonify({'success': True, 'paths': paths})


@app.route('/api/simulation/start', methods=['POST'])
def start_simulation():
    """开始仿真（手动激活）"""
    try:
        data = request.json or {}
        scene_name = data.get('scene_name')
        speed = data.get('speed')
        if not scene_name:
            return jsonify({'success': False, 'error': '缺少场景名称'}), 400
            
        mark_simulation_active(scene_name)
        if speed is not None:
            set_scene_sim_speed(scene_name, speed)
            
        return jsonify({'success': True, 'message': f'场景 {scene_name} 仿真已激活'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/simulation/pause', methods=['POST'])
def pause_simulation():
    """暂停仿真"""
    global simulation_paused, algorithm
    try:
        data = request.json or {}
        scene_name = data.get('scene_name')
        if not scene_name:
            return jsonify({'success': False, 'error': '缺少场景名称'}), 400
        
        if active_scene_name == scene_name:
            simulation_paused = True
            # 同步算法线程的暂停状态
            if algorithm and hasattr(algorithm, 'set_paused'):
                algorithm.set_paused(True)
            
        return jsonify({'success': True, 'message': f'场景 {scene_name} 仿真已暂停'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/simulation/resume', methods=['POST'])
def resume_simulation():
    """恢复仿真"""
    global simulation_paused, algorithm
    try:
        data = request.json or {}
        scene_name = data.get('scene_name')
        speed = data.get('speed')
        if not scene_name:
            return jsonify({'success': False, 'error': '缺少场景名称'}), 400
            
        if active_scene_name == scene_name:
            simulation_paused = False
            # 同步算法线程的暂停状态
            if algorithm and hasattr(algorithm, 'set_paused'):
                algorithm.set_paused(False)
        if speed is not None:
            set_scene_sim_speed(scene_name, speed)
            
        return jsonify({'success': True, 'message': f'场景 {scene_name} 仿真已恢复'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/simulation/speed', methods=['POST'])
def update_simulation_speed():
    """设置当前场景的仿真倍速"""
    try:
        data = request.json or {}
        scene_name = data.get('scene_name')
        speed = data.get('speed')
        if not scene_name:
            return jsonify({'success': False, 'error': '缺少场景名称'}), 400
        if speed is None:
            return jsonify({'success': False, 'error': '缺少倍速参数'}), 400
        if active_scene_name and active_scene_name != scene_name:
            return jsonify({'success': False, 'error': '该场景未在运行'}), 400
        effective_speed = set_scene_sim_speed(scene_name, speed)
        return jsonify({'success': True, 'speed': effective_speed})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/simulation/reset', methods=['POST'])
def reset_simulation():
    """重置仿真状态（停止仿真后重置场景）"""
    global active_scene_name, simulation_paused, current_scene_name, current_scene_cache, current_sim_speed, algorithm, current_sim_time
    try:
        data = request.json or {}
        scene_name = data.get('scene_name')
        clear_all = data.get('clear_all', False)
        
        if clear_all:
            active_scene_name = None
            simulation_paused = False
            current_scene_name = None
            current_scene_cache = {}
            current_sim_speed = DEFAULT_SIM_SPEED
            current_sim_time = 0.0
            agv_states.clear()
            # 保留日志，或者也清除？通常日志可以保留
            # simulation_logs.clear() 
            
            # 同步算法线程的暂停状态
            if algorithm and hasattr(algorithm, 'set_paused'):
                algorithm.set_paused(False)
            
            if algorithm:
                algorithm.reset()
            
            print("已完全重置仿真环境（Backend State Cleared）")
            return jsonify({'success': True, 'message': '仿真环境已完全重置'})

        if scene_name:
            if active_scene_name == scene_name:
                active_scene_name = None
                simulation_paused = False
                current_sim_speed = DEFAULT_SIM_SPEED
                current_sim_time = 0.0
                # 同步算法线程的暂停状态
                if algorithm and hasattr(algorithm, 'set_paused'):
                    algorithm.set_paused(False)
            if current_scene_name == scene_name:
                current_scene_name = None
                current_scene_cache = {}
        
        # 重置所有AGV状态
        for agv in agv_states.values():
            agv.status = 'idle'
            agv.current_task = None
            agv.clear_paths_and_reset()
        
        # 清除调度器的分配和路径
        if algorithm:
            algorithm.reset()
        
        # 如果指定了场景，重置任务状态（不保存到文件，场景用于反复测试）
        if scene_name:
            scene = load_scene_data(scene_name, use_cache_if_active=False)
            # 重置所有任务状态为pending（包括已完成的任务，以便反复测试）
            for task in scene.get('tasks', []):
                task['status'] = 'pending'
                task.pop('agv_id', None)
                task.pop('completed_at_sim', None)
                task.pop('completed_at', None)
                task.pop('current_end_index', None)
            
            # 重置场景中的AGV位置到初始状态
            scene_file_data = load_scene_data(scene_name, use_cache_if_active=False)
            for file_agv in scene_file_data.get('agvs', []):
                agv_id = file_agv.get('id')
                if agv_id and agv_id in agv_states:
                    agv = agv_states[agv_id]
                    # 恢复初始位置和状态
                    agv.position = file_agv.get('position', {'x': 0, 'y': 0, 'z': 0})
                    agv.orientation = file_agv.get('orientation', 0)
                    agv.status = 'idle'
                    agv.current_task = None
                    agv.battery = float(file_agv.get('battery', 100.0))  # 恢复初始电量
                    agv.max_speed = parse_positive_float(
                        file_agv.get('max_speed'),
                        agv.max_speed
                    )
                    agv.clear_paths_and_reset()

            # 不保存场景，场景文件应该保持不变，用于反复测试算法
            # 只在内存中更新，下次加载时会从文件重新加载原始状态
        
        return jsonify({'success': True, 'message': '仿真已重置'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/scenes/<scene_name>/save', methods=['POST'])
def save_scene_explicit(scene_name):
    """显式保存场景（只有通过此接口才能保存场景到文件）"""
    try:
        # 如果该场景正在仿真中，不允许保存
        if is_simulation_active(scene_name):
            return jsonify({'success': False, 'error': '场景正在仿真中，无法保存'}), 400
        
        cached_scene = get_cached_scene(scene_name)
        scene = cached_scene if cached_scene is not None else load_scene_data(scene_name, use_cache_if_active=False)
        
        # 强制保存到文件
        scene = save_scene_data(scene_name, scene, skip_if_simulating=False, force_save=True)
        return jsonify({'success': True, 'message': '场景已保存', 'scene': scene})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/tasks/<task_id>/status', methods=['PUT'])
def update_task_status(task_id):
    """更新任务状态（RESTful接口）"""
    try:
        data = request.json
        status = data.get('status') # pending, running, completed
        scene_name = data.get('scene_name') # 需要知道场景
        
        if not scene_name:
            return jsonify({'success': False, 'error': '缺少场景名称'}), 400
        
        # 如果仿真运行中，使用内存缓存；否则从文件加载
        if is_simulation_active(scene_name):
            cached_scene = get_cached_scene(scene_name)
            if cached_scene is None:
                scene = load_scene_data(scene_name)
                set_scene_cache(scene_name, scene)
            else:
                scene = cached_scene
        else:
            scene = load_scene_data(scene_name)
        
        updated = False
        for t in scene.get('tasks', []):
            if t['id'] == task_id:
                t['status'] = status
                updated = True
                break
        
        if not updated:
            return jsonify({'success': False, 'error': '任务不存在'}), 404
        
        # 不自动保存，只更新内存缓存
        if is_simulation_active(scene_name):
            set_scene_cache(scene_name, scene)
        else:
            scene['name'] = scene_name
            scene.setdefault('created_at', datetime.now().isoformat())
            scene['updated_at'] = datetime.now().isoformat()
            set_scene_cache(scene_name, scene)
            
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/simulation/stats', methods=['GET'])
def get_sim_stats():
    """获取仿真统计数据"""
    try:
        scene_name = request.args.get('scene_name')
        if not scene_name:
            return jsonify({'success': False}), 400
            
        scene = load_scene_data(scene_name)
        tasks = scene.get('tasks', [])
        total = len(tasks)
        completed_tasks = [t for t in tasks if t.get('status') == 'completed']
        completed = len(completed_tasks)
        
        # 任务状态统计
        status_counts = {}
        for task in tasks:
            status = task.get('status', 'unknown')
            status_counts[status] = status_counts.get(status, 0) + 1
        failed_statuses = ['failed', 'error', 'cancelled']
        failed = sum(status_counts.get(s, 0) for s in failed_statuses)
        pending = status_counts.get('pending', 0) + status_counts.get('submitted', 0)
        running = status_counts.get('running', 0) + status_counts.get('moving_to_pickup', 0) + status_counts.get('moving_to_dropoff', 0)
        
        # 计算超时和提前完成指标
        overdue_count = 0
        total_overdue_time = 0.0
        max_overdue_time = 0.0
        min_overdue_time = None
        
        early_count = 0
        total_early_time = 0.0
        max_early_time = 0.0
        min_early_time = None
        
        def parse_time_to_seconds(t_str):
            if not t_str: return None
            try:
                parts = t_str.split(':')
                if len(parts) == 2:
                    return int(parts[0]) * 60 + int(parts[1])
            except: pass
            return None
        
        stats = {
            'tasks': {
                'total': total,
                'completed': completed,
                'failed': failed,
                'pending': pending,
                'running': running,
                'success_rate': (completed / total * 100) if total > 0 else 0,
                'failure_rate': (failed / total * 100) if total > 0 else 0
            },
            'timing': {
                'overdue': {
                    'count': 0,
                    'rate': 0,
                    'avg': 0,
                    'max': 0,
                    'min': 0
                },
                'early': {
                    'count': 0,
                    'rate': 0,
                    'avg': 0,
                    'max': 0,
                    'min': 0
                }
            }
        }
        
        # 尝试计算（如果数据存在）
        valid_completion_count = 0
        for t in completed_tasks:
            # 我们需要仿真时间下的完成时间
            # 这里的 completed_at_sim 应该是仿真器运行时的秒数
            done_time = t.get('completed_at_sim') 
            deadline_str = t.get('deadline')
            # 打印任务信息
            print(f"任务信息: {t}")
            print(f"完成时间: {done_time}")
            print(f"截止时间: {deadline_str}")
            
            if done_time is not None and deadline_str:
                deadline = parse_time_to_seconds(deadline_str)
                if deadline is not None:
                    valid_completion_count += 1
                    diff = done_time - deadline
                    
                    if diff > 0: # 超时
                        overdue_count += 1
                        total_overdue_time += diff
                        if diff > max_overdue_time:
                            max_overdue_time = diff
                        if min_overdue_time is None or diff < min_overdue_time:
                            min_overdue_time = diff
                    else: # 提前或准时
                        early_count += 1
                        diff_abs = abs(diff)
                        total_early_time += diff_abs
                        if diff_abs > max_early_time:
                            max_early_time = diff_abs
                        if min_early_time is None or diff_abs < min_early_time:
                            min_early_time = diff_abs
        
        if completed > 0:
            stats['timing']['overdue']['rate'] = (overdue_count / completed * 100)
            stats['timing']['early']['rate'] = (early_count / completed * 100)
            
        if overdue_count > 0:
            stats['timing']['overdue']['count'] = overdue_count
            stats['timing']['overdue']['avg'] = total_overdue_time / overdue_count
            stats['timing']['overdue']['max'] = max_overdue_time
            stats['timing']['overdue']['min'] = min_overdue_time if min_overdue_time is not None else 0
            
        if early_count > 0:
            stats['timing']['early']['count'] = early_count
            stats['timing']['early']['avg'] = total_early_time / early_count
            stats['timing']['early']['max'] = max_early_time
            stats['timing']['early']['min'] = min_early_time if min_early_time is not None else 0

        return jsonify({
            'success': True,
            'stats': stats
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/logs', methods=['GET'])
def get_logs():
    """获取仿真日志"""
    limit = int(request.args.get('limit', 100))
    return jsonify({'success': True, 'logs': simulation_logs[-limit:]})

@app.route('/api/logs', methods=['POST'])
def create_log():
    """创建日志条目（RESTful接口）"""
    try:
        data = request.json
        log_entry = {
            'timestamp': datetime.now().isoformat(),
            'level': data.get('level', 'INFO'),
            'message': data.get('message', ''),
            'source': data.get('source', 'External')
        }
        simulation_logs.append(log_entry)
        # Keep log size manageable
        if len(simulation_logs) > 1000:
            simulation_logs.pop(0)
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# ==================== 静态文件服务 ====================
@app.route('/static/<path:path>')
def serve_static(path):
    """提供静态文件"""
    return send_from_directory('static', path)

@app.route('/<path:path>')
def serve_root(path):
    """提供根目录文件（地图等）"""
    return send_from_directory('.', path)


if __name__ == '__main__':
    import argparse
    
    # 解析命令行参数
    parser = argparse.ArgumentParser(description='AGV仿真器后端服务')
    parser.add_argument('--mqtt-broker', type=str, default=None,
                       help='VDA5050 MQTT broker地址 (默认: 从环境变量或配置读取)')
    parser.add_argument('--mqtt-port', type=int, default=None,
                       help='VDA5050 MQTT broker端口 (默认: 1883)')
    parser.add_argument('--manufacturer', type=str, default=None,
                       help='VDA5050制造商名称 (默认: AGV_Simulator)')
    parser.add_argument('--enable-real-agv', action='store_true',
                       help='启用真实AGV模式（需要MQTT连接）')
    args = parser.parse_args()
    
    print('=' * 60)
    print('AGV仿真器后端服务启动')
    print('=' * 60)
    print(f'访问地址: http://localhost:{config["server"]["port"]}')
    print(f'场景目录: {SCENE_DIR}')
    
    # 初始化VDA5050 MQTT客户端（如果启用真实AGV模式）
    # 在Flask debug模式下，避免在reloader子进程中重复初始化
    if args.enable_real_agv:
        # 检查是否在Flask reloader子进程中
        is_reloader = os.environ.get('WERKZEUG_RUN_MAIN') != 'true' and config['server']['debug']
        
        if not is_reloader:
            broker_host = args.mqtt_broker or VDA5050_MQTT_BROKER
            broker_port = args.mqtt_port or VDA5050_MQTT_PORT
            manufacturer = args.manufacturer or VDA5050_MANUFACTURER
            
            print(f'VDA5050 MQTT配置:')
            print(f'  Broker: {broker_host}:{broker_port}')
            print(f'  制造商: {manufacturer}')
            print(f'  真实AGV模式: {"启用" if args.enable_real_agv else "禁用（仅仿真）"}')
            
            if args.enable_real_agv:
                if init_vda5050_client(broker_host, broker_port, manufacturer):
                    print('✓ VDA5050 MQTT客户端已连接')
                else:
                    print('✗ VDA5050 MQTT客户端连接失败，真实AGV功能不可用')
    
    print('=' * 60)
    print('API接口:')
    print('  GET    /api/config         - 获取配置')
    print('  GET    /api/paths          - 获取所有路径')
    print('  GET    /api/paths/<id>     - 获取指定路径')
    print('  POST   /api/paths          - 保存路径')
    print('  PUT    /api/paths/<id>     - 更新路径')
    print('  DELETE /api/paths/<id>     - 删除路径')
    print('  GET    /api/agvs           - 获取所有AGV')
    print('  GET    /api/agvs/<id>      - 获取指定AGV')
    print('  POST   /api/agvs           - 创建AGV')
    print('  PUT    /api/agvs/<id>      - 更新AGV状态')
    print('  DELETE /api/agvs/<id>      - 删除AGV')
    print('  POST   /api/simulate/move  - 模拟AGV移动')
    print('  GET    /api/logs           - 获取日志')
    print('  POST   /api/logs           - 创建日志条目')
    print('  POST   /api/scenes/<scene>/tasks/<task_id>/submit - 提交任务')
    print('  PUT    /api/tasks/<task_id>/status - 更新任务状态')
    print('  POST   /api/simulation/reset - 重置仿真状态')
    print('  POST   /api/scenes/<scene_name>/save - 显式保存场景')
    print('=' * 60)
    
    # 初始化调度器
    def log_callback(message, level='INFO'):
        log_entry = {
            'timestamp': datetime.now().isoformat(),
            'level': level,
            'message': message,
            'source': 'Scheduler'
        }
        simulation_logs.append(log_entry)
        if len(simulation_logs) > 1000:
            simulation_logs.pop(0)
        print(f"[Scheduler] {message}")

    # Enable MAPF debug mode to get detailed path planning logs
    # Set to True to see detailed debugging information for path planning failures
    MAPF_DEBUG_MODE = True
    algorithm = ThreadedAlgorithm(log_callback, debug_mapf=MAPF_DEBUG_MODE)

    # 启动调度器 (仅在主进程或非Debug模式下启动)
    if not config['server']['debug'] or os.environ.get('WERKZEUG_RUN_MAIN') == 'true':
        print('启动仿真循环线程...')
        sim_thread = threading.Thread(target=run_simulation_loop, daemon=True)
        sim_thread.start()

    # 禁用 Werkzeug 的请求日志
    log = logging.getLogger('werkzeug')
    log.setLevel(logging.ERROR)

    app.run(
        host=config['server']['host'],
        port=config['server']['port'],
        debug=config['server']['debug']
    )
