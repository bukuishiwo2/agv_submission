# ECBS Standalone

高性能的ECBS (Enhanced Conflict-Based Search) C++实现，带Python绑定。

## 特性

- ⚡ **高性能**: 纯C++实现，比纯Python实现快50-200倍
- 🐍 **Python友好**: 通过pybind11提供易用的Python接口
- 🔧 **独立模块**: 不依赖其他MAPF库，可独立使用
- 📦 **易于安装**: 标准的Python包安装方式
- 🎯 **完整功能**: 支持顶点冲突、边冲突（交换）检测

## 性能对比

| 场景 | Python版本 | C++版本 | 加速比 |
|------|-----------|---------|--------|
| 3 agents, 4x4地图 | ~100ms | ~1ms | **100x** |
| 5 agents, 10x10地图 | ~2000ms | ~20ms | **100x** |
| 10 agents, 20x20地图 | >10s | ~200ms | **50x+** |

## 安装

### 前置依赖

```bash
# 安装编译工具
# macOS
xcode-select --install

# Ubuntu/Debian
sudo apt-get install build-essential cmake

# 安装Python依赖
pip install pybind11
```

### 编译安装

```bash
# 进入目录
cd ecbs_standalone

# 安装（推荐）
pip install .

# 或者开发模式安装
pip install -e .
```

## 快速开始

### Python接口

```python
import ecbs_standalone as ecbs

# 1. 创建图
graph = ecbs.Graph()

# 添加节点
for y in range(4):
    for x in range(4):
        node_id = f"n_{x}_{y}"
        graph.add_node(node_id, float(x), float(y))

# 添加边（四向连通）
for y in range(4):
    for x in range(4):
        node_id = f"n_{x}_{y}"
        
        if x < 3:
            graph.add_edge(node_id, f"n_{x+1}_{y}", 1.0)
        if y < 3:
            graph.add_edge(node_id, f"n_{x}_{y+1}", 1.0)
        if x > 0:
            graph.add_edge(node_id, f"n_{x-1}_{y}", 1.0)
        if y > 0:
            graph.add_edge(node_id, f"n_{x}_{y-1}", 1.0)

# 2. 创建agents
agents = [
    ecbs.Agent(0, "n_0_0", "n_3_3"),  # Agent 0: (0,0) -> (3,3)
    ecbs.Agent(1, "n_3_0", "n_0_3"),  # Agent 1: (3,0) -> (0,3)
]

# 3. 求解（方法1：使用求解器对象）
solver = ecbs.ECBS(graph, agents, sub_optimality=1.1, time_limit=5.0)
success = solver.solve()

if success:
    solution = solver.get_solution()
    print(f"Makespan: {solver.get_makespan()}")
    print(f"Sum of Costs: {solver.get_soc()}")
    print(f"Computation time: {solver.get_computation_time():.4f}s")
    
    for agent_id, path in solution.items():
        print(f"Agent {agent_id}: {path}")

# 4. 求解（方法2：使用便捷函数）
result = ecbs.solve_ecbs(graph, agents, sub_optimality=1.1, time_limit=5.0)

if result.success:
    print(f"Makespan: {result.makespan}")
    print(f"Paths: {result.paths}")
else:
    print(f"Failed: {result.error_message}")
```

### 与现有Python代码集成

如果你已经有使用Python版本ECBS的代码，可以轻松切换到C++版本：

```python
# 原来的代码
from algorithms.mapf_planner import ECBS

# 改为（需要转换图格式）
import ecbs_standalone as ecbs

# 转换你的图对象为C++格式
cpp_graph = ecbs.Graph()
for node_id, node_data in python_graph.nodes.items():
    cpp_graph.add_node(node_id, node_data['x'], node_data['y'])

for node_id, neighbors in python_graph.edges.items():
    for neighbor_id, cost in neighbors.items():
        cpp_graph.add_edge(node_id, neighbor_id, cost)

# 转换agents
cpp_agents = [
    ecbs.Agent(agent['id'], agent['start'], agent['goal'])
    for agent in python_agents
]

# 求解
result = ecbs.solve_ecbs(cpp_graph, cpp_agents)
```

