# AGENT_HANDOFF — 4× Wireless HD Camera System (Orange Pi 4 Pro + Huawei Router + Windows)

> **Purpose**: Self-contained technical handoff specification for any AI coding/operations agent (Antigravity, Claude Code, Codex, Cursor, etc.). Read this file first before modifying code, troubleshooting, scaling out nodes, or building a native Windows client.

---

## 1. System Architecture & Design Goals

- **Goal**: Ultra-low-latency, high-resolution, high-framerate **4-camera wireless monitoring system** running continuously for **1+ hours completely offline** (zero internet / cloud dependency).
- **Topology**:
  - **4× Capture Nodes**: Orange Pi 4 Pro (`aarch64`, Allwinner A733 `sun60iw2`, 2×A76 @ 2.0GHz + 6×A55 @ 1.79GHz, 4GB RAM, Wi-Fi 6 `aic8800` 1×1 80MHz, Gigabit `eth0`) + USB UVC cameras (`EMEET SmartCam S600`, `328f:00e6`, hardware MJPEG up to `4K@30fps` / `1080p@60fps`).
  - **1× Router**: Dedicated Huawei Wi-Fi 7 router in **pure offline Router Mode** (`192.168.3.1`), dedicated 5GHz SSID `TCM_5G` (Channel `149` / `5745 MHz`, `80MHz`, pure `WPA2-PSK`, Wi-Fi 7 & MLO & Dual-Band Steering **OFF**). Verified Orange Pi PHY link: **600.4 Mbps (80MHz HE-MCS 11)**.
  - **1× Viewing PC**: Windows PC connected via **wired Gigabit/2.5G Ethernet** to router LAN port (Windows Wi-Fi **OFF** to avoid double wireless airtime halving).
- **Chosen Streaming Strategy (Option A — Zero-Copy MJPEG + Smart Bandwidth Switching)**:
  - **Why NOT H.264**: Ubuntu 22.04 Jammy on Orange Pi 4 Pro lacks userspace Allwinner CedarX encoder libs (kernel `/dev/cedar_dev` exists, no `libcedarc`/FFmpeg wrapper). Benchmarked software `libx264 ultrafast zerolatency` maxes out at ~58fps raw (only ~30fps with MJPEG decode, 60–100% CPU) and **15fps at 4K**.
  - **Why Zero-Copy MJPEG (`ffmpeg -c:v copy`)**: Uses camera's onboard hardware JPEG encoder. Benchmarked Orange Pi CPU is **0.2%–6.4%**, SoC temp **39–42°C** even at **4K@30fps (187 Mbps)**.
  - **Smart Switching**:
    - **Quad-split (`2×2`)**: Default `720p60` (~30 Mbps/cam → ~120 Mbps total across 4 cams).
    - **Single Fullscreen (`1–4`)**: Client immediately aborts the other 3 TCP connections (`AbortController.abort()` → 0ms teardown, 0 Mbps on idle cams) and calls `POST /profile` to switch the active cam to `1080p60` (~45–90 Mbps) or `4k30` (~187 Mbps).
    - **Idle Standby**: Nodes stop `ffmpeg` capture after `25s` with 0 active clients (0 Mbps, <1% CPU) and wake on demand on `/stream`, `/snapshot.jpg`, or `POST /profile`.

---

## 2. Fleet Asset Inventory

- **OS / Kernel (all 4 nodes)**: Orange Pi 1.0.6 Jammy (`Ubuntu 22.04.5 LTS`), `Linux 5.15.147-sun60iw2 aarch64`.
- **SSH Auth**: User `orangepi`, passwordless key `~/.ssh/id_ed25519` deployed on all 4 nodes. Never hardcode passwords in repo files; request sudo/Wi-Fi passwords from user at runtime if needed.
- **Router Gateway**: `192.168.3.1` | **5G SSID**: `TCM_5G` | **Camera HTTP Port**: `8081`.

