@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    .venv\Scripts\pip.exe install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
)

echo 正在安装 PyInstaller 并打包单文件 OrangePi4Cam.exe ...
.venv\Scripts\pip.exe install pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple
.venv\Scripts\pyinstaller.exe --noconfirm --onefile --windowed --name OrangePi4Cam main.py

echo.
echo 打包完成！可执行文件位于: dist\OrangePi4Cam.exe
pause
