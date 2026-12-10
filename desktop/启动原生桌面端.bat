@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [首次启动] 正在创建独立虚拟环境并安装 PySide6...
    python -m venv .venv || (
        echo 未检测到 Python 3.10+，请先安装 Python 并勾选 Add to PATH。
        pause
        exit /b 1
    )
    .venv\Scripts\pip.exe install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple || (
        echo 安装依赖失败，请检查网络后重试。
        pause
        exit /b 1
    )
)

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" main.py
) else (
    .venv\Scripts\python.exe main.py
)