| Node | `CAM_NAME` | Original Hostname | `wlan0` MAC (DHCP Static Binding) | `eth0` MAC | Target Static IP |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Cam 1 | `cam1` | `orangepi4pro` | `8c:c4:46:cc:48:d8` | `50:85:52:78:86:c1` | `192.168.3.101` |
| Cam 2 | `cam2` | `text4` | `a4:1b:8a:6d:f5:3f` | `94:05:a4:bd:21:65` | `192.168.3.102` |
| Cam 3 | `cam3` | `text2` | `7c:eb:ab:f3:05:52` | `38:51:94:be:e9:97` | `192.168.3.103` |
| Cam 4 | `cam4` | `text3` | `d0:5c:b8:c6:da:68` | `3c:35:75:39:00:7f` | `192.168.3.104` |

---

## 3. Authoritative File Map

### Local Project Root: `projects/wireless-cam-4x/`
| Local Path | Remote Path on Each Orange Pi | Responsibility |
| :--- | :--- | :--- |
| `node/cam_server.py` | `/opt/orangepi-cam/cam_server.py` | Zero-copy MJPEG HTTP server, profile hot-switch, watchdog, `TIOCOUTQ` anti-bufferbloat |
| `node/orangepi-cam.service` | `/etc/systemd/system/orangepi-cam.service` | systemd unit (reads `/etc/orangepi-cam.env`, runs as `orangepi:video`, `Nice=-5`) |
| `node/tune_performance.sh` | `/opt/orangepi-cam/tune_performance.sh` | Idempotent OS tuning + installs `/usr/local/sbin/cam-perf-apply.sh` & `orangepi-cam-perf.service`; disables `shache-*`, `ap0`, `lightdm`, `cups`, `bluetooth`, sets `multi-user.target` |
| `node/setup_wifi.sh` | `/opt/orangepi-cam/setup_wifi.sh` | Configures NM `cam-5g` (`autoconnect-retries=0`, `priority=100`, DHCP) + installs `/usr/local/sbin/cam-wifi-watchdog.sh` & `orangepi-wifi-watchdog.timer` (20s) |
| `node/rollback_shache.sh` | `/opt/orangepi-cam/rollback_shache.sh` | Full reversible rollback to pre-existing `/opt/shache` services + `graphical.target` (`lightdm`) |
| `console/index.html` | *(copied to Windows PC)* | Offline zero-CDN 4-cam web console (`fetch + ReadableStream + AbortController + Canvas`) |
| `console/启动四分屏监控.bat` | *(copied to Windows PC)* | Windows CRLF launcher opening Edge/Chrome in `--app=` frameless maximized mode |
| `desktop/main.py` | *(run/built on Windows PC)* | Native Qt6 (`PySide6`) desktop client: native C++ JPEG decode, 0ms Socket abort, lossless `R` recording (MKV via ffmpeg or raw `.mjpg`), identical `:8081` API |
| `desktop/启动原生桌面端.bat` & `打包Windows_EXE.bat` | *(run on Windows PC)* | Auto-venv Windows launcher + single-file PyInstaller `.exe` builder |
| `scripts/deploy_node.sh` | *(run from control PC)* | Single-node deployer (`WIFI_SSID=... WIFI_PASS=... ./scripts/deploy_node.sh <target> <cam_name>`) |
| `scripts/health_check.sh` | *(run from control PC)* | Queries `/status` on `.101~.104` (or custom IP args) and prints consolidated table |

### Persisted Config Files Created on Each Orange Pi
- `/etc/orangepi-cam.env` (`CAM_NAME`, `CAM_PORT=8081`, `CAM_PROFILE=720p60`, `CAM_ROTATE=0`, `CAM_IDLE_STANDBY_S=25`)
- `/var/lib/orangepi-cam/state.json` (last profile & rotate angle, owned by `orangepi:video`)
- `/etc/NetworkManager/conf.d/zz-cam-wifi-powersave-off.conf` (`wifi.powersave = 2`)
- `/etc/NetworkManager/dispatcher.d/99-wifi-powersave-off` (`iw dev wlan0 set power_save off`)
- `/etc/modprobe.d/99-usb-no-autosuspend.conf` & `/etc/udev/rules.d/99-usb-cam-no-autosuspend.rules`
- `/etc/sysctl.d/99-cam-stream-perf.conf` (`rmem_max`/`wmem_max` = 16MB, `tcp_slow_start_after_idle = 0`)

---

## 4. HTTP API & Wire Contract (Port `8081`)

