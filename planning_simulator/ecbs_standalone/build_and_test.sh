#!/bin/bash
# 编译和测试脚本

set -e  # 遇到错误立即退出

echo "======================================"
echo "ECBS Standalone - Build and Test"
echo "======================================"
echo ""

# 检查依赖
echo "Checking dependencies..."

if ! command -v cmake &> /dev/null; then
    echo "Error: cmake not found. Please install CMake."
    exit 1
fi

if ! command -v python3 &> /dev/null; then
    echo "Error: python3 not found."
    exit 1
fi

# 检查pybind11
python3 -c "import pybind11" 2>/dev/null || {
    echo "Error: pybind11 not found. Installing..."
    pip3 install pybind11
}

echo "✓ All dependencies found"
echo ""

# 安装Python包（开发模式）
echo "Installing Python package (development mode)..."
pip3 install -e .

echo ""
echo "✓ Installation successful!"
echo ""

# 运行Python测试
echo "Running Python tests..."
python3 tests/test_python.py

echo ""
echo "======================================"
echo "Build and test completed successfully!"
echo "======================================"
echo ""
echo "You can now use the module:"
echo "  python3 -c 'import ecbs_standalone as ecbs; print(ecbs.__version__)'"
echo ""

