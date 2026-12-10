#!/usr/bin/env python3
"""
Orange Pi 4 Pro 方案 A 高性能无线摄像头服务端
- 零拷贝 MJPEG 采集（ffmpeg -c:v copy），低 CPU 占用、超低延迟
- 支持多档位热切换（720p60 / 1080p30 / 1440p30 / 1080p60 / 4k30），不断开已有前端连接
- 按需推流 + 智能待机（无观看时网络流量归零，超时自动释放 USB 摄像头）
- 自动发现 V4L2 MJPG 摄像头并支持热插拔自恢复
- 提供实时状态监控 API（FPS / Mbps / 温度 / CPU / Wi-Fi 信号与频段）与 CORS 支持
"""

import array
import fcntl
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

TIOCOUTQ = 0x5411  # Linux ioctl: 当前内核 TCP Send-Q 未发送字节数

# ---------------- 配置 ----------------
CAM_NAME = os.environ.get("CAM_NAME", socket.gethostname())
PORT = int(os.environ.get("CAM_PORT", "8081"))
HOST = os.environ.get("CAM_HOST", "0.0.0.0")
CONFIG_DEVICE = os.environ.get("CAM_DEVICE", "auto")
DEFAULT_PROFILE = os.environ.get("CAM_PROFILE", "1080p60")
DEFAULT_ROTATE = int(os.environ.get("CAM_ROTATE", "0"))
IDLE_STANDBY_S = float(os.environ.get("CAM_IDLE_STANDBY_S", "25"))
STATE_FILE = os.environ.get("CAM_STATE_FILE", "/var/lib/orangepi-cam/state.json")

PROFILES = {
    "720p60":  {"width": 1280, "height": 720,  "fps": 60, "label": "720p 60fps (四分屏高帧)"},
    "1080p30": {"width": 1920, "height": 1080, "fps": 30, "label": "1080p 30fps (四分屏高清)"},
    "1440p30": {"width": 2560, "height": 1440, "fps": 30, "label": "2K 30fps (均衡超清)"},
    "1080p60": {"width": 1920, "height": 1080, "fps": 60, "label": "1080p 60fps (单路极限高帧)"},
    "4k30":    {"width": 3840, "height": 2160, "fps": 30, "label": "4K 30fps (单路极限超清)"},
}

SOI = b"\xff\xd8\xff"
SOS = b"\xff\xda"
EOI = b"\xff\xd9"
BOUNDARY = b"frame"
WATCHDOG_TIMEOUT_S = float(os.environ.get("CAM_WATCHDOG_S", "4.5"))


def log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def discover_camera_device(preferred: str = "auto") -> str:
    if preferred and preferred != "auto":
        if os.path.exists(preferred):
            return preferred
        return ""

    # 扫描 /dev/video0..9，寻找支持 MJPG 捕获的真实视频设备
    candidates = []
    for idx in range(10):
        dev = f"/dev/video{idx}"
        if not os.path.exists(dev):
            continue
        try:
            out = subprocess.check_output(
                ["v4l2-ctl", "-d", dev, "--list-formats"],
                stderr=subprocess.DEVNULL,
                timeout=2,
                text=True,
            )
            if "MJPG" in out:
                candidates.append(dev)
        except Exception:
            continue
    return candidates[0] if candidates else ""


