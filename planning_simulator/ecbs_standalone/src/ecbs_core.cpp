#include "../include/ecbs_core.hpp"
#include <algorithm>
#include <limits>
#include <cmath>
#include <queue>
#include <set>
#include <unordered_set>
#include <functional>

namespace ecbs_standalone {

// ============================================================================
// Graph 实现
// ============================================================================

void Graph::addNode(const NodeId& id, double x, double y) {
    nodes[id] = Node(id, x, y);
}

void Graph::addEdge(const NodeId& from, const NodeId& to, double cost) {
    if (!hasNode(from) || !hasNode(to)) return;
    
    nodes[from].neighbors.push_back(to);
    edges[from][to] = cost;
}

bool Graph::hasNode(const NodeId& id) const {
    return nodes.find(id) != nodes.end();
}

const Node* Graph::getNode(const NodeId& id) const {
    auto it = nodes.find(id);
    return (it != nodes.end()) ? &(it->second) : nullptr;
}

const std::vector<NodeId>& Graph::getNeighbors(const NodeId& id) const {
    static const std::vector<NodeId> empty;
    auto it = nodes.find(id);
    return (it != nodes.end()) ? it->second.neighbors : empty;
}

double Graph::getCost(const NodeId& from, const NodeId& to) const {
    auto it1 = edges.find(from);
    if (it1 == edges.end()) return std::numeric_limits<double>::infinity();
    
    auto it2 = it1->second.find(to);
    if (it2 == it1->second.end()) return std::numeric_limits<double>::infinity();
    
    return it2->second;
}

std::unordered_map<NodeId, double> Graph::computeHeuristics(const NodeId& goal) const {
    std::unordered_map<NodeId, double> distances;
    
    // 反向BFS从goal开始
    std::queue<NodeId> q;
    distances[goal] = 0.0;
    q.push(goal);
    
    while (!q.empty()) {
        NodeId current = q.front();
        q.pop();
        
        double current_dist = distances[current];
        
        // 遍历所有节点，找到能到达current的节点（反向边）
        for (const auto& [node_id, node] : nodes) {
            if (distances.find(node_id) != distances.end()) continue;
            
            // 检查是否有边 node_id -> current
            auto it = edges.find(node_id);
            if (it != edges.end() && it->second.find(current) != it->second.end()) {
                double edge_cost = it->second.at(current);
                distances[node_id] = current_dist + edge_cost;
                q.push(node_id);
            }
        }
    }
    
    return distances;
}

// ============================================================================
// ECBS 实现
// ============================================================================

ECBS::ECBS(const Graph& graph, const std::vector<Agent>& agents,
           double sub_optimality, double time_limit)
    : graph_(graph), agents_(agents),
      sub_optimality_(sub_optimality), time_limit_(time_limit),
      makespan_(0), soc_(0), solved_(false), computation_time_(0.0),
      expanded_nodes_(0), generated_nodes_(0) {
    
    precomputeHeuristics();
}

void ECBS::precomputeHeuristics() {
    for (const auto& agent : agents_) {
        heuristics_[agent.id] = graph_.computeHeuristics(agent.goal);
    }
}

double ECBS::getHeuristic(AgentId agent_id, const NodeId& node) const {
    auto it1 = heuristics_.find(agent_id);
    if (it1 == heuristics_.end()) return 0.0;
    
    auto it2 = it1->second.find(node);
    if (it2 == it1->second.end()) return std::numeric_limits<double>::infinity();
    
    return it2->second;
}

bool ECBS::overTimeLimit() const {
    auto current = std::chrono::steady_clock::now();
    double elapsed = std::chrono::duration<double>(current - start_time_).count();
    return elapsed > time_limit_;
}

bool ECBS::solve() {
    start_time_ = std::chrono::steady_clock::now();
    solved_ = false;
    
    // 高层搜索的比较函数（使用std::function以支持赋值操作）
    std::function<bool(const HighLevelNodePtr&, const HighLevelNodePtr&)> compareOPEN = 
        [](const HighLevelNodePtr& a, const HighLevelNodePtr& b) {
            return a->lower_bound > b->lower_bound;  // 最小堆
        };
    
    std::function<bool(const HighLevelNodePtr&, const HighLevelNodePtr&)> compareFOCAL = 
        [](const HighLevelNodePtr& a, const HighLevelNodePtr& b) {
            if (a->conflict_count != b->conflict_count)
                return a->conflict_count > b->conflict_count;
            return a->soc > b->soc;
        };
    
    std::priority_queue<HighLevelNodePtr, std::vector<HighLevelNodePtr>,
                       decltype(compareOPEN)> OPEN(compareOPEN);
    std::priority_queue<HighLevelNodePtr, std::vector<HighLevelNodePtr>,
                       decltype(compareFOCAL)> FOCAL(compareFOCAL);
    
    // 初始节点
    HighLevelNodePtr initial = std::make_shared<HighLevelNode>();
    setInitialHighLevelNode(initial);
    
    if (!initial->valid) {
        computation_time_ = std::chrono::duration<double>(
            std::chrono::steady_clock::now() - start_time_).count();
        return false;
    }
    
    OPEN.push(initial);
    FOCAL.push(initial);
    int LB_min = initial->lower_bound;
    
    // 主循环
    while (!OPEN.empty()) {
        if (overTimeLimit()) break;
        
        // 清理无效节点
        while (!OPEN.empty() && !OPEN.top()->valid) {
            OPEN.pop();
        }
        if (OPEN.empty()) break;
        
        // 更新FOCAL列表
        if (LB_min != OPEN.top()->lower_bound) {
            LB_min = OPEN.top()->lower_bound;
            double LB_bound = LB_min * sub_optimality_;
            
            // 清空FOCAL并重建
            std::priority_queue<HighLevelNodePtr, std::vector<HighLevelNodePtr>,
                               decltype(compareFOCAL)> new_FOCAL(compareFOCAL);
            
            std::vector<HighLevelNodePtr> tmp;
            while (!OPEN.empty()) {
                auto top = OPEN.top();
                OPEN.pop();
                if (!top->valid) continue;
                tmp.push_back(top);
                // 如果超过LB_bound，停止（因为OPEN是排序的）
                if (static_cast<double>(top->lower_bound) > LB_bound) break;
                // 在LB_bound内的节点加入FOCAL
                new_FOCAL.push(top);
            }
            
            // 恢复OPEN
            for (const auto& node : tmp) {
                OPEN.push(node);
            }
            // 使用swap而不是move，因为lambda不能赋值
            FOCAL.swap(new_FOCAL);
        }
        
        if (FOCAL.empty()) {
            // 重新同步FOCAL
            double LB_bound = LB_min * sub_optimality_;
            std::priority_queue<HighLevelNodePtr, std::vector<HighLevelNodePtr>,
                               decltype(compareFOCAL)> new_FOCAL(compareFOCAL);
            std::vector<HighLevelNodePtr> tmp;
            
            while (!OPEN.empty()) {
                auto top = OPEN.top();
                OPEN.pop();
                if (!top->valid) continue;
                tmp.push_back(top);
                if (static_cast<double>(top->lower_bound) <= LB_bound) {
                    new_FOCAL.push(top);
                }
            }
            
            for (const auto& node : tmp) {
                OPEN.push(node);
            }
            // 使用swap而不是move，因为lambda不能赋值
            FOCAL.swap(new_FOCAL);
            
            if (FOCAL.empty()) break;
        }
        
        // 从FOCAL中取节点
        HighLevelNodePtr current = FOCAL.top();
        FOCAL.pop();
        current->valid = false;  // 标记为已扩展
        expanded_nodes_++;
        
        // 检查冲突
        auto conflicts = getFirstConflict(current->paths);
        if (conflicts.empty()) {
            // 找到解决方案
            solved_ = true;
            solution_ = current->paths;
            makespan_ = current->makespan;
            soc_ = current->soc;
            break;
        }
        
        // 创建新节点
        for (const auto& constraint : conflicts) {
            Constraints new_constraints = current->constraints;
            new_constraints.push_back(constraint);
            
            HighLevelNodePtr child = std::make_shared<HighLevelNode>();
            child->paths = current->paths;
            child->constraints = new_constraints;
            child->makespan = current->makespan;
            child->soc = current->soc;
            child->conflict_count = current->conflict_count;
            child->lower_bound = current->lower_bound;
            child->f_mins = current->f_mins;
            child->valid = true;
            
            invoke(child, constraint.agent_id);
            
            if (!child->valid) continue;
            
            generated_nodes_++;
            OPEN.push(child);
            if (child->lower_bound <= LB_min * sub_optimality_) {
                FOCAL.push(child);
            }
        }
    }
    
    computation_time_ = std::chrono::duration<double>(
        std::chrono::steady_clock::now() - start_time_).count();
    
    return solved_;
}

void ECBS::setInitialHighLevelNode(HighLevelNodePtr node) {
    Paths paths;
    std::unordered_map<AgentId, int> f_mins;
    
    // 为每个agent生成初始路径
    for (const auto& agent : agents_) {
        Path path = getInitialPath(agent.id, paths);
        if (path.empty()) {
            node->valid = false;
            return;
        }
        
        // 插入路径（对应 paths.insert(i, path)）
        paths[agent.id] = path;
        
        // f_min是路径的makespan（对应 f_mins.push_back(path.size() - 1)）
        f_mins[agent.id] = static_cast<int>(path.size()) - 1;
    }
    
    // 设置高层节点属性
    node->paths = paths;
    node->constraints.clear();
    node->makespan = getMakespan(paths);
    node->soc = getSOC(paths);
    node->conflict_count = countConflicts(paths);  // 对应 paths.countConflict()
    node->f_mins = f_mins;
    node->lower_bound = node->soc;  // 初始下界等于soc
    node->valid = true;
}

Path ECBS::getInitialPath(AgentId agent_id, const Paths& existing_paths) {
    if (agent_id < 0 || agent_id >= static_cast<int>(agents_.size())) {
        return Path();
    }
    
    const Agent& agent = agents_[agent_id];
    const NodeId& start = agent.start;
    const NodeId& goal = agent.goal;
    
    // 如果起点就是终点，直接返回
    if (start == goal) {
        return {start};
    }
    
    // 收集所有agent的目标节点
    std::unordered_set<NodeId> all_goals;
    all_goals.reserve(agents_.size());
    for (const auto& a : agents_) {
        all_goals.insert(a.goal);
    }
    
    Path path;
    path.reserve(100);  // 预分配空间
    path.push_back(start);
    
    NodeId current = start;
    Timestep t = 1;
    int makespan = getMakespan(existing_paths);
    int num_agents = static_cast<int>(agents_.size());
    
    // 贪心搜索
    while (current != goal) {
        const std::vector<NodeId>& neighbors = graph_.getNeighbors(current);
        if (neighbors.empty()) {
            return Path();
        }
        
        // 选择最优邻居
        NodeId best_neighbor = *std::min_element(
            neighbors.begin(), neighbors.end(),
            [&](const NodeId& a, const NodeId& b) -> bool {
                // 优先级1: 启发式距离
                double dist_a = getHeuristic(agent_id, a);
                double dist_b = getHeuristic(agent_id, b);
                if (dist_a != dist_b) {
                    return dist_a < dist_b;
                }
                
                // 优先级2: 避开其他agent（在makespan内）
                if (t <= makespan) {
                    for (int i = 0; i < num_agents; ++i) {
                        if (i == agent_id) continue;
                        
                        auto it = existing_paths.find(i);
                        if (it == existing_paths.end() || it->second.empty()) continue;
                        
                        const Path& other_path = it->second;
                        NodeId v;
                        if (t < static_cast<int>(other_path.size())) {
                            v = other_path[t];
                        } else {
                            v = other_path.back();
                        }
                        
                        if (v == a) return false;
                        if (v == b) return true;
                    }
                }
                
                // 优先级3: 避开其他agent的目标点
                if (a != goal && all_goals.count(a) > 0) return false;
                if (b != goal && all_goals.count(b) > 0) return true;
                
                return false;
            });
        
        path.push_back(best_neighbor);
        current = best_neighbor;
        t++;
        
        // 防止无限循环
        if (t > 100000) {
            return Path();
        }
    }
    
    return path;
}

void ECBS::invoke(HighLevelNodePtr node, AgentId agent_id) {
    auto [path, f_min] = getFocalPath(node, agent_id);
    
    // 无法找到路径
    if (path.empty()) {
        node->valid = false;
        return;
    }
    
    // 计算旧路径的冲突数
    // 对应: h_node->paths.countConflict(id, h_node->paths.get(id))
    int old_conflicts = 0;
    auto it = node->paths.find(agent_id);
    if (it != node->paths.end() && !it->second.empty()) {
        old_conflicts = countPathConflicts(agent_id, it->second, node->paths);
    }
    
    // 创建临时Paths以计算新路径的冲突数
    // 对应: Paths paths = h_node->paths; paths.insert(id, path);
    Paths temp_paths = node->paths;
    temp_paths[agent_id] = path;
    
    // 计算新路径的冲突数
    // 对应: h_node->paths.countConflict(id, paths.get(id))
    int new_conflicts = countPathConflicts(agent_id, path, temp_paths);
    
    // 增量更新冲突计数
    // 对应: h_node->f = h_node->f - old + new
    node->conflict_count = node->conflict_count - old_conflicts + new_conflicts;
    
    // 更新路径
    node->paths = temp_paths;
    
    // 更新makespan和soc
    node->makespan = getMakespan(node->paths);
    node->soc = getSOC(node->paths);
    
    // 更新下界和f_min
    // 对应: h_node->LB = h_node->LB - h_node->f_mins[id] + f_min
    int old_f_min = node->f_mins[agent_id];
    node->lower_bound = node->lower_bound - old_f_min + f_min;
    node->f_mins[agent_id] = f_min;
}

std::pair<Path, int> ECBS::getFocalPath(const HighLevelNodePtr& node, AgentId agent_id) {
    // 找到该agent的所有约束
    Constraints agent_constraints;
    for (const auto& c : node->constraints) {
        if (c.agent_id == agent_id) {
            agent_constraints.push_back(c);
        }
    }
    
    // 找到agent信息
    const Agent* agent = nullptr;
    for (const auto& a : agents_) {
        if (a.id == agent_id) {
            agent = &a;
            break;
        }
    }
    if (!agent) return {Path(), 0};
    
    // 找到最大约束时间（针对目标节点的约束）
    Timestep max_constraint_time = -1;
    for (const auto& c : agent_constraints) {
        if (c.v == agent->goal && !c.is_edge_constraint) {
            max_constraint_time = std::max(max_constraint_time, c.t);
        }
    }
    
    // 更新路径表（排除当前agent）
    updatePathTable(node->paths, agent_id);
    
    // 定义f1和f2函数
    double path_dist = getHeuristic(agent_id, agent->start);
    
    auto f1_value = [this, agent_id, agent, path_dist, max_constraint_time](
        const std::shared_ptr<FocalNode>& n) -> int {
        // h是从当前节点到目标的距离（对应 pathDist(id, n->v)）
        double h = getHeuristic(agent_id, n->v);
        
        // if (pathDist(id) > max_constraint_time) {
        //   f1Value = [&](FocalNode* n) { return n->g + pathDist(id, n->v); };
        // } else {
        //   f1Value = [&](FocalNode* n) {
        //     return std::max(max_constraint_time + 1, n->g + pathDist(id, n->v));
        //   };
        // }
        if (path_dist > max_constraint_time) {
            return static_cast<int>(n->g + h);
        } else {
            return std::max(max_constraint_time + 1, static_cast<int>(n->g + h));
        }
    };
    
    auto f2_value = [this, &node](const std::shared_ptr<FocalNode>& n) -> int {
        if (n->g == 0) return 0;
        
        // 继承父节点的f2值
        int parent_f2 = (n->parent) ? n->parent->f2 : 0;
        int makespan = node->makespan;
        
        // 检查顶点冲突和交换冲突
        if (n->g > makespan) {
            // 超过makespan后，检查是否与其他agent的最终位置冲突
            // 在makespan时刻，检查是否有其他agent占用该位置
            auto makespan_it = path_table_.find(makespan);
            if (makespan_it != path_table_.end()) {
                // PATH_TABLE[makespan][n->v->id] != Solver::NIL
                if (makespan_it->second.find(n->v) != makespan_it->second.end()) {
                    return parent_f2 + 1;
                }
            }
        } else {
            // 顶点冲突: PATH_TABLE[n->g][n->v->id] != Solver::NIL
            auto t_it = path_table_.find(n->g);
            if (t_it != path_table_.end()) {
                if (t_it->second.find(n->v) != t_it->second.end()) {
                    return parent_f2 + 1;
                }
            }
            
            // 交换冲突: PATH_TABLE[n->g][n->p->v->id] != Solver::NIL &&
            //          PATH_TABLE[n->g - 1][n->v->id] == PATH_TABLE[n->g][n->p->v->id]
            if (n->parent && n->g > 0) {
                auto curr_it = path_table_.find(n->g);
                auto prev_it = path_table_.find(n->g - 1);
                
                if (curr_it != path_table_.end() && prev_it != path_table_.end()) {
                    // 检查是否有其他agent在时间g占据父节点位置
                    auto parent_at_curr = curr_it->second.find(n->parent->v);
                    if (parent_at_curr != curr_it->second.end()) {
                        AgentId other_agent = parent_at_curr->second;
                        
                        // 检查该agent在时间g-1是否占据当前节点位置
                        auto curr_at_prev = prev_it->second.find(n->v);
                        if (curr_at_prev != prev_it->second.end() &&
                            curr_at_prev->second == other_agent) {
                            return parent_f2 + 1;
                        }
                    }
                }
            }
        }
        
        return parent_f2;
    };
    
    // 执行focal search
    auto result = getTimedPathByFocalSearch(agent->start, agent->goal, sub_optimality_,
                                            f1_value, f2_value, agent_constraints,
                                            max_constraint_time);
    
    // 在我们的实现中，path_table_ 会在下次 updatePathTable 时清空，所以不需要显式清理
    
    return result;
}

std::pair<Path, int> ECBS::getTimedPathByFocalSearch(
    const NodeId& start, const NodeId& goal, double w,
    const std::function<int(const std::shared_ptr<FocalNode>&)>& f1_value,
    const std::function<int(const std::shared_ptr<FocalNode>&)>& f2_value,
    const Constraints& agent_constraints,
    Timestep max_constraint_time) {
    
    // 使用高效的哈希结构，避免字符串构造开销
    
    // 自定义哈希函数用于 pair<NodeId, Timestep>
    struct PairHash {
        std::size_t operator()(const std::pair<NodeId, Timestep>& p) const {
            std::hash<NodeId> h1;
            std::hash<Timestep> h2;
            return h1(p.first) ^ (h2(p.second) << 1);
        }
    };
    
    // 比较函数
    std::function<bool(const std::shared_ptr<FocalNode>&, const std::shared_ptr<FocalNode>&)> compareOPEN = 
        [](const std::shared_ptr<FocalNode>& a, const std::shared_ptr<FocalNode>& b) {
            if (a->f1 != b->f1) return a->f1 > b->f1;
            return false;
        };
    
    std::function<bool(const std::shared_ptr<FocalNode>&, const std::shared_ptr<FocalNode>&)> compareFOCAL = 
        [](const std::shared_ptr<FocalNode>& a, const std::shared_ptr<FocalNode>& b) {
            if (a->f2 != b->f2) return a->f2 > b->f2;
            if (a->f1 != b->f1) return a->f1 > b->f1;
            if (a->g != b->g) return a->g < b->g;
            return false;
        };
    
    // OPEN, FOCAL, CLOSED
    std::priority_queue<std::shared_ptr<FocalNode>,
                       std::vector<std::shared_ptr<FocalNode>>,
                       decltype(compareOPEN)> OPEN(compareOPEN);
    std::priority_queue<std::shared_ptr<FocalNode>,
                       std::vector<std::shared_ptr<FocalNode>>,
                       decltype(compareFOCAL)> FOCAL(compareFOCAL);
    
    // 使用 unordered_set<pair> 提升性能（避免字符串构造）
    std::unordered_set<std::pair<NodeId, Timestep>, PairHash> CLOSED;
    
    // 初始节点
    auto start_node = std::make_shared<FocalNode>(start, 0, 0, 0);
    start_node->f1 = f1_value(start_node);
    start_node->f2 = f2_value(start_node);
    
    OPEN.push(start_node);
    FOCAL.push(start_node);
    int f1_min = start_node->f1;
    
    std::shared_ptr<FocalNode> best_node = nullptr;
    
    // 主循环
    while (!OPEN.empty()) {
        if (overTimeLimit()) break;
        
        // 清理CLOSED中的节点
        while (!OPEN.empty() && 
               CLOSED.count({OPEN.top()->v, OPEN.top()->g}) > 0) {
            OPEN.pop();
        }
        if (OPEN.empty()) break;
        
        // 更新FOCAL
        if (OPEN.top()->f1 != f1_min) {
            f1_min = OPEN.top()->f1;
            double f1_bound = f1_min * w;
            
            // 清空FOCAL并重建
            std::priority_queue<std::shared_ptr<FocalNode>,
                               std::vector<std::shared_ptr<FocalNode>>,
                               decltype(compareFOCAL)> new_FOCAL(compareFOCAL);
            
            std::vector<std::shared_ptr<FocalNode>> tmp;
            while (!OPEN.empty()) {
                auto top = OPEN.top();
                OPEN.pop();
                if (CLOSED.count({top->v, top->g}) > 0) continue;
                tmp.push_back(top);
                if (static_cast<double>(top->f1) > f1_bound) break;
                new_FOCAL.push(top);
            }
            
            // 恢复OPEN
            for (const auto& node : tmp) {
                OPEN.push(node);
            }
            FOCAL.swap(new_FOCAL);
        }
        
        // 从FOCAL中取节点
        auto current = FOCAL.top();
        FOCAL.pop();
        
        // 检查是否已访问
        auto node_key = std::make_pair(current->v, current->g);
        if (CLOSED.count(node_key) > 0) continue;
        CLOSED.insert(node_key);
        
        // 目标检查
        if (current->v == goal && current->g > max_constraint_time) {
            best_node = current;
            break;
        }
        
        // 扩展邻居（包括等待）
        std::vector<NodeId> candidates = graph_.getNeighbors(current->v);
        candidates.push_back(current->v);  // 添加等待动作
        
        for (const auto& next_v : candidates) {
            Timestep next_g = current->g + 1;
            
            // 检查是否已在CLOSED中
            if (CLOSED.count({next_v, next_g}) > 0) continue;
            
            // 检查约束
            if (isConstrained(current->v, next_v, next_g, agent_constraints)) continue;
            
            // 创建后继节点
            auto succ = std::make_shared<FocalNode>(next_v, next_g, 0, 0);
            succ->parent = current;
            
            // 计算f1和f2（必须在设置parent后）
            succ->f1 = f1_value(succ);
            succ->f2 = f2_value(succ);
            
            // 添加到OPEN和FOCAL
            OPEN.push(succ);
            if (static_cast<double>(succ->f1) <= f1_min * w) {
                FOCAL.push(succ);
            }
        }
    }
    
    if (best_node) {
        return {reconstructPath(best_node), f1_min};
    }
    
    return {Path(), 0};
}

Path ECBS::reconstructPath(const std::shared_ptr<FocalNode>& node) {
    Path path;
    auto current = node;
    while (current) {
        path.push_back(current->v);
        current = current->parent;
    }
    std::reverse(path.begin(), path.end());
    return path;
}

bool ECBS::isConstrained(const NodeId& u, const NodeId& v, Timestep t,
                        const Constraints& constraints) const {
    for (const auto& c : constraints) {
        if (c.t == t && c.v == v) {
            if (!c.is_edge_constraint || c.u == u) {
                return true;
            }
        }
    }
    return false;
}

std::vector<Constraint> ECBS::getFirstConflict(const Paths& paths) {
    int num_agents = agents_.size();
    int makespan = getMakespan(paths);
    
    // 遍历所有时间步和agent对，寻找第一个冲突
    for (Timestep t = 1; t <= makespan; ++t) {
        for (int i = 0; i < num_agents; ++i) {
            auto it_i = paths.find(i);
            if (it_i == paths.end() || it_i->second.empty()) continue;
            
            for (int j = i + 1; j < num_agents; ++j) {
                auto it_j = paths.find(j);
                if (it_j == paths.end() || it_j->second.empty()) continue;
                
                const Path& path_i = it_i->second;
                const Path& path_j = it_j->second;
                
                // 获取agent i和j在时间t的位置
                NodeId v_i, v_j;
                if (t < static_cast<int>(path_i.size())) {
                    v_i = path_i[t];
                } else {
                    v_i = path_i.back();
                }
                
                if (t < static_cast<int>(path_j.size())) {
                    v_j = path_j[t];
                } else {
                    v_j = path_j.back();
                }
                
                // 顶点冲突
                if (v_i == v_j) {
                    return {
                        Constraint(i, t, v_i),
                        Constraint(j, t, v_j)
                    };
                }
                
                // 交换冲突（边冲突）
                // paths.get(i, t) == paths.get(j, t - 1) && paths.get(j, t) == paths.get(i, t - 1)
                if (t > 0 && t < static_cast<int>(path_i.size()) && t < static_cast<int>(path_j.size())) {
                    NodeId u_i = path_i[t - 1];
                    NodeId u_j = path_j[t - 1];
                    
                    if (v_i == u_j && v_j == u_i) {
                        return {
                            Constraint(i, t, v_i, u_i),
                            Constraint(j, t, v_j, u_j)
                        };
                    }
                }
            }
        }
    }
    
    return {};  // 没有冲突
}

int ECBS::countConflicts(const Paths& paths) {
    int count = 0;
    int num_agents = agents_.size();
    int makespan = getMakespan(paths);
    
    // 遍历所有agent对
    for (int i = 0; i < num_agents; ++i) {
        auto it_i = paths.find(i);
        if (it_i == paths.end() || it_i->second.empty()) continue;
        
        for (int j = i + 1; j < num_agents; ++j) {
            auto it_j = paths.find(j);
            if (it_j == paths.end() || it_j->second.empty()) continue;
            
            const Path& path_i = it_i->second;
            const Path& path_j = it_j->second;
            
            // 检查每个时间步的冲突
            for (int t = 1; t <= makespan; ++t) {
                // 获取两个agent在时间t的位置
                NodeId v_i, v_j;
                if (t < static_cast<int>(path_i.size())) {
                    v_i = path_i[t];
                } else {
                    v_i = path_i.back();
                }
                
                if (t < static_cast<int>(path_j.size())) {
                    v_j = path_j[t];
                } else {
                    v_j = path_j.back();
                }
                
                // 顶点冲突
                if (v_i == v_j) {
                    count++;
                    continue;  // 已经有顶点冲突，不再检查边冲突
                }
                
                // 交换冲突（边冲突）
                // paths.get(i, t) == paths.get(j, t - 1) && paths.get(j, t) == paths.get(i, t - 1)
                if (t < static_cast<int>(path_i.size()) && t < static_cast<int>(path_j.size())) {
                    NodeId u_i = path_i[t - 1];
                    NodeId u_j = path_j[t - 1];
                    
                    if (v_i == u_j && v_j == u_i) {
                        count++;
                    }
                }
            }
        }
    }
    
    return count;
}

int ECBS::countPathConflicts(AgentId agent_id, const Path& path,
                             const Paths& all_paths) {
    int count = 0;
    int makespan = getMakespan(all_paths);
    int num_agents = agents_.size();
    int path_size = static_cast<int>(path.size());
    
    // 遍历所有其他agent
    for (int i = 0; i < num_agents; ++i) {
        if (i == agent_id) continue;
        
        auto it = all_paths.find(i);
        if (it == all_paths.end() || it->second.empty()) continue;
        
        const Path& other_path = it->second;
        
        // 从 t=1 开始检查
        for (int t = 1; t < path_size; ++t) {
            if (t > makespan) {
                // 超过makespan后，检查是否与其他agent的最终位置冲突
                if (path[t] == other_path.back()) {
                    count++;
                    break;  // 每个agent只计算一次这种冲突
                }
                continue;
            }
            
            // 获取其他agent在时间t的位置
            NodeId other_pos_t;
            if (t < static_cast<int>(other_path.size())) {
                other_pos_t = other_path[t];
            } else {
                other_pos_t = other_path.back();
            }
            
            // 顶点冲突
            if (path[t] == other_pos_t) {
                count++;
                continue;  // 已经有顶点冲突，不再检查边冲突
            }
            
            // 交换冲突（边冲突）
            if (t > 0) {
                NodeId other_pos_t_minus_1;
                if (t - 1 < static_cast<int>(other_path.size())) {
                    other_pos_t_minus_1 = other_path[t - 1];
                } else {
                    other_pos_t_minus_1 = other_path.back();
                }
                
                // 检查交换：path[t-1]->path[t] 与 other_path[t-1]->other_path[t]
                if (path[t] == other_pos_t_minus_1 && path[t - 1] == other_pos_t) {
                    count++;
                }
            }
        }
    }
    
    return count;
}

void ECBS::updatePathTable(const Paths& paths, AgentId exclude_agent) {
    // 清空路径表
    path_table_.clear();
    
    int makespan = getMakespan(paths);
    if (makespan == 0) return;
    
    // 遍历所有agent的路径
    for (const auto& [aid, path] : paths) {
        if (aid == exclude_agent) continue;
        if (path.empty()) continue;
        
        // 记录每个时间步的agent位置
        for (Timestep t = 0; t <= makespan; ++t) {
            NodeId v;
            if (t < static_cast<int>(path.size())) {
                v = path[t];
            } else {
                v = path.back();  // agent停留在最后位置
            }
            
            // 如果该位置已经被其他agent占据，使用NIL标记（表示冲突）
            // 但为了简化，我们只记录第一个占据的agent
            if (path_table_[t].find(v) == path_table_[t].end()) {
                path_table_[t][v] = aid;
            }
        }
    }
}

int ECBS::getMakespan(const Paths& paths) const {
    int max_len = 0;
    for (const auto& [aid, path] : paths) {
        max_len = std::max(max_len, static_cast<int>(path.size()) - 1);
    }
    return max_len;
}

int ECBS::getSOC(const Paths& paths) const {
    // 计算所有路径的总成本（实际移动步数）
    int soc = 0;
    for (const auto& [aid, path] : paths) {
        if (path.empty()) continue;
        
        // 计算每条路径的成本：只计算实际移动的次数（不包括等待）
        for (size_t t = 1; t < path.size(); ++t) {
            if (path[t] != path[t-1]) {
                // agent实际移动了，成本+1（假设所有边权重为1）
                soc += 1;
            }
        }
    }
    return soc;
}

} // namespace ecbs_standalone