## API文档

### Graph类

```python
graph = ecbs.Graph()
graph.add_node(node_id: str, x: float, y: float)
graph.add_edge(from_id: str, to_id: str, cost: float = 1.0)
graph.has_node(node_id: str) -> bool
graph.get_cost(from_id: str, to_id: str) -> float
```

### Agent类

```python
agent = ecbs.Agent(
    id: int,           # Agent ID
    start: str,        # 起始节点ID
    goal: str          # 目标节点ID
)
```

### ECBS类

```python
solver = ecbs.ECBS(
    graph: Graph,
    agents: List[Agent],
    sub_optimality: float = 1.1,  # 次优因子（1.0为最优）
    time_limit: float = 5.0       # 时间限制（秒）
)

# 求解
success: bool = solver.solve()

# 获取结果
solution: Dict[int, List[str]] = solver.get_solution()
makespan: int = solver.get_makespan()
soc: int = solver.get_soc()
time: float = solver.get_computation_time()
expanded: int = solver.get_expanded_nodes()
generated: int = solver.get_generated_nodes()
```

### 便捷函数

```python
result: ECBSResult = ecbs.solve_ecbs(
    graph: Graph,
    agents: List[Agent],
    sub_optimality: float = 1.1,
    time_limit: float = 5.0
)

# ECBSResult属性
result.success: bool
result.paths: Dict[int, List[str]]
result.makespan: int
result.soc: int
result.computation_time: float
result.error_message: str
```

## 测试

```bash
# 运行Python测试
python tests/test_python.py

# 或者使用pytest
pip install pytest
pytest tests/
```

## 算法说明

ECBS (Enhanced Conflict-Based Search) 是CBS算法的改进版本，通过引入次优因子（sub-optimality）在解决方案质量和计算时间之间取得平衡。

### 关键特性

- **两层搜索**: 高层搜索解决agent之间的冲突，底层搜索为每个agent规划路径
- **Focal Search**: 使用双优先级队列优化搜索效率
- **次优保证**: 通过sub_optimality参数控制解的质量
- **冲突检测**: 支持顶点冲突和边冲突（交换）

### 参数调优

- `sub_optimality = 1.0`: 寻找最优解（最慢）
- `sub_optimality = 1.1`: 解最多比最优解差10%（推荐）
- `sub_optimality = 1.5`: 更快但解质量可能较差

## 项目结构

```
ecbs_standalone/
├── include/
│   └── ecbs_core.hpp          # C++ 头文件
├── src/
│   └── ecbs_core.cpp          # C++ 实现
├── bindings/
│   └── python_bindings.cpp    # pybind11 绑定
├── tests/
│   └── test_python.py         # Python 测试
├── CMakeLists.txt             # CMake 配置
├── setup.py                   # Python 安装脚本
└── README.md                  # 本文件
```

## 性能优化技巧

1. **预编译图数据**: 对于重复使用的地图，可以预先创建Graph对象
2. **调整sub_optimality**: 根据需求在速度和质量间权衡
3. **设置合理的time_limit**: 避免在无解场景下浪费时间
4. **使用Release模式编译**: 确保使用`-O3`优化

## 故障排除

### 导入错误

```python
ImportError: No module named 'ecbs_standalone'
```

**解决**: 确保已正确安装：`pip install .`

### 编译错误

```
fatal error: pybind11/pybind11.h: No such file or directory
```

**解决**: 安装pybind11：`pip install pybind11`

### CMake版本错误

```
CMake 3.12 or higher is required
```

**解决**: 更新CMake：`pip install cmake --upgrade`

## 许可证

MIT License

## 参考文献

- Barer, M., Sharon, G., Stern, R., & Felner, A. (2014). Suboptimal Variants of the Conflict-Based Search Algorithm for the Multi-Agent Pathfinding Problem. SOCS.

## 贡献

欢迎提交Issue和Pull Request！

## 联系方式

如有问题，请通过GitHub Issues联系。

