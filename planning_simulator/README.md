## 软件功能概览
- 场景管理：创建、保存多套配送场景，支持独立编辑。  
- 路径绘制：提供节点、边编辑工具，可增删改路径并支持权重设置。  
- AGV 配置：为每个场景定义 AGV 车型、初始状态、约束条件。  
- 任务调度：创建多种任务类型，配置优先级与调度策略。  
- 仿真控制：可调节仿真速度、实时观察 AGV 状态与任务执行。

## 目录结构说明
- `app.py`：系统入口，负责 HTTP 服务、场景加载及仿真调度。  
- `data/scen/`：存放各类场景配置（节点、路径、任务等 JSON 文件）。  
- `static/`：前端静态资源（包含 `js/app-full.js`、样式及图标）。  
- `templates/`：前端页面模板（核心界面 `index.html`）。  
- `simulation/`：仿真逻辑实现，包含 AGV 行为、状态机等模块。  
- `algorithms/`：调度与路径算法（如 `simple.py`、`base.py`）。  
- `common/`：通用工具与数据结构（如图结构 `graph.py`）。  

## 环境与启动
1. 安装依赖：  
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt

   // ecbs 安装
   pip install pybind11
   pip install -e ecbs_standalone
   ```  
   或用conda虚拟环境
2. 启动服务：  
   ```bash
   python app.py
   ```  
3. 浏览器访问 `http://localhost:5000`，即可进入场景配置与仿真界面。

## 操作指南
1. 快捷键在左下角
2. 单击【工具】【数据】栏可保持抽屉展开，再次单击收回
3. 双击Edge或vertex可查看和修改属性
4. 滚轮缩放地图,中键拖动

### 场景配置流程
1. 复制 `data/scen` 目录中的任一场景文件夹，并重命名为目标名称（例如 `swap_pos`）， **删除文件夹下的scene.json文件**。  
2. 在系统中创建一个同名的新场景，确保与上一步的文件夹名称一致。  
3. 使用路径绘制工具完成路线规划。
4. 配置该场景涉及的 AGV，包括车型、起始点与可行驶路径。  
5. 创建需要执行的任务，指定任务类型、起止点及相关参数。  
6. 保存场景，确认所有配置写入并可被后续仿真加载。

### 仿真流程
1. 加载场景
2. 根据需求设置仿真速度，便于观察或加速验证。  
3. 点击开始仿真，系统将按照当前场景与任务配置进行执行。
4. 右侧数据抽屉下，查看AGV状态或任务执行状态。
5. 任务执行完成后，点击【统计数据】，查看任务执行情况。
6. 点击【停止仿真】， 点击【退出场景】，之后可以加载其他测试场景。

### 算法验证
``` 

class ThreadedAlgorithm(BaseAlgorithm):
    def __init__(self, log_cb=None, debug_mapf=False):
        super().__init__(log_cb)
        
        # Communication channels
        self.move_request_queue = queue.Queue()
        self.agv_travel_status = {} # Shared dict
        
        # Components
        self.task_allocator = TaskAllocator(self.move_request_queue, self.agv_travel_status, log_cb)

	# 替换路径规划算法
        #self.path_planner = PathPlanner(self.move_request_queue, self.agv_travel_status, log_cb)
        self.path_planner = MapfPathPlanner(self.move_request_queue, self.agv_travel_status, log_cb)

``` 
实现新的路径规划器，保持对外接口一致，替换当前实现

