@echo off
chcp 65001 >nul
cd /d "%~dp0backend"
echo 正在启动签派节点系统... 浏览器访问 http://127.0.0.1:8000
start "" http://127.0.0.1:8000
python -m uvicorn fdnodes.main:app --host 127.0.0.1 --port 8000