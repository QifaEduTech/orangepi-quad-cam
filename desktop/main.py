#!/usr/bin/env python3
"""
Orange Pi 4 路无线高清摄像头 — 原生桌面监控端（PySide6 / Qt6）
特性：
- 真原生桌面渲染（非 Electron），底层使用 Qt 编译版 libjpeg-turbo 解码，CPU/内存开销远低于浏览器
- 独立原生 Socket 拉流 + O(1) Content-Length 精准拆帧 + 切单路 0ms 强断其余 3 路 TCP
- 永远只保留最新一帧（零积压低延迟）+ 5 秒无帧自动重连看门狗
- 自选机位分屏 ↔ 单路全屏智能联动切档（720p60 / 1080p60 / 4k30）
- 原生零 CPU 无损录像落盘（检测到 ffmpeg 自动封装 MKV；无 ffmpeg 自动直存标准 .mjpg 流）
- 全离线零依赖，支持 Windows / macOS / Linux，复用香橙派 :8081 同一套 HTTP API
"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import math
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPixmap, QTransform
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
WORK_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CONFIG_FILE = WORK_DIR / "config.json"
CAPTURES_DIR = WORK_DIR / "captures"
RECORDINGS_DIR = WORK_DIR / "recordings"

PROFILES = ["720p60", "1080p30", "1440p30", "1080p60", "4k30"]

DEFAULT_CONFIG = {
    "quad_profile": "720p60",
    "single_profile": "1080p60",
    "smart_switch": True,
    "cameras": [
        {"name": "1号机 · CAM1", "url": "http://192.168.3.5:8081", "enabled": True},
        {"name": "2号机 · CAM2", "url": "http://192.168.3.7:8081", "enabled": True},
        {"name": "3号机 · CAM3", "url": "http://192.168.3.6:8081", "enabled": True},
        {"name": "4号机 · CAM4", "url": "http://192.168.3.3:8081", "enabled": True},
    ],
}


def clean_url(url: str) -> str:
    return (url or "").strip().rstrip("/")


def load_config() -> dict:
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data.get("cameras"), list) and data["cameras"]:
                for i, cam in enumerate(data["cameras"]):
                    cam.setdefault("selected", not data.get("split") or str(i + 1) in data["split"])
                return {
                    "quad_profile": data.get("quad_profile", DEFAULT_CONFIG["quad_profile"]),
                    "single_profile": data.get("single_profile", DEFAULT_CONFIG["single_profile"]),
                    "smart_switch": data.get("smart_switch", True),
                    "cameras": data["cameras"],
                }
    except Exception:
        pass
    return json.loads(json.dumps(DEFAULT_CONFIG))


def save_config(cfg: dict) -> None:
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def http_json(url: str, method: str = "GET", payload: dict = None, timeout: float = 2.0) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class LosslessRecorder:
    """零转码无损录像器：有 ffmpeg 时直封 MKV；无 ffmpeg 时原生直存 .mjpg 文件。"""

    def __init__(self, cam_tag: str):
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        self._lock = threading.Lock()
        self._proc = None
        self._file = None
        self.started_at = time.monotonic()
        self.frames = 0
        self.bytes_written = 0

        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            self.path = RECORDINGS_DIR / f"{cam_tag}_{ts}.mkv"
            cmd = [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel", "error",
                "-y",
                "-use_wallclock_as_timestamps", "1",
                "-f", "mjpeg",
                "-i", "pipe:0",
                "-c:v", "copy",
                str(self.path),
            ]
            kwargs = {}
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
        else:
            self.path = RECORDINGS_DIR / f"{cam_tag}_{ts}.mjpg"
            self._file = open(self.path, "wb")

    def write_frame(self, jpeg: bytes) -> None:
        with self._lock:
            try:
                if self._proc and self._proc.stdin:
                    self._proc.stdin.write(jpeg)
                elif self._file:
                    self._file.write(jpeg)
                self.frames += 1
                self.bytes_written += len(jpeg)
            except Exception:
                pass

    def duration_s(self) -> int:
        return int(time.monotonic() - self.started_at)

    def close(self) -> Path:
        with self._lock:
            if self._proc:
                try:
                    if self._proc.stdin:
                        self._proc.stdin.close()
                    self._proc.wait(timeout=3.0)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
                self._proc = None
            if self._file:
                try:
                    self._file.close()
                except Exception:
                    pass
                self._file = None
        return self.path


class StreamWorker(QObject):
    """每路独立的原生 Socket MJPEG 接收与解码线程（零积压、0ms 瞬断、5 秒断线自愈）。"""

    frame_ready = Signal(int, QImage)
    connection_changed = Signal(int, bool)

    def __init__(self, idx: int):
        super().__init__()
        self.idx = idx
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._sock = None
        self._thread = None
        self._url = ""
        self._rotate = 0
        self._recorder: LosslessRecorder = None
        self._latest_jpeg = None
        self._render_times = deque()
        self._decoding_busy = False

    def set_rotate(self, deg: int) -> None:
        with self._lock:
            self._rotate = int(deg) % 360

    def is_recording(self) -> bool:
        with self._lock:
            return self._recorder is not None

    def recording_seconds(self) -> int:
        with self._lock:
            return self._recorder.duration_s() if self._recorder else 0

    def toggle_recording(self, cam_tag: str):
        with self._lock:
            if self._recorder is not None:
                rec = self._recorder
                self._recorder = None
                path = rec.close()
                return False, path
            rec = LosslessRecorder(cam_tag)
            self._recorder = rec
            return True, rec.path

    def get_render_fps(self) -> float:
        now = time.monotonic()
        with self._lock:
            cutoff = now - 1.5
            while self._render_times and self._render_times[0] < cutoff:
                self._render_times.popleft()
            if len(self._render_times) < 2:
                return 0.0
            span = max(0.05, self._render_times[-1] - self._render_times[0])
            return round((len(self._render_times) - 1) / span, 1)

    def get_latest_jpeg(self) -> bytes:
        with self._lock:
            return self._latest_jpeg or b""

    def start(self, base_url: str) -> None:
        target = clean_url(base_url)
        if not target:
            self.stop()
            return
        with self._lock:
            if self._thread and self._thread.is_alive() and self._url == target and not self._stop_event.is_set():
                return
        self.stop()
        self._url = target
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name=f"cam-stream-{self.idx}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            sock = self._sock
            self._sock = None
            rec = self._recorder
            self._recorder = None
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
        if rec:
            rec.close()
        if self._thread and self._thread.is_alive() and threading.current_thread() != self._thread:
            self._thread.join(timeout=1.5)
        self._thread = None
        with self._lock:
            self._render_times.clear()
        self.connection_changed.emit(self.idx, False)

    def _run_loop(self) -> None:
        parsed = urlsplit(self._url)
        host = parsed.hostname
        port = parsed.port or 80
        base_path = parsed.path.rstrip("/")
        req_path = f"{base_path}/stream?t={int(time.time() * 1000)}"

        while not self._stop_event.is_set():
            sock = None
            try:
                sock = socket.create_connection((host, port), timeout=3.0)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2 * 1024 * 1024)
                sock.settimeout(5.0)  # 5 秒无数据自动触发断线自愈重连
                with self._lock:
                    if self._stop_event.is_set():
                        sock.close()
                        return
                    self._sock = sock

                req_raw = (
                    f"GET {req_path} HTTP/1.1\r\n"
                    f"Host: {host}:{port}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("ascii")
                sock.sendall(req_raw)

                buf = bytearray()
                # 跳过 HTTP 响应头
                while not self._stop_event.is_set():
                    chunk = sock.recv(65536)
                    if not chunk:
                        raise ConnectionError("EOF before HTTP header")
                    buf.extend(chunk)
                    sep = buf.find(b"\r\n\r\n")
                    if sep >= 0:
                        del buf[: sep + 4]
                        break
                    if len(buf) > 16384:
                        raise ConnectionError("HTTP header too large")

                self.connection_changed.emit(self.idx, True)

                # O(1) Content-Length 精准拆帧循环
                while not self._stop_event.is_set():
                    chunk = sock.recv(131072)
                    if not chunk:
                        break
                    buf.extend(chunk)

                    latest_in_batch = None
                    while True:
                        hdr_end = buf.find(b"\r\n\r\n")
                        if hdr_end < 0:
                            if len(buf) > 4096:
                                buf.clear()
                            break
                        hdr_txt = buf[:hdr_end].decode("ascii", errors="ignore")
                        m = re.search(r"Content-Length:\s*(\d+)", hdr_txt, re.I)
                        if not m:
                            del buf[: hdr_end + 4]
                            continue
                        flen = int(m.group(1))
                        body_start = hdr_end + 4
                        if flen <= 0 or flen > 8 * 1024 * 1024:
                            del buf[:body_start]
                            continue
                        if len(buf) < body_start + flen:
                            break
                        frame_bytes = bytes(buf[body_start : body_start + flen])
                        del buf[: body_start + flen]
                        if len(buf) >= 2 and buf[:2] == b"\r\n":
                            del buf[:2]

                        # 录像保留完整每一帧，显示只保留本批最新帧（零积压）
                        with self._lock:
                            self._latest_jpeg = frame_bytes
                            rec = self._recorder
                        if rec:
                            rec.write_frame(frame_bytes)
                        latest_in_batch = frame_bytes

                    if latest_in_batch is not None:
                        img = QImage.fromData(latest_in_batch, "JPG")
                        if not img.isNull():
                            with self._lock:
                                rot = self._rotate
                                self._render_times.append(time.monotonic())
                            if rot in (90, 180, 270):
                                img = img.transformed(QTransform().rotate(rot))
                            self.frame_ready.emit(self.idx, img)
            except Exception:
                pass
            finally:
                with self._lock:
                    if self._sock is sock:
                        self._sock = None
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass
                self.connection_changed.emit(self.idx, False)
                if not self._stop_event.is_set():
                    self._stop_event.wait(1.2)


class VideoCanvas(QWidget):
    """原生 GPU 合成画布：支持等比无裁边显示与点击切全屏。"""

    clicked = Signal()

    def __init__(self, idx: int, title: str):
        super().__init__()
        self.idx = idx
        self.title = title
        self.placeholder_text = "正在连接视频流..."
        self._pixmap: QPixmap = None
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(160, 90)
        self.setCursor(Qt.PointingHandCursor)

    def set_frame(self, img: QImage) -> None:
        self._pixmap = QPixmap.fromImage(img)
        self.update()

    def clear_frame(self, msg: str = "") -> None:
        self._pixmap = None
        if msg:
            self.placeholder_text = msg
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#05070a"))
        if self._pixmap and not self._pixmap.isNull():
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            scaled = self._pixmap.scaled(self.size(), Qt.KeepAspectRatio, Qt.FastTransformation)
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)
        else:
            painter.setPen(QColor("#334155"))
            painter.setFont(QFont("Microsoft YaHei", 20, QFont.Bold))
            painter.drawText(self.rect().adjusted(0, -18, 0, -18), Qt.AlignCenter, f"CAM {self.idx + 1}")
            painter.setPen(QColor("#8b949e"))
            painter.setFont(QFont("Microsoft YaHei", 10))
            painter.drawText(self.rect().adjusted(0, 22, 0, 22), Qt.AlignCenter, self.placeholder_text)


class CameraTile(QWidget):
    """单路视频卡片：包含原生画布 + 顶部实时状态栏 + 底部控制栏。"""

    request_toggle_view = Signal(int)
    request_profile = Signal(int, str)
    request_rotate = Signal(int)
    request_snapshot = Signal(int)
    request_record = Signal(int)

    def __init__(self, idx: int, name: str):
        super().__init__()
        self.idx = idx
        self.setStyleSheet(
            """
            CameraTile { background: #000; border: 1px solid #263142; border-radius: 6px; }
            QLabel { color: #e6edf3; font-size: 12px; }
            QPushButton {
                background: #18202c; color: #e6edf3; border: 1px solid #2e3b4e;
                border-radius: 4px; padding: 2px 7px; font-size: 11px;
            }
            QPushButton:hover { background: #263449; border-color: #3b82f6; }
            QPushButton[active="true"] { background: #2f81f7; border-color: #2f81f7; color: #fff; font-weight: 600; }
            QPushButton[rec="true"] { background: #dc2626; border-color: #ef4444; color: #fff; font-weight: 600; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 顶部 HUD
        self.hud_top = QWidget()
        self.hud_top.setStyleSheet("background: #101622; border-bottom: 1px solid #1e293b;")
        top_lay = QHBoxLayout(self.hud_top)
        top_lay.setContentsMargins(8, 4, 8, 4)
        self.lbl_dot = QLabel("●")
        self.lbl_dot.setStyleSheet("color: #64748b; font-size: 12px;")
        self.lbl_title = QLabel(f"<b>{name}</b>")
        self.lbl_rec = QLabel("")
        self.lbl_rec.setStyleSheet("color: #ef4444; font-weight: 700;")
        self.lbl_stats = QLabel("--")
        self.lbl_stats.setStyleSheet("color: #cbd5e1; font-size: 11px;")
        top_lay.addWidget(self.lbl_dot)
        top_lay.addWidget(self.lbl_title)
        top_lay.addWidget(self.lbl_rec)
        top_lay.addStretch(1)
        top_lay.addWidget(self.lbl_stats)

        # 画布
        self.canvas = VideoCanvas(idx, name)
        self.canvas.clicked.connect(lambda: self.request_toggle_view.emit(self.idx))

        # 底部 HUD
        self.hud_bottom = QWidget()
        self.hud_bottom.setStyleSheet("background: #101622; border-top: 1px solid #1e293b;")
        bot_lay = QHBoxLayout(self.hud_bottom)
        bot_lay.setContentsMargins(8, 4, 8, 4)
        bot_lay.setSpacing(4)

        self.profile_btns = {}
        for p in PROFILES:
            btn = QPushButton(p)
            btn.clicked.connect(lambda _=False, prof=p: self.request_profile.emit(self.idx, prof))
            self.profile_btns[p] = btn
            bot_lay.addWidget(btn)

        bot_lay.addStretch(1)

        self.btn_rec = QPushButton("录像 [R]")
        self.btn_rec.clicked.connect(lambda: self.request_record.emit(self.idx))
        self.btn_rot = QPushButton("旋转90°")
        self.btn_rot.clicked.connect(lambda: self.request_rotate.emit(self.idx))
        self.btn_snap = QPushButton("抓拍")
        self.btn_snap.clicked.connect(lambda: self.request_snapshot.emit(self.idx))
        self.btn_view = QPushButton("全屏此路")
        self.btn_view.clicked.connect(lambda: self.request_toggle_view.emit(self.idx))

        for b in (self.btn_rec, self.btn_rot, self.btn_snap, self.btn_view):
            bot_lay.addWidget(b)

        root.addWidget(self.hud_top)
        root.addWidget(self.canvas, 1)
        root.addWidget(self.hud_bottom)

    def set_hud_visible(self, visible: bool) -> None:
        self.hud_top.setVisible(visible)
        self.hud_bottom.setVisible(visible)

    def set_active_profile(self, prof: str) -> None:
        for k, btn in self.profile_btns.items():
            btn.setProperty("active", "true" if k == prof else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def set_recording_ui(self, recording: bool, sec: int = 0) -> None:
        self.btn_rec.setProperty("rec", "true" if recording else "false")
        self.btn_rec.setText("停止录像" if recording else "录像 [R]")
        self.btn_rec.style().unpolish(self.btn_rec)
        self.btn_rec.style().polish(self.btn_rec)
        if recording:
            mm, ss = divmod(sec, 60)
            self.lbl_rec.setText(f" ● REC {mm:02d}:{ss:02d}")
        else:
            self.lbl_rec.setText("")


class ConfigDialog(QDialog):
    """节点配置对话框。"""

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("香橙派节点配置")
        self.resize(680, 380)
        self.setStyleSheet(
            """
            QDialog { background: #11161f; color: #e6edf3; }
            QLabel { color: #e6edf3; }
            QLineEdit { background: #18202c; color: #fff; border: 1px solid #303b4d; border-radius: 5px; padding: 5px; }
            QCheckBox { color: #e6edf3; }
            QPushButton { background: #1e293b; color: #fff; border: 1px solid #334155; border-radius: 6px; padding: 6px 12px; }
            QPushButton:hover { border-color: #3b82f6; }
            """
        )

        lay = QVBoxLayout(self)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        content = QWidget()
        content.setStyleSheet('background: #11161f;')
        self.scroll.setWidget(content)
        self.grid = QGridLayout(content)
        self.grid.setAlignment(Qt.AlignTop)
        self.grid.setColumnStretch(2, 2)
        lay.addWidget(self.scroll)
        self.rows = []
        for cam in cfg["cameras"]:
            self._add_row(cam)

        btn_bar = QHBoxLayout()
        add = QPushButton("＋ 添加机位")
        add.clicked.connect(lambda: self._add_row())
        btn_bar.addWidget(add)
        btn_reset = QPushButton("恢复默认 (.5 / .7 / .6 / .3)")
        btn_reset.clicked.connect(self._reset_defaults)
        btn_bar.addWidget(btn_reset)
        btn_bar.addStretch(1)

        box = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Save)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        btn_bar.addWidget(box)
        lay.addLayout(btn_bar)

    def _add_row(self, cam=None):
        i = len(self.rows)
        name = QLineEdit(cam['name'] if cam else f'CAM {i + 1}')
        url = QLineEdit(cam['url'] if cam else '')
        url.setPlaceholderText('http://192.168.x.x:8081')
        enabled = QCheckBox('启用')
        enabled.setChecked(cam is None or cam.get('enabled', True))
        for col, widget in enumerate((QLabel(f'CAM {i + 1}'), name, url, enabled)):
            self.grid.addWidget(widget, i, col)
        self.rows.append((name, url, enabled))
        if cam is None:
            url.setFocus()
            QTimer.singleShot(0, self, lambda: self.scroll.ensureWidgetVisible(url))

    def _reset_defaults(self):
        for i, cam in enumerate(DEFAULT_CONFIG["cameras"]):
            if i >= len(self.rows):
                self._add_row(cam)
            ed_name, ed_url, chk = self.rows[i]
            ed_name.setText(cam["name"])
            ed_url.setText(cam["url"])
            chk.setChecked(cam["enabled"])

    def get_cameras(self) -> list:
        out = []
        for i, (ed_name, ed_url, chk) in enumerate(self.rows):
            out.append({
                "name": ed_name.text().strip() or f"CAM {i + 1}",
                "url": clean_url(ed_url.text()),
                "enabled": chk.isChecked(),
            })
        return out


class MainWindow(QMainWindow):
    status_fetched = Signal(int, object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Orange Pi 多路无线高清监控 · 原生桌面端")
        self.resize(1380, 840)
        self.cfg = load_config()
        self.mode = "quad"   # 'quad' | 'single'
        self.active_idx = 0
        self.hud_visible = True
        self.node_status = []
        self.node_rotate = []
        self.workers = []

        self.status_fetched.connect(self._on_status_fetched)

        self._build_ui()
        self._apply_layout(trigger_profile=True)

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll_all_status)
        self.poll_timer.start(1300)
        self._poll_all_status()

    def _build_ui(self):
        self.setStyleSheet(
            """
            QMainWindow, QWidget#root { background: #080b10; color: #e6edf3; }
            QWidget#topbar { background: #11161f; border-bottom: 1px solid #263142; }
            QWidget#topbar QPushButton { padding: 5px 6px; }
            QPushButton {
                background: #18202c; color: #e6edf3; border: 1px solid #2a374b;
                border-radius: 6px; padding: 5px 10px; font-size: 12px;
            }
            QPushButton:hover { background: #222d3d; border-color: #3b82f6; }
            QPushButton[active="true"] { background: #2f81f7; border-color: #2f81f7; color: #fff; font-weight: 600; }
            QPushButton#primary { background: #238636; border-color: #2ea043; color: #fff; }
            QComboBox { background: #18202c; color: #e6edf3; border: 1px solid #2a374b; border-radius: 6px; padding: 4px 8px; font-size: 12px; }
            QCheckBox { color: #cbd5e1; font-size: 12px; }
            QLabel { color: #e6edf3; font-size: 12px; }
            """
        )

        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        vbox = QVBoxLayout(root)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)

        # 顶部控制栏
        self.topbar = QWidget(objectName="topbar")
        tb = QHBoxLayout(self.topbar)
        tb.setContentsMargins(10, 7, 10, 7)
        tb.setSpacing(6)

        brand = QLabel("<b>OrangePi 多路监控</b>")
        tb.addWidget(brand)

        self.btn_quad = QPushButton("分屏 [0]")
        self.btn_quad.clicked.connect(self.switch_to_quad)
        tb.addWidget(self.btn_quad)
        self.cam_btns = []
        strip = QScrollArea()
        strip.setWidgetResizable(True)
        strip.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        strip.setFixedHeight(46)
        strip.setMinimumWidth(150)
        strip.setStyleSheet('QScrollArea {border: none;} QScrollBar:horizontal {height: 9px;}')
        content = QWidget()
        content.setStyleSheet('background: #11161f;')
        strip.setWidget(content)
        self.channels = QHBoxLayout(content)
        self.channels.setContentsMargins(0, 0, 0, 0)
        self.channels.setAlignment(Qt.AlignLeft)
        tb.addWidget(strip, 1)

        tb.addWidget(QLabel("分屏档"))
        self.cmb_quad = QComboBox()
        self.cmb_quad.addItems(["720p60", "1080p30", "1440p30"])
        self.cmb_quad.setCurrentText(self.cfg["quad_profile"])
        self.cmb_quad.currentTextChanged.connect(self._on_quad_profile_changed)
        tb.addWidget(self.cmb_quad)

        tb.addWidget(QLabel("单路档"))
        self.cmb_single = QComboBox()
        self.cmb_single.addItems(["1080p60", "4k30", "1440p30", "1080p30"])
        self.cmb_single.setCurrentText(self.cfg["single_profile"])
        self.cmb_single.currentTextChanged.connect(self._on_single_profile_changed)
        tb.addWidget(self.cmb_single)

        self.chk_smart = QCheckBox("智能切档")
        self.chk_smart.setChecked(self.cfg["smart_switch"])
        self.chk_smart.toggled.connect(self._on_smart_toggled)
        tb.addWidget(self.chk_smart)

        self.lbl_total_mbps = QLabel("总带宽 <b>0.0</b> Mbps")
        self.lbl_total_mbps.setStyleSheet("background:#0d131c; border:1px solid #263142; border-radius:6px; padding:4px 8px;")
        tb.addWidget(self.lbl_total_mbps)

        self.btn_hud = QPushButton("隐藏浮层 [H]")
        self.btn_hud.clicked.connect(self.toggle_hud)
        tb.addWidget(self.btn_hud)

        self.btn_fs = QPushButton("全屏 [F]")
        self.btn_fs.clicked.connect(self.toggle_fullscreen)
        tb.addWidget(self.btn_fs)

        btn_cfg = QPushButton("节点配置", objectName="primary")
        btn_cfg.clicked.connect(self.open_config_dialog)
        tb.addWidget(btn_cfg)

        vbox.addWidget(self.topbar)

        # 由当前分屏组合决定网格位置
        self.stage = QWidget()
        self.grid = QGridLayout(self.stage)
        self.grid.setContentsMargins(6, 6, 6, 6)
        self.grid.setSpacing(6)

        self.tiles = []
        self._add_channels()
        vbox.addWidget(self.stage, 1)

    def _add_channels(self):
        for i in range(len(self.tiles), len(self.cfg['cameras'])):
            self.node_status.append(None)
            self.node_rotate.append(0)
            worker = StreamWorker(i)
            worker.frame_ready.connect(self._on_frame)
            worker.connection_changed.connect(self._on_conn_changed)
            self.workers.append(worker)
            btn = QCheckBox(f'{i + 1}号')
            btn.setFocusPolicy(Qt.NoFocus)
            btn.clicked.connect(lambda checked, idx=i: self._select_channel(idx, checked))
            self.cam_btns.append(btn)
            self.channels.addWidget(btn)
            tile = CameraTile(i, self.cfg["cameras"][i]["name"])
            tile.request_toggle_view.connect(self._on_tile_toggle)
            tile.request_profile.connect(self._on_tile_profile)
            tile.request_rotate.connect(self._on_tile_rotate)
            tile.request_snapshot.connect(self._on_tile_snapshot)
            tile.request_record.connect(self._on_tile_record)
            self.tiles.append(tile)
            tile.setParent(self.stage)

    def _set_btn_active(self, btn: QPushButton, active: bool):
        btn.setProperty("active", "true" if active else "false")
        btn.style().unpolish(btn)
        btn.style().polish(btn)

    def _post_profile_async(self, idx: int, profile: str = None, rotate: int = None):
        cam = self.cfg["cameras"][idx]
        if not cam.get("enabled") or not clean_url(cam.get("url", "")):
            return
        url = f"{clean_url(cam['url'])}/profile"
        payload = {"wake": True}
        if profile is not None:
            payload["profile"] = profile
        if rotate is not None:
            payload["rotate"] = rotate

        def _job():
            try:
                st = http_json(url, method="POST", payload=payload, timeout=2.5)
                self.status_fetched.emit(idx, st)
            except Exception:
                pass

        threading.Thread(target=_job, daemon=True).start()

    def _select_channel(self, index, checked):
        self.cfg['cameras'][index]['selected'] = checked
        save_config(self.cfg)
        self.switch_to_quad()

    def _visible_indices(self):
        if self.mode == "single":
            return [self.active_idx]
        return [i for i, cam in enumerate(self.cfg['cameras'])
                if cam['enabled'] and cam['url'] and cam.get('selected', True)]

    def _apply_layout(self, trigger_profile: bool = True):
        self._set_btn_active(self.btn_quad, self.mode == "quad")
        for i, btn in enumerate(self.cam_btns):
            cam = self.cfg['cameras'][i]
            btn.setEnabled(bool(cam['enabled'] and cam['url']))
            btn.setChecked(btn.isEnabled() and cam.get('selected', True))
            btn.setToolTip(cam['name'] + '（隐藏机位将停止录像）')
            self.tiles[i].canvas.title = cam['name']
            self.tiles[i].lbl_title.setText(f"<b>{self.cfg['cameras'][i]['name']}</b>")

        visible = self._visible_indices()
        single = self.mode == "single"
        margin = 0 if single else 6
        self.grid.setContentsMargins(margin, margin, margin, margin)
        for i, tile in enumerate(self.tiles):
            self.grid.removeWidget(tile)
            if i not in visible:
                tile.hide()
                self.workers[i].stop()

        cols = math.ceil(math.sqrt(len(visible) or 1))
        rows = math.ceil(len(visible) / cols)
        for col in range(max(cols, self.grid.columnCount())):
            self.grid.setColumnStretch(col, int(col < cols))
        for row in range(max(rows, self.grid.rowCount())):
            self.grid.setRowStretch(row, int(row < rows))
        seen = set()
        profile = self.cfg["single_profile" if len(visible) == 1 else "quad_profile"]
        for pos, i in enumerate(visible):
            tile = self.tiles[i]
            if len(visible) == 3:
                row, col, span = ((0, 0, 2), (0, 1, 1), (1, 1, 1))[pos]
            else:
                row, col, span = pos // cols, pos % cols, 1
            for button in tile.profile_btns.values():
                button.setVisible(cols <= 2)
            tile.lbl_stats.setVisible(cols <= 2)
            tile.set_hud_visible(self.hud_visible)
            self.grid.addWidget(tile, row, col, span, 1)
            tile.show()
            tile.btn_view.setText("回分屏 [Esc]" if single else "全屏此路")
            cam = self.cfg["cameras"][i]
            if not cam["enabled"] or not cam["url"]:
                self.workers[i].stop()
                tile.canvas.clear_frame("未启用（点右上角“节点配置”接入）")
                continue
            if trigger_profile and self.cfg["smart_switch"] and cam["url"] not in seen:
                seen.add(cam["url"])
                self._post_profile_async(i, profile=profile)
            self.workers[i].start(cam["url"])
        self._refresh_total_mbps()

    def switch_to_quad(self):
        self.mode = "quad"
        self._apply_layout(trigger_profile=True)

    def switch_to_single(self, idx: int):
        if idx >= len(self.tiles) or not self.cfg["cameras"][idx]["enabled"] or not self.cfg['cameras'][idx]['url']:
            self.statusBar().showMessage(f"CAM {idx + 1} 未启用，请在“节点配置”中开启", 2500)
            return
        self.mode = "single"
        self.active_idx = idx
        self._apply_layout(trigger_profile=True)

    def _on_tile_toggle(self, idx: int):
        if self.mode == "single":
            self.switch_to_quad()
        else:
            self.switch_to_single(idx)

    def _on_tile_profile(self, idx: int, prof: str):
        self._post_profile_async(idx, profile=prof)
        self.statusBar().showMessage(f"CAM {idx + 1} 切换档位 -> {prof}", 2000)

    def _on_tile_rotate(self, idx: int):
        nxt = (self.node_rotate[idx] + 90) % 360
        self.node_rotate[idx] = nxt
        self.workers[idx].set_rotate(nxt)
        self._post_profile_async(idx, rotate=nxt)
        self.statusBar().showMessage(f"CAM {idx + 1} 已旋转至 {nxt}°", 2000)

    def _on_tile_snapshot(self, idx: int):
        jpeg = self.workers[idx].get_latest_jpeg()
        if not jpeg:
            cam = self.cfg["cameras"][idx]
            if cam["enabled"] and cam["url"]:
                try:
                    with urllib.request.urlopen(f"{clean_url(cam['url'])}/snapshot.jpg", timeout=3.0) as r:
                        jpeg = r.read()
                except Exception:
                    jpeg = b""
        if not jpeg:
            self.statusBar().showMessage(f"CAM {idx + 1} 暂无可抓拍画面", 2500)
            return
        CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
        out = CAPTURES_DIR / f"cam{idx + 1}_{time.strftime('%Y%m%d_%H%M%S')}.jpg"
        out.write_bytes(jpeg)
        self.statusBar().showMessage(f"抓拍已保存: {out}", 3500)

    def _on_tile_record(self, idx: int):
        started, path = self.workers[idx].toggle_recording(f"cam{idx + 1}")
        self.tiles[idx].set_recording_ui(started, 0)
        if started:
            self.statusBar().showMessage(f"开始无损录像: {path}", 3500)
        else:
            self.statusBar().showMessage(f"录像已保存: {path}", 4000)

    def _on_quad_profile_changed(self, text: str):
        self.cfg["quad_profile"] = text
        save_config(self.cfg)
        if len(self._visible_indices()) > 1 and self.cfg["smart_switch"]:
            self._apply_layout(trigger_profile=True)

    def _on_single_profile_changed(self, text: str):
        self.cfg["single_profile"] = text
        save_config(self.cfg)
        if len(self._visible_indices()) == 1 and self.cfg["smart_switch"]:
            self._apply_layout(trigger_profile=True)

    def _on_smart_toggled(self, checked: bool):
        self.cfg["smart_switch"] = checked
        save_config(self.cfg)

    def toggle_hud(self):
        self.hud_visible = not self.hud_visible
        for t in self.tiles:
            t.set_hud_visible(self.hud_visible)
        self.btn_hud.setText("隐藏浮层 [H]" if self.hud_visible else "显示浮层 [H]")

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self.topbar.setVisible(True)
        else:
            self.showFullScreen()

    def open_config_dialog(self):
        dlg = ConfigDialog(self.cfg, self)
        if dlg.exec() == QDialog.Accepted:
            cameras = dlg.get_cameras()
            for old, cam in zip(self.cfg['cameras'], cameras):
                cam['selected'] = old.get('selected', True)
            self.cfg["cameras"] = cameras
            self.mode = 'quad'
            self._add_channels()
            save_config(self.cfg)
            self._apply_layout(trigger_profile=True)
            self._poll_all_status()

    def _on_frame(self, idx: int, img: QImage):
        self.tiles[idx].canvas.set_frame(img)

    def _on_conn_changed(self, idx: int, connected: bool):
        if not connected and self.cfg["cameras"][idx]["enabled"]:
            self.tiles[idx].canvas.clear_frame(f"正在重连 {self.cfg['cameras'][idx]['url']} ...")

    def _poll_all_status(self):
        for i, cam in enumerate(self.cfg["cameras"]):
            if not cam.get("enabled") or not clean_url(cam.get("url", "")):
                self.node_status[i] = None
                self._refresh_tile_hud(i)
                continue
            url = f"{clean_url(cam['url'])}/status"

            def _fetch(idx=i, target=url):
                try:
                    st = http_json(target, timeout=1.3)
                    self.status_fetched.emit(idx, st)
                except Exception:
                    self.status_fetched.emit(idx, None)

            threading.Thread(target=_fetch, daemon=True).start()

    def _on_status_fetched(self, idx: int, st):
        self.node_status[idx] = st
        if st:
            rot = int(st.get("rotate", 0) or 0)
            self.node_rotate[idx] = rot
            self.workers[idx].set_rotate(rot)
        self._refresh_tile_hud(idx)
        self._refresh_total_mbps()

    def _refresh_tile_hud(self, idx: int):
        tile = self.tiles[idx]
        cam = self.cfg["cameras"][idx]
        st = self.node_status[idx]
        tile.set_recording_ui(self.workers[idx].is_recording(), self.workers[idx].recording_seconds())

        if not cam.get("enabled"):
            tile.lbl_dot.setStyleSheet("color: #64748b;")
            tile.lbl_stats.setText("未启用")
            return
        if not st:
            tile.lbl_dot.setStyleSheet("color: #ef4444;")
            tile.lbl_stats.setText("离线 / 等待连接")
            return

        color = "#22c55e" if st.get("state") == "streaming" else "#f59e0b"
        tile.lbl_dot.setStyleSheet(f"color: {color};")
        freq = st.get("wifi_freq_mhz")
        band = "5G" if (freq and freq > 4000) else ("2.4G" if freq else "")
        sig = st.get("wifi_signal_dbm")
        wifi = f"{band} {sig}dBm" if sig is not None else ""
        temp = f"{st['cpu_temp_c']}°C" if st.get("cpu_temp_c") is not None else ""
        rfps = self.workers[idx].get_render_fps()
        parts = [
            f"{st.get('width', 0)}×{st.get('height', 0)}",
            f"渲染 <b>{rfps}</b>/采集 {st.get('actual_fps', 0)} fps",
            f"<b>{st.get('bitrate_mbps', 0)}</b> Mbps",
            f"CPU {st.get('cpu_percent', 0)}%",
            temp,
            wifi,
        ]
        tile.lbl_stats.setText(" · ".join(p for p in parts if p))
        tile.set_active_profile(st.get("profile", ""))

    def _refresh_total_mbps(self):
        seen = {}
        for i in self._visible_indices():
            cam = self.cfg["cameras"][i]
            st = self.node_status[i]
            u = clean_url(cam.get("url", ""))
            if cam["enabled"] and st and st.get("clients", 0) > 0 and u:
                seen[u] = float(st.get("bitrate_mbps", 0) or 0)
        total = sum(seen.values())
        self.lbl_total_mbps.setText(f"总带宽 <b>{total:.1f}</b> Mbps")

    def keyPressEvent(self, event):
        key = event.key()
        if Qt.Key_1 <= key <= Qt.Key_9:
            self.switch_to_single(key - Qt.Key_1)
        elif key in (Qt.Key_0, Qt.Key_Escape):
            if self.isFullScreen() and self.mode == "quad":
                self.toggle_fullscreen()
            else:
                self.switch_to_quad()
        elif key == Qt.Key_Space and len(self._visible_indices()) == 1:
            idx = self._visible_indices()[0]
            st = self.node_status[idx]
            cur = st.get("profile") if st else ""
            nxt = "1080p60" if cur == "4k30" else "4k30"
            self._on_tile_profile(idx, nxt)
        elif key == Qt.Key_H:
            self.toggle_hud()
        elif key == Qt.Key_F:
            self.toggle_fullscreen()
        elif key in (Qt.Key_S, Qt.Key_R):
            action = self._on_tile_snapshot if key == Qt.Key_S else self._on_tile_record
            for i in self._visible_indices():
                cam = self.cfg["cameras"][i]
                if cam["enabled"] and cam["url"]:
                    action(i)
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self.poll_timer.stop()
        for w in self.workers:
            w.stop()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("OrangePi 4xCam Native Viewer")
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