All responses include:
`Access-Control-Allow-Origin: *`, `Access-Control-Allow-Methods: GET, POST, OPTIONS`, `Access-Control-Allow-Headers: Content-Type`, `Access-Control-Allow-Private-Network: true`, `Cache-Control: no-store...`.

- **`GET /status`** → JSON:
  `name`, `hostname`, `state` (`standby|starting|streaming|reconnecting|no_camera|error`), `profile`, `profiles`, `width`, `height`, `target_fps`, `actual_fps`, `bitrate_mbps`, `frame_kb`, `rotate` (`0|90|180|270`), `clients`, `device`, `last_frame_age_s`, `uptime_s`, `watchdog_restarts`, `last_error`, `cpu_percent`, `cpu_temp_c`, `wifi_signal_dbm`, `wifi_freq_mhz`, `wifi_tx_mbps`, `wifi_ssid`.
- **`GET /stream[?max_fps=N]`** → `multipart/x-mixed-replace; boundary=frame`.
  Each frame is written in a **single coalesced syscall**:
  ```http
  --frame\r\n
  Content-Type: image/jpeg\r\n
  Content-Length: <exact_bytes>\r\n
  \r\n
  <raw JPEG bytes>\r\n
  ```
  Existing `/stream` TCP connections **stay open across `POST /profile` switches** and smoothly receive new-resolution frames.
- **`GET /snapshot.jpg`** → Single `image/jpeg` (auto-wakes standby camera, timeout 4s).
- **`POST /profile`** → Body JSON `{"profile": "720p60|1080p30|1440p30|1080p60|4k30", "rotate": 0|90|180|270, "wake": true}` → returns updated `/status` JSON.

---

## 5. HARD INVARIANTS — DO NOT REGRESS

Every rule below corresponds to a real hardware/driver/OS bug encountered and fixed during development:

1. **NEVER kill `ffmpeg` from HTTP request threads (`set_profile`)**. Only `_capture_loop()` owns `proc` creation and termination; HTTP threads MUST signal `_ctrl_w` (`os.pipe()`) to wake `select([fd, _ctrl_r])`. Violating this creates orphan `ffmpeg` processes that lock `/dev/video0` with `Device or resource busy`.
2. **NEVER remove `SOI → SOS(\xff\xda) → EOI(\xff\xd9)` JPEG framing**. Searching `EOI` directly from `SOI` corrupts frames on cameras that embed EXIF APP1 thumbnails.
3. **NEVER set `SO_SNDBUF` to multi-MB without `TIOCOUTQ` watermark drop**. Large `SO_SNDBUF` (e.g. 2MB → 4MB kernel) causes 1+ second TCP bufferbloat whenever Wi-Fi dips below camera bitrate. Keep `SO_SNDBUF = 512KB`, `TCP_NOTSENT_LOWAT = 128KB`, and skip writing when `ioctl(TIOCOUTQ) > max(len(frame), 131072)`.
4. **NEVER split frame header/body/CRLF into separate `wfile.write()` calls** while `TCP_NODELAY=1` is active (causes 3× TCP packets/syscalls). Always coalesce into one write.
5. **NEVER name the NM Wi-Fi power-save override `99-*.conf`**. Ubuntu Jammy ships `/etc/NetworkManager/conf.d/default-wifi-powersave-on.conf` (`d` sorts AFTER `9` in ASCII!). The override filename MUST start with `zz-` (`zz-cam-wifi-powersave-off.conf`).
6. **NEVER add `802-11-wireless.band a` to `nmcli` on `aic8800`**. It generates a 45-channel `freq_list` containing unsupported frequencies and causes `The Wi-Fi network could not be found`. Bind to 5GHz via a dedicated 5G-only SSID (`TCM_5G`) instead.
7. **NEVER remove the `NM_STATE == connecting*` guard from `cam-wifi-watchdog.sh`**. Without it, the timer aborts in-progress Wi-Fi handshakes (`new-activation`) in an infinite scan loop.
8. **Huawei Wi-Fi 7 router compatibility**: Keep 5GHz on **pure `WPA2-PSK`**, **Channel `149` (or `153/157/161`)**, **`80MHz`**, with **Wi-Fi 7 switch / MLO / Dual-Band Steering OFF**. Note: CN regdomain on Orange Pi disables channels `100–144` and requires DFS on `52–64`.
9. **Keep `console/启动四分屏监控.bat` with Windows `CRLF` (`\r\n`)** and `%20` space-encoding for `file:///` URLs. Keep `Access-Control-Allow-Private-Network: true` in `cam_server.py`.
10. **NEVER write plaintext passwords** (SSH, Wi-Fi PSK, router admin) into any file in this repository. Always pass secrets transiently via runtime env vars or interactive prompts.