class SystemMetrics:
    """后台低频采集 CPU 占用、SoC 温度与 Wi-Fi 链路状态（不阻塞视频推流）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data = {
            "cpu_percent": 0.0,
            "cpu_temp_c": None,
            "wifi_signal_dbm": None,
            "wifi_freq_mhz": None,
            "wifi_tx_mbps": None,
            "wifi_ssid": "",
        }
        self._prev_total = 0
        self._prev_idle = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="metrics", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._data)

    def _read_cpu_percent(self) -> float:
        try:
            with open("/proc/stat", "r", encoding="utf-8") as f:
                parts = f.readline().split()
            vals = [int(x) for x in parts[1:9]]
            idle = vals[3] + vals[4]
            total = sum(vals)
            if self._prev_total > 0 and total > self._prev_total:
                dt = total - self._prev_total
                di = idle - self._prev_idle
                pct = max(0.0, min(100.0, (dt - di) * 100.0 / dt))
            else:
                pct = 0.0
            self._prev_total = total
            self._prev_idle = idle
            return round(pct, 1)
        except Exception:
            return 0.0

    def _read_temp(self):
        for zone in ("/sys/class/thermal/thermal_zone0/temp", "/sys/class/thermal/thermal_zone1/temp"):
            try:
                with open(zone, "r", encoding="utf-8") as f:
                    val = int(f.read().strip())
                return round(val / 1000.0 if val > 1000 else float(val), 1)
            except Exception:
                continue
        return None

    def _read_wifi(self) -> dict:
        info = {"wifi_signal_dbm": None, "wifi_freq_mhz": None, "wifi_tx_mbps": None, "wifi_ssid": ""}
        try:
            out = subprocess.check_output(
                ["iw", "dev", "wlan0", "link"],
                stderr=subprocess.DEVNULL,
                timeout=1.5,
                text=True,
            )
            m = re.search(r"SSID:\s*(.+)", out)
            if m:
                info["wifi_ssid"] = m.group(1).strip()
            m = re.search(r"freq:\s*(\d+)", out)
            if m:
                info["wifi_freq_mhz"] = int(m.group(1))
            m = re.search(r"signal:\s*(-?\d+)", out)
            if m:
                info["wifi_signal_dbm"] = int(m.group(1))
            m = re.search(r"tx bitrate:\s*([\d.]+)\s*MBit/s", out)
            if m:
                info["wifi_tx_mbps"] = round(float(m.group(1)), 1)
        except Exception:
            pass
        return info

    def _loop(self) -> None:
        while not self._stop.is_set():
            cpu = self._read_cpu_percent()
            temp = self._read_temp()
            wifi = self._read_wifi()
            with self._lock:
                self._data["cpu_percent"] = cpu
                self._data["cpu_temp_c"] = temp
                self._data.update(wifi)
            self._stop.wait(2.0)


class CameraManager:
    """管理单个 USB 摄像头的零拷贝 MJPEG 采集、档位热切换与按需待机。"""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._restart_flag = threading.Event()
        self._wake_event = threading.Event()
        # 控制唤醒管道：用于瞬间打断 select() 触发切档或退出，彻底避免多线程并发杀进程
        self._ctrl_r, self._ctrl_w = os.pipe()
        os.set_blocking(self._ctrl_r, False)
        os.set_blocking(self._ctrl_w, False)

        self._profile = DEFAULT_PROFILE if DEFAULT_PROFILE in PROFILES else "1080p60"
        self._rotate = DEFAULT_ROTATE if DEFAULT_ROTATE in (0, 90, 180, 270) else 0
        self._load_persisted_state()

        self._device = ""
        self._state = "standby"
        self._last_error = ""
        self._proc = None

        self._seq = 0
        self._latest_frame = b""
        self._latest_ts = 0.0
        self._frame_history = deque()  # (timestamp, byte_len)
        self._clients = 0
        self._last_activity = 0.0
        self._started_at = time.monotonic()
        self._watchdog_restarts = 0

        self._thread = threading.Thread(target=self._capture_loop, name="capture", daemon=True)
        self._thread.start()

    def _load_persisted_state(self) -> None:
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if saved.get("profile") in PROFILES:
                self._profile = saved["profile"]
            if saved.get("rotate") in (0, 90, 180, 270):
                self._rotate = int(saved["rotate"])
        except Exception:
            pass

    def _save_persisted_state(self) -> None:
        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump({"profile": self._profile, "rotate": self._rotate}, f)
        except Exception:
            pass

    def _signal_capture(self) -> None:
        self._wake_event.set()
        try:
            os.write(self._ctrl_w, b"x")
        except OSError:
            pass

    def _drain_ctrl_pipe(self) -> None:
        try:
            while os.read(self._ctrl_r, 64):
                pass
        except OSError:
            pass

    def stop(self) -> None:
        self._stop.set()
        self._signal_capture()
        with self._cond:
            self._cond.notify_all()
        self._thread.join(timeout=4.0)
        for fd in (self._ctrl_r, self._ctrl_w):
            try:
                os.close(fd)
            except OSError:
                pass

    def _terminate_proc(self, proc) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except Exception:
                    proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except Exception:
                        proc.kill()
                    proc.wait(timeout=1.5)
        except Exception:
            pass
        finally:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass

    def _cleanup_stray_device_holder(self, dev: str) -> None:
        """若发生异常残留占用设备，仅清理当前用户遗留的 ffmpeg 采集进程。"""
        try:
            subprocess.run(
                ["pkill", "-KILL", "-f", f"ffmpeg.*-i {dev}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
        except Exception:
            pass

    def register_client(self) -> None:
        with self._cond:
            self._clients += 1
            self._last_activity = time.monotonic()
            self._wake_event.set()

    def unregister_client(self) -> None:
        with self._cond:
            self._clients = max(0, self._clients - 1)
            self._last_activity = time.monotonic()

    def wake_for_snapshot(self, timeout: float = 4.0) -> bytes:
        with self._cond:
            self._last_activity = time.monotonic()
            self._wake_event.set()
            if self._latest_frame and (time.monotonic() - self._latest_ts) < 1.5 and self._state == "streaming":
                return self._latest_frame
            target_seq = self._seq
            deadline = time.monotonic() + timeout
            while self._seq <= target_seq and not self._stop.is_set():
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(timeout=min(rem, 0.5))
            return self._latest_frame

    def set_profile(self, profile=None, rotate=None, wake: bool = False) -> dict:
        need_restart = False
        with self._cond:
            if profile is not None:
                if profile not in PROFILES:
                    raise ValueError(f"不支持的档位: {profile}，可选: {', '.join(PROFILES.keys())}")
                if profile != self._profile:
                    self._profile = profile
                    need_restart = True
            if rotate is not None:
                r = int(rotate) % 360
                if r not in (0, 90, 180, 270):
                    raise ValueError("rotate 仅支持 0, 90, 180, 270")
                self._rotate = r
            if wake:
                self._last_activity = time.monotonic()
                self._wake_event.set()
            if need_restart:
                self._frame_history.clear()
                self._restart_flag.set()
                self._signal_capture()
            elif wake:
                self._signal_capture()
            self._save_persisted_state()

        if need_restart:
            log(f"请求切换档位 -> {self._profile} (rotate={self._rotate})")

        return self.status()

    def wait_next_frame(self, last_seq: int, timeout: float = 2.0):
        with self._cond:
            if self._seq == last_seq:
                self._cond.wait(timeout=timeout)
            return self._seq, self._latest_frame

    def status(self, sys_metrics: dict = None) -> dict:
        now = time.monotonic()
        with self._cond:
            prof = PROFILES[self._profile]
            cutoff = now - 2.0
            while self._frame_history and self._frame_history[0][0] < cutoff:
                self._frame_history.popleft()

            n = len(self._frame_history)
            if n >= 2:
                span = max(0.001, self._frame_history[-1][0] - self._frame_history[0][0])
                actual_fps = round((n - 1) / span, 1)
                total_bytes = sum(sz for _, sz in self._frame_history)
                bitrate_mbps = round((total_bytes * 8.0) / (span * 1_000_000.0), 2)
                avg_kb = round((total_bytes / n) / 1024.0, 1)
            else:
                actual_fps = 0.0
                bitrate_mbps = 0.0
                avg_kb = round(len(self._latest_frame) / 1024.0, 1) if self._latest_frame else 0.0

            frame_age = round(now - self._latest_ts, 2) if self._latest_ts > 0 else None
            data = {
                "name": CAM_NAME,
                "hostname": socket.gethostname(),
                "state": self._state,
                "profile": self._profile,
                "profile_label": prof["label"],
                "profiles": {k: {"width": v["width"], "height": v["height"], "fps": v["fps"], "label": v["label"]} for k, v in PROFILES.items()},
                "width": prof["width"],
                "height": prof["height"],
                "target_fps": prof["fps"],
                "actual_fps": actual_fps,
                "bitrate_mbps": bitrate_mbps,
                "frame_kb": avg_kb,
                "rotate": self._rotate,
                "clients": self._clients,
                "device": self._device,
                "last_frame_age_s": frame_age,
                "uptime_s": int(now - self._started_at),
                "watchdog_restarts": self._watchdog_restarts,
                "last_error": self._last_error,
            }
        if sys_metrics:
            data.update(sys_metrics)
        return data

    def _should_be_active(self) -> bool:
        with self._cond:
            if self._clients > 0:
                return True
            if IDLE_STANDBY_S <= 0:
                return True
            return (time.monotonic() - self._last_activity) < IDLE_STANDBY_S

    def _capture_loop(self) -> None:
        while not self._stop.is_set():
            if not self._should_be_active():
                with self._cond:
                    if self._state != "standby":
                        self._state = "standby"
                        self._frame_history.clear()
                        log("无观看连接超时，摄像头进入低功耗待机状态")
                self._wake_event.wait(timeout=0.5)
                self._wake_event.clear()
                continue

            self._drain_ctrl_pipe()
            self._restart_flag.clear()
            dev = discover_camera_device(CONFIG_DEVICE)
            if not dev:
                with self._cond:
                    self._device = ""
                    self._state = "no_camera"
                    self._last_error = "未检测到支持 MJPG 的 USB 摄像头"
                    self._frame_history.clear()
                time.sleep(2.0)
                continue

            with self._cond:
                self._device = dev
                prof_key = self._profile
                prof = PROFILES[prof_key]
                self._state = "starting"
                self._last_error = ""

            cmd = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel", "error",
                "-nostdin",
                "-fflags", "nobuffer",
                "-flags", "low_delay",
                "-f", "v4l2",
                "-input_format", "mjpeg",
                "-video_size", f"{prof['width']}x{prof['height']}",
                "-framerate", str(prof["fps"]),
                "-i", dev,
                "-c:v", "copy",
                "-f", "mjpeg",
                "-",
            ]
            log(f"启动采集: {dev} {prof['width']}x{prof['height']}@{prof['fps']}fps ({prof_key})")

            proc = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                    start_new_session=True,
                )
                self._proc = proc
            except Exception as exc:
                with self._cond:
                    self._state = "error"
                    self._last_error = str(exc)
                time.sleep(2.0)
                continue

            buf = bytearray()
            fd = proc.stdout.fileno()
            last_frame_ok = time.monotonic()
            try:
                while not self._stop.is_set() and not self._restart_flag.is_set():
                    if not self._should_be_active():
                        break
                    ready, _, _ = select.select([fd, self._ctrl_r], [], [], 1.5)
                    if self._ctrl_r in ready:
                        self._drain_ctrl_pipe()
                        if self._stop.is_set() or self._restart_flag.is_set() or not self._should_be_active():
                            break
                    if fd not in ready:
                        if not self._should_be_active():
                            break
                        if (time.monotonic() - last_frame_ok) >= WATCHDOG_TIMEOUT_S:
                            with self._cond:
                                self._watchdog_restarts += 1
                                self._last_error = f"看门狗超时({WATCHDOG_TIMEOUT_S}s 无新帧)，自动重启采集"
                            log(self._last_error)
                            break
                        continue
                    chunk = os.read(fd, 131072)
                    if not chunk:
                        break
                    buf.extend(chunk)

                    # 解析完整 JPEG 帧（先定位 SOI=ffd8ff，再跳过 APP/EXIF 头定位 SOS=ffda，最后找 EOI=ffd9）
                    while True:
                        start = buf.find(SOI)
                        if start < 0:
                            if len(buf) > 4:
                                del buf[:-4]
                            break
                        if start > 0:
                            del buf[:start]
                        sos = buf.find(SOS, 3)
                        if sos < 0:
                            if len(buf) > 4 * 1024 * 1024:
                                buf.clear()
                            break
                        end = buf.find(EOI, sos + 2)
                        if end < 0:
                            # 防止异常数据无限膨胀（单帧 4K MJPEG 一般 < 1.5MB）
                            if len(buf) > 4 * 1024 * 1024:
                                buf.clear()
                            break
                        frame = bytes(buf[: end + 2])
                        del buf[: end + 2]
                        if len(frame) < 1024:
                            continue
                        now = time.monotonic()
                        last_frame_ok = now
                        with self._cond:
                            self._latest_frame = frame
                            self._latest_ts = now
                            self._seq += 1
                            self._state = "streaming"
                            self._last_error = ""
                            self._frame_history.append((now, len(frame)))
                            cutoff = now - 2.5
                            while self._frame_history and self._frame_history[0][0] < cutoff:
                                self._frame_history.popleft()
                            self._cond.notify_all()
            except Exception as exc:
                with self._cond:
                    self._last_error = f"读取帧异常: {exc}"
            finally:
                err_text = ""
                try:
                    if proc and proc.stderr and proc.poll() is not None:
                        err_text = proc.stderr.read(512).decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
                self._terminate_proc(proc)
                self._proc = None
                if "Device or resource busy" in err_text:
                    log(f"检测到 {dev} 残留占用，执行自愈清理...")
                    self._cleanup_stray_device_holder(dev)
                    time.sleep(0.5)
                if not self._stop.is_set() and not self._restart_flag.is_set() and self._should_be_active():
                    with self._cond:
                        self._state = "reconnecting"
                        self._last_error = err_text or self._last_error or "采集进程意外退出，正在重连"
                        self._frame_history.clear()
                    log(f"采集中断，1.0s 后重试: {self._last_error}")
                    time.sleep(1.0)


CAM: CameraManager = None
METRICS: SystemMetrics = None


STANDALONE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Orange Pi 无线摄像头节点</title>
<style>
  *{box-sizing:border-box}
  html,body{margin:0;height:100%;background:#090d12;color:#e6edf3;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;overflow:hidden}
  #stage{position:fixed;inset:0;display:flex;align-items:center;justify-content:center}
  #v{max-width:100%;max-height:100%;object-fit:contain;background:#000}
  #hud{position:fixed;top:12px;left:12px;right:12px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;background:rgba(13,17,23,.78);backdrop-filter:blur(8px);padding:8px 14px;border-radius:10px;border:1px solid rgba(255,255,255,.1);font-size:13px}
  .pills{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
  button{background:#21262d;color:#e6edf3;border:1px solid #30363d;border-radius:6px;padding:5px 10px;cursor:pointer;font-size:12px}
  button:hover{background:#30363d}
  button.active{background:#238636;border-color:#2ea043}
  .dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#3fb950;margin-right:6px}
</style>
</head>
<body>
<div id="stage"><img id="v" src="/stream" alt="live"></div>
<div id="hud">
  <div><span class="dot"></span><b id="name">...</b> · <span id="stat">连接中...</span></div>
  <div class="pills" id="btns"></div>
</div>
<script>
const v = document.getElementById('v');
const stat = document.getElementById('stat');
const nameEl = document.getElementById('name');
const btns = document.getElementById('btns');
let currentProfile = '';
let currentRotate = 0;

async function setProfile(p) {
  await fetch('/profile', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({profile:p})});
  refresh();
}
async function rotate90() {
  const next = (currentRotate + 90) % 360;
  await fetch('/profile', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({rotate:next})});
  refresh();
}
async function refresh() {
  try {
    const r = await fetch('/status');
    const s = await r.json();
    nameEl.textContent = s.name;
    currentProfile = s.profile;
    currentRotate = s.rotate || 0;
    v.style.transform = `rotate(${currentRotate}deg)`;
    stat.textContent = `${s.width}x${s.height} | ${s.actual_fps}/${s.target_fps} fps | ${s.bitrate_mbps} Mbps | CPU ${s.cpu_percent}% | ${s.cpu_temp_c ?? '--'}°C | Wi-Fi ${s.wifi_signal_dbm ?? '--'} dBm`;
    if (!btns.dataset.init) {
      btns.dataset.init = '1';
      Object.keys(s.profiles).forEach(k => {
        const b = document.createElement('button');
        b.textContent = k;
        b.dataset.p = k;
        b.onclick = () => setProfile(k);
        btns.appendChild(b);
      });
      const rb = document.createElement('button');
      rb.textContent = '旋转90°';
      rb.onclick = rotate90;
      btns.appendChild(rb);
      const sb = document.createElement('button');
      sb.textContent = '抓拍';
      sb.onclick = () => window.open('/snapshot.jpg?t=' + Date.now(), '_blank');
      btns.appendChild(sb);
    }
    [...btns.querySelectorAll('button[data-p]')].forEach(b => b.classList.toggle('active', b.dataset.p === currentProfile));
  } catch (e) {}
}
refresh();
setInterval(refresh, 1500);
</script>
</body>
</html>
"""


class FastCamServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def process_request(self, request, client_address):
        try:
            request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # 控制发送缓冲避免弱网时内核积压十几帧旧画面造成 1 秒+ 缓冲延迟
            request.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 512 * 1024)
            if hasattr(socket, "TCP_NOTSENT_LOWAT"):
                request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NOTSENT_LOWAT, 131072)
        except Exception:
            pass
        super().process_request(request, client_address)


def get_tcp_outq(sock) -> int:
    try:
        buf = array.array("i", [0])
        fcntl.ioctl(sock.fileno(), TIOCOUTQ, buf, True)
        return int(buf[0])
    except Exception:
        return 0


class CamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")

    def _send_json(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            body = STANDALONE_HTML.encode("utf-8")
            self.send_response(200)
            self._cors_headers()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/status":
            self._send_json(200, CAM.status(METRICS.snapshot()))
            return

        if path in ("/snapshot.jpg", "/snapshot", "/snap"):
            frame = CAM.wake_for_snapshot(timeout=4.0)
            if not frame:
                self._send_json(503, {"error": "暂无可用画面", "status": CAM.status(METRICS.snapshot())})
                return
            self.send_response(200)
            self._cors_headers()
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(frame)))
            self.end_headers()
            self.wfile.write(frame)
            return

        if path == "/stream":
            max_fps = 0.0
            if "max_fps" in qs:
                try:
                    max_fps = max(0.0, float(qs["max_fps"][0]))
                except Exception:
                    max_fps = 0.0
            self._handle_stream(max_fps=max_fps)
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/profile":
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(min(length, 8192)) if length > 0 else b""
            data = {}
            if body:
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    self._send_json(400, {"error": "JSON 格式错误"})
                    return
            profile = data.get("profile") or (qs.get("profile", [None])[0])
            rotate = data.get("rotate") if "rotate" in data else (qs.get("rotate", [None])[0])
            wake = bool(data.get("wake", profile is not None))
            try:
                st = CAM.set_profile(profile=profile, rotate=rotate, wake=wake)
                st.update(METRICS.snapshot())
                self._send_json(200, st)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return

        self._send_json(404, {"error": "Not found"})

    def _handle_stream(self, max_fps: float = 0.0):
        self.connection.settimeout(5.0)
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY.decode()}")
        self.send_header("Connection", "close")
        self.end_headers()

        CAM.register_client()
        last_seq = 0
        min_interval = (1.0 / max_fps) if max_fps > 0 else 0.0
        last_send = 0.0
        try:
            while True:
                seq, frame = CAM.wait_next_frame(last_seq, timeout=2.0)
                if not frame or seq == last_seq:
                    continue
                if min_interval > 0:
                    now = time.monotonic()
                    if (now - last_send) < min_interval:
                        last_seq = seq
                        continue
                    last_send = now
                last_seq = seq
                # 防缓冲膨胀（Bufferbloat）：若内核发送队列还压着超过 1 帧的数据，跳过旧帧等待最新帧
                outq_limit = max(len(frame), 131072)
                if get_tcp_outq(self.connection) > outq_limit:
                    time.sleep(0.008)
                    continue
                packet = (
                    b"--" + BOUNDARY + b"\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(frame)).encode() + b"\r\n\r\n"
                    + frame + b"\r\n"
                )
                self.wfile.write(packet)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, socket.timeout, OSError):
            pass
        finally:
            CAM.unregister_client()


def main():
    global CAM, METRICS
    METRICS = SystemMetrics()
    CAM = CameraManager()
    srv = FastCamServer((HOST, PORT), CamHandler)
    log(f"Orange Pi 无线摄像头服务启动: http://{HOST}:{PORT} (name={CAM_NAME}, default={DEFAULT_PROFILE})")

    def shutdown_handler(signum, _frame):
        log(f"收到信号 {signum}，正在关闭服务...")
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown_handler)
    signal.signal(signal.SIGINT, shutdown_handler)

    try:
        srv.serve_forever()
    finally:
        CAM.stop()
        METRICS.stop()
        srv.server_close()
        log("服务已退出")


if __name__ == "__main__":
    main()
