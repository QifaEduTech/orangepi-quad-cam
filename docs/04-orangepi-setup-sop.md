# 04｜香橙派 4 Pro 配置、自启服务与日常运维 SOP

本文档说明每台香橙派上到底装了什么、怎么新加/替换一台香橙派、怎么改 Wi-Fi 以及如何一键回滚原系统。

---

## 一、每台香橙派上的部署清单（4 台完全一致）

| 板端路径 | 作用 | 自启 / 触发方式 |
| :--- | :--- | :--- |
| `/opt/orangepi-cam/cam_server.py` | 方案 A 零拷贝 MJPEG 服务端（监听 `:8081`） | `orangepi-cam.service`（开机自启，异常 2s 重启） |
| `/etc/orangepi-cam.env` | 节点个体配置（`CAM_NAME`、端口、默认档位等） | `orangepi-cam.service` 启动加载 |
| `/var/lib/orangepi-cam/state.json` | 记忆最后切换的档位与旋转角度 | 服务端自动读写 |
| `/opt/orangepi-cam/tune_performance.sh` | 极限性能调优（Wi-Fi 无省电 / USB 常供 / TCP 16MB / 停用旧服务与桌面） | 写入持久化配置 + `/usr/local/sbin/cam-perf-apply.sh`（`orangepi-cam-perf.service` 开机自启） |
| `/opt/orangepi-cam/setup_wifi.sh` | 配置 `cam-5g`（`TCM_5G`，无限重试）并安装 Wi-Fi 断线看门狗 | `/usr/local/sbin/cam-wifi-watchdog.sh` + `orangepi-wifi-watchdog.timer`（每 20s 巡检） |
| `/opt/orangepi-cam/rollback_shache.sh` | 一键恢复原厂预装的 `shache` 服务、热点与 XFCE 图形桌面 | 手动执行回滚用 |

### 已关闭的冲突 / 冗余服务（原文件全部保留）
- `shache-video.service`、`shache-stream.service`、`shache-ap.service`（`ap0` 同网卡热点）、`shache-web.service`、`shache-camera-discover.timer`
- `lightdm.service`（切换为 `multi-user.target` 纯命令行模式，释放约 400MB 内存与 Xorg 中断）
- `cups.service`、`bluetooth.service`

---

## 二、新加 / 替换一台香橙派的 3 分钟标准流程

### 方式 A（推荐，全自动脚本部署）
1. 将新香橙派用**网线插到路由器**（免配 Wi-Fi，10 秒自动拿到 IP），在路由器「终端管理」看到它的 IP（如 `192.168.3.50`）。
2. 在控制端电脑打通 SSH 免密登录：
   ```bash
   ssh-copy-id -i ~/.ssh/id_ed25519.pub orangepi@192.168.3.50
   ```
3. 一条命令完成调优 + 装服务 + 写 `TCM_5G` Wi-Fi + 开机自启：
   ```bash
   cd /Users/docfat/Desktop/个人/project/ssh/projects/wireless-cam-4x
   WIFI_SSID="TCM_5G" WIFI_PASS="<你的Wi-Fi密码>" \
     ./scripts/deploy_node.sh orangepi@192.168.3.50 cam5 720p60 8081
   ```
4. 拔掉网线，查看新板 `wlan0` MAC 并在华为路由器绑好静态 IP，插上 USB 摄像头即可。

### 方式 B（极速批量复制：克隆 1 号机 TF 卡）
把 1 号机 TF 卡做整盘镜像刷到新卡，插上电开机后只需改一下 `/etc/orangepi-cam.env` 里的 `CAM_NAME=camX` 并重启服务即可。

---

## 三、服务端 HTTP API 接口契约（前端与桌面端通用）

所有接口均返回 CORS 与私网访问头（`Access-Control-Allow-Origin: *`、`Access-Control-Allow-Private-Network: true`）：

| 方法与路径 | 说明 | 参数 / 返回示例 |
| :--- | :--- | :--- |
| `GET /` | 节点内置单路预览页（浏览器直访测试用） | HTML 页面 |
| `GET /stream` | 零拷贝 multipart MJPEG 实时流（支持 `?max_fps=30` 限帧） | `multipart/x-mixed-replace; boundary=frame`，每帧含精确 `Content-Length` |
| `GET /snapshot.jpg` | 单张高清抓拍（若待机中自动唤醒并在 1 秒内出图） | `image/jpeg` |
| `GET /status` | 实时监控状态 JSON | `name`, `state`, `profile`, `width`, `height`, `actual_fps`, `bitrate_mbps`, `cpu_percent`, `cpu_temp_c`, `wifi_signal_dbm`, `wifi_freq_mhz`, `wifi_tx_mbps`, `clients`, `watchdog_restarts` |
| `POST /profile` | 热切换档位或旋转角度（不断开已有 `/stream` 连接） | JSON：`{"profile": "1080p60", "rotate": 0, "wake": true}`；可选档位：`720p60` / `1080p30` / `1440p30` / `1080p60` / `4k30` |

---

## 四、常用日常运维命令

```bash
# 1. 一键巡检 4 台香橙派状态（FPS / 带宽 / 温度 / Wi-Fi 信号）
./scripts/health_check.sh

# 2. 查看某台香橙派摄像头服务实时日志
ssh orangepi@192.168.3.101 "journalctl -u orangepi-cam.service -f"

# 3. 以后换了新路由器或改了 Wi-Fi 密码（无需重装服务）
ssh -t orangepi@192.168.3.101 "sudo /opt/orangepi-cam/setup_wifi.sh '<新SSID>' '<新密码>'"

# 4. 确认某台板子调优是否全部生效
ssh orangepi@192.168.3.101 "iw dev wlan0 link; iw dev wlan0 get power_save; cat /sys/module/usbcore/parameters/autosuspend; systemctl is-active orangepi-cam orangepi-wifi-watchdog.timer"

# 5. 一键恢复该板子原有的 shache 服务与图形桌面（完全可逆）
ssh -t orangepi@192.168.3.101 "sudo /opt/orangepi-cam/rollback_shache.sh"
```
