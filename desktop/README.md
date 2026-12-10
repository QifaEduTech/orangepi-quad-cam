# 原生 Windows / macOS 桌面监控端（PySide6 / Qt6）

相比浏览器 HTML 版，本原生桌面端具备：
- **更低 CPU 与内存占用**（Qt6 原生 C++ `libjpeg-turbo` 解码，无浏览器多进程与 GC 抖动，适合 1 小时+ 连续运行与单路 `4K30`）；
- **0ms 原生 Socket 强断**（切单路时立即 `shutdown/close` 其余 3 路连接）；
- **零 CPU 占用无损录像落盘**（按 `R` 或点「录像」直接把原画 MJPEG 帧写盘：检测到 `ffmpeg` 自动封装 `.mkv`，无 `ffmpeg` 自动直存标准 `.mjpg`，可用 VLC / MPV 直接播放）；
- **完全复用香橙派 `:8081` 同一套接口**，香橙派端无需任何修改。

## 1. Windows 一键运行（需要已安装 Python 3.10+）
直接双击 **`启动原生桌面端.bat`**（首次运行会自动创建 `.venv` 并安装 `PySide6`，之后秒开）。

## 2. 打包成单文件 `OrangePi4Cam.exe`（可拷贝到未装 Python 的 Windows 电脑直接双击运行）
在装有 Python 的 Windows 电脑上双击 **`打包Windows_EXE.bat`**，生成的可执行文件位于 `dist\OrangePi4Cam.exe`。

## 3. 快捷键
- `1`~`4` / 点击画面：单路全屏（自动断开其余 3 路、切 `1080p60`）
- `0` / `Esc`：回四分屏（自动切 `720p60`）
- `Space`：全屏下互切 `1080p60` / `4k30`
- `R`：开始 / 停止无损录像（保存至 `recordings/`）
- `S`：原画抓拍（保存至 `captures/`）
- `H`：隐藏 / 显示浮层 · `F`：全屏切换
