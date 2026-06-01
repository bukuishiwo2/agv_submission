#!/usr/bin/env python3
"""
测试Python绑定的ECBS模块
"""

import time
import sys
import sys
sys.path.append('/Users/admin/wss/AGV_Simulator/ecbs_standalone/build')


def test_basic_ecbs():
    """基本ECBS测试"""
    print("=" * 70)
    print("测试1: 基本ECBS求解")
    print("=" * 70)
    
    try:
        import ecbs_standalone as ecbs
        
        # 创建图
        graph = ecbs.Graph()
        
        # 添加节点（简单的4x4网格）
        for y in range(4):
            for x in range(4):
                node_id = f"n_{x}_{y}"
                graph.add_node(node_id, float(x), float(y))
        
        # 添加边（四向连通）
        for y in range(4):
            for x in range(4):
                node_id = f"n_{x}_{y}"
                
                # 右
                if x < 3:
                    graph.add_edge(node_id, f"n_{x+1}_{y}", 1.0)
                # 下
                if y < 3:
                    graph.add_edge(node_id, f"n_{x}_{y+1}", 1.0)
                # 左
                if x > 0:
                    graph.add_edge(node_id, f"n_{x-1}_{y}", 1.0)
                # 上
                if y > 0:
                    graph.add_edge(node_id, f"n_{x}_{y-1}", 1.0)
        
        print(f"✓ 创建图: {len(graph.nodes)} 个节点")
        
        # 创建agents
        agents = [
            ecbs.Agent(0, "n_0_0", "n_3_3"),  # Agent 0: (0,0) -> (3,3)
            ecbs.Agent(1, "n_3_0", "n_0_3"),  # Agent 1: (3,0) -> (0,3)
            ecbs.Agent(2, "n_0_3", "n_3_0"),  # Agent 2: (0,3) -> (3,0)
        ]
        
        print(f"✓ 创建agents: {len(agents)} 个")
        
        # 创建求解器
        solver = ecbs.ECBS(graph, agents, sub_optimality=1.1, time_limit=5.0)
        print("✓ 创建ECBS求解器")
        
        # 求解
        start_time = time.time()
        success = solver.solve()
        elapsed = time.time() - start_time
        
        if success:
            print(f"✓ 求解成功!")
            print(f"  计算时间: {solver.get_computation_time()*1000:.2f} ms")
            print(f"  Makespan: {solver.get_makespan()}")
            print(f"  Sum of Costs: {solver.get_soc()}")
            print(f"  扩展节点数: {solver.get_expanded_nodes()}")
            print(f"  生成节点数: {solver.get_generated_nodes()}")
            
            # 打印路径
            solution = solver.get_solution()
            print("\n路径:")
            for agent_id, path in solution.items():
                print(f"  Agent {agent_id}: {' -> '.join(path[:5])}{'...' if len(path) > 5 else ''} (长度: {len(path)})")
            
            return True
        else:
            print("✗ 求解失败")
            return False
            
    except ImportError as e:
        print(f"✗ 无法导入ecbs_standalone模块: {e}")
        print("  请先编译安装: python setup.py install")
        return False
    except Exception as e:
        print(f"✗ 测试失败: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_convenience_function():
    """测试便捷函数"""
    print("\n" + "=" * 70)
    print("测试2: 使用便捷函数solve_ecbs")
    print("=" * 70)
    
    try:
        import ecbs_standalone as ecbs
        
        # 创建简单图
        graph = ecbs.Graph()
        
        # 线性图: 0 -- 1 -- 2 -- 3 -- 4
        for i in range(6):
            graph.add_node(f"n{i}", float(i), 0.0)
        
        for i in range(4):
            graph.add_edge(f"n{i}", f"n{i+1}", 1.0)
            graph.add_edge(f"n{i+1}", f"n{i}", 1.0)
        graph.add_edge(f"n{2}", f"n{5}", 1.0)
        graph.add_edge(f"n{5}", f"n{2}", 1.0)
        
        # 两个agent交换位置
        agents = [
            ecbs.Agent(0, "n0", "n4"),
            ecbs.Agent(1, "n4", "n0"),
        ]
        
        # 使用便捷函数求解
        result = ecbs.solve_ecbs(graph, agents, sub_optimality=1.1, time_limit=5.0)
        
        if result.success:
            print(f"✓ 求解成功!")
            print(f"  计算时间: {result.computation_time*1000:.2f} ms")
            print(f"  Makespan: {result.makespan}")
            print(f"  Sum of Costs: {result.soc}")
            
            print("\n路径:")
            for agent_id, path in result.paths.items():
                print(f"  Agent {agent_id}: {' -> '.join(path)}")
            
            return True
        else:
            print(f"✗ 求解失败: {result.error_message}")
            return False
            
    except Exception as e:
        print(f"✗ 测试失败: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_performance_comparison():
    """性能对比测试"""
    print("\n" + "=" * 70)
    print("测试3: 性能对比（C++ vs Python）")
    print("=" * 70)
    
    try:
        import ecbs_standalone as ecbs
        
        # 创建较大的图（10x10）
        graph = ecbs.Graph()
        
        for y in range(10):
            for x in range(10):
                node_id = f"n_{x}_{y}"
                graph.add_node(node_id, float(x), float(y))
        
        for y in range(10):
            for x in range(10):
                node_id = f"n_{x}_{y}"
                
                if x < 9:
                    graph.add_edge(node_id, f"n_{x+1}_{y}", 1.0)
                if y < 9:
                    graph.add_edge(node_id, f"n_{x}_{y+1}", 1.0)
                if x > 0:
                    graph.add_edge(node_id, f"n_{x-1}_{y}", 1.0)
                if y > 0:
                    graph.add_edge(node_id, f"n_{x}_{y-1}", 1.0)
        
        # 创建5个agents
        agents = [
            ecbs.Agent(0, "n_0_0", "n_9_9"),
            ecbs.Agent(1, "n_9_0", "n_0_9"),
            ecbs.Agent(2, "n_0_9", "n_9_0"),
            ecbs.Agent(3, "n_9_9", "n_0_0"),
            ecbs.Agent(4, "n_4_4", "n_5_5"),
        ]
        
        print(f"图规模: 10x10 = 100 nodes")
        print(f"Agents数量: {len(agents)}")
        
        # C++版本
        start = time.time()
        result_cpp = ecbs.solve_ecbs(graph, agents, sub_optimality=1.1, time_limit=10.0)
        time_cpp = time.time() - start
        
        if result_cpp.success:
            print(f"\n✓ C++版本:")
            print(f"  求解时间: {result_cpp.computation_time*1000:.2f} ms")
            print(f"  Makespan: {result_cpp.makespan}")
            print(f"  Sum of Costs: {result_cpp.soc}")
        else:
            print(f"✗ C++版本求解失败")
            return False
        
        # 尝试Python版本（如果可用）
        try:
            from algorithms.mapf_planner import ECBS as PythonECBS
            from common.graph import Graph as PythonGraph
            
            # 需要转换为Python图格式
            # 这里简化处理，仅作示意
            print("\n(Python版本对比需要适配图格式，此处省略)")
            
        except ImportError:
            print("\n(Python版本未安装，跳过对比)")
        
        return True
        
    except Exception as e:
        print(f"✗ 测试失败: {e}")
        import traceback
        traceback.print_exc()
        return False


def main():
    """运行所有测试"""
    print("\n" + "=" * 70)
    print("ECBS Standalone Python Bindings - 测试套件")
    print("=" * 70 + "\n")
    
    results = []
    
    # 测试1
    results.append(("基本ECBS求解", test_basic_ecbs()))
    
    # 测试2
    results.append(("便捷函数", test_convenience_function()))
    
    # 测试3
    results.append(("性能对比", test_performance_comparison()))
    
    # 总结
    print("\n" + "=" * 70)
    print("测试总结")
    print("=" * 70)
    
    for name, success in results:
        status = "✓ PASS" if success else "✗ FAIL"
        print(f"{status}: {name}")
    
    passed = sum(1 for _, s in results if s)
    total = len(results)
    
    print(f"\n通过: {passed}/{total}")
    
    return all(s for _, s in results)


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)

