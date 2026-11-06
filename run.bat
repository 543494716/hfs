@echo off
chcp 65001
echo ==============================================
echo          HFS 文件管理器 - 启动脚本
echo ==============================================
echo.

if not exist "venv" (
    echo 创建虚拟环境...
    python -m venv venv
)

echo 激活虚拟环境...
call venv\Scripts\activate.bat

echo 安装依赖...
pip install -r requirements.txt

echo 启动服务器...
python app.py

pause