---

## 6. Standard Agent Playbooks

### Playbook A — Health Check & Fast Triage (All 4 Nodes)
```bash
cd /Users/docfat/Desktop/个人/project/ssh/projects/wireless-cam-4x
./scripts/health_check.sh
```
If any node is offline or lagging:
```bash
ssh -o BatchMode=yes -o ConnectTimeout=5 orangepi@192.168.3.101 '
  systemctl is-active orangepi-cam.service orangepi-wifi-watchdog.timer
  iw dev wlan0 link; iw dev wlan0 get power_save
  ss -ti sport = :8081
  journalctl -u orangepi-cam.service --no-pager -n 25
'
```

### Playbook B — Onboard a New / Replacement Orange Pi
1. Connect the new board to the router via Ethernet (`eth0`), discover its IP, and copy `~/.ssh/id_ed25519.pub`.
2. Deploy with runtime Wi-Fi env vars (ask user for Wi-Fi password if not in session):
   ```bash
   WIFI_SSID="TCM_5G" WIFI_PASS="<runtime_password>" \
     ./scripts/deploy_node.sh orangepi@<temp_ip> cam5 720p60 8081
   ```
3. Read `cat /sys/class/net/wlan0/address` and have user bind it in Huawei router DHCP Static IP Allocation (`192.168.3.10X`), then unplug Ethernet.

### Playbook C — Push Code Updates (`cam_server.py`) Across All 4 Nodes
```bash
for ip in 192.168.3.101 192.168.3.102 192.168.3.103 192.168.3.104; do
  scp -q node/cam_server.py "orangepi@${ip}:/tmp/cam_server.py"
  ssh -t "orangepi@${ip}" 'sudo bash -c "python3 -m py_compile /tmp/cam_server.py && install -m 755 /tmp/cam_server.py /opt/orangepi-cam/cam_server.py && rm -f /tmp/cam_server.py && systemctl restart orangepi-cam.service && systemctl is-active orangepi-cam.service"'
done
./scripts/health_check.sh
```

### Playbook D — Migrate All 4 Nodes to a New Wi-Fi SSID / Password
Run while nodes are reachable (or over Ethernet one by one):
```bash
ssh -t orangepi@<ip> "sudo /opt/orangepi-cam/setup_wifi.sh '<NEW_SSID>' '<NEW_PASS>'"
```

### Playbook E — Roll Back a Node to Pre-Existing `shache` Services + Desktop
```bash
ssh -t orangepi@<ip> "sudo /opt/orangepi-cam/rollback_shache.sh"
```

### Playbook F — Future Evolution (Native Windows Client / 4-Ch Lossless Recording)
- **Zero changes needed on the Orange Pis**. Reuse `GET /stream`, `POST /profile`, `GET /status`, `GET /snapshot.jpg`.
- Avoid Electron (same Chrome decode overhead as HTML). Prefer native **PySide6/C++/Rust + `libmpv` / `FFmpeg` + D3D11/OpenGL** (hardware JPEG decode or `libjpeg-turbo` → GPU texture).
- For zero-CPU lossless recording on Windows: save the incoming MJPEG frames directly into an MKV/AVI container (`ffmpeg -i http://192.168.3.101:8081/stream -c:v copy out.mkv`) without re-encoding.
- Camera hardware V4L2 controls already verified on EMEET S600 (`v4l2-ctl -d /dev/video0 --list-ctrls`): `auto_exposure`, `exposure_time_absolute`, `power_line_frequency` (default 50Hz), `focus_automatic_continuous`, `focus_absolute` (0–1023), `zoom_absolute` (100–150), `brightness/contrast/saturation/sharpness`. If requested, expose `GET/POST /camera-ctrl` in `cam_server.py`.
