#!/usr/bin/env bash
# Orange Pi 4 Pro 无线高清摄像头节点 — 极限性能调优脚本（幂等、可回滚、不断 SSH）
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "请使用 root 权限运行: sudo bash $0" >&2
    exit 1
fi

echo "[1/6] 永久关闭 Wi-Fi 省电模式（覆盖 default-wifi-powersave-on.conf）..."
mkdir -p /etc/NetworkManager/conf.d /etc/NetworkManager/dispatcher.d
cat >/etc/NetworkManager/conf.d/zz-cam-wifi-powersave-off.conf <<'EOF'
[connection]
wifi.powersave = 2
EOF

cat >/etc/NetworkManager/dispatcher.d/99-wifi-powersave-off <<'EOF'
#!/bin/bash
IFACE="$1"
ACTION="$2"
if [[ "$IFACE" == wlan* ]] && [[ "$ACTION" == "up" || "$ACTION" == "dhcp4-change" ]]; then
    /usr/sbin/iw dev "$IFACE" set power_save off 2>/dev/null || /sbin/iw dev "$IFACE" set power_save off 2>/dev/null || true
fi
EOF
chmod 755 /etc/NetworkManager/dispatcher.d/99-wifi-powersave-off

if command -v iw >/dev/null 2>&1 && ip link show wlan0 >/dev/null 2>&1; then
    iw dev wlan0 set power_save off || true
fi

echo "[2/6] 禁用 USB 自动休眠（防止摄像头高帧率断流）..."
mkdir -p /etc/modprobe.d /etc/udev/rules.d
cat >/etc/modprobe.d/99-usb-no-autosuspend.conf <<'EOF'
options usbcore autosuspend=-1
EOF

cat >/etc/udev/rules.d/99-usb-cam-no-autosuspend.rules <<'EOF'
ACTION=="add", SUBSYSTEM=="usb", TEST=="power/control", ATTR{power/control}="on"
EOF
udevadm control --reload-rules 2>/dev/null || true

if [[ -w /sys/module/usbcore/parameters/autosuspend ]]; then
    echo -1 > /sys/module/usbcore/parameters/autosuspend || true
fi
for ctrl in /sys/bus/usb/devices/*/power/control; do
    [[ -w "$ctrl" ]] && echo on > "$ctrl" 2>/dev/null || true
done

echo "[3/6] 调优 Linux TCP/Socket 网络缓冲区..."
cat >/etc/sysctl.d/99-cam-stream-perf.conf <<'EOF'
# 无线高清视频流网络吞吐与低延迟调优
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
net.core.rmem_default = 1048576
net.core.wmem_default = 1048576
net.ipv4.tcp_rmem = 4096 1048576 16777216
net.ipv4.tcp_wmem = 4096 1048576 16777216
net.core.netdev_max_backlog = 16384
net.ipv4.tcp_mtu_probing = 1
net.ipv4.tcp_slow_start_after_idle = 0
EOF
sysctl -p /etc/sysctl.d/99-cam-stream-perf.conf >/dev/null

echo "[4/6] 创建开机满血性能守护脚本（CPU performance + Wi-Fi 无省电 + USB 常供）..."
cat >/usr/local/sbin/cam-perf-apply.sh <<'EOF'
#!/bin/bash
set -u
for gov in /sys/devices/system/cpu/cpufreq/policy*/scaling_governor; do
    [[ -w "$gov" ]] && echo performance > "$gov" 2>/dev/null || true
done
if [[ -w /sys/module/usbcore/parameters/autosuspend ]]; then
    echo -1 > /sys/module/usbcore/parameters/autosuspend 2>/dev/null || true
fi
for ctrl in /sys/bus/usb/devices/*/power/control; do
    [[ -w "$ctrl" ]] && echo on > "$ctrl" 2>/dev/null || true
done
if command -v iw >/dev/null 2>&1 && ip link show wlan0 >/dev/null 2>&1; then
    iw dev wlan0 set power_save off 2>/dev/null || true
fi
exit 0
EOF
chmod 755 /usr/local/sbin/cam-perf-apply.sh

cat >/etc/systemd/system/orangepi-cam-perf.service <<'EOF'
[Unit]
Description=Apply Orange Pi wireless camera max-performance tuning
After=network-online.target NetworkManager.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/cam-perf-apply.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

/usr/local/sbin/cam-perf-apply.sh
systemctl daemon-reload
systemctl enable orangepi-cam-perf.service >/dev/null

echo "[5/6] 停用冲突的 shache 服务、ap0 热点与冗余后台服务（保留原文件可随时回滚）..."
for unit in \
    shache-video.service \
    shache-stream.service \
    shache-ap.service \
    shache-web.service \
    shache-camera-discover.timer \
    shache-camera-discover.service \
    cups.service \
    cups-browsed.service \
    bluetooth.service \
    lightdm.service; do
    if systemctl list-unit-files "$unit" --no-legend 2>/dev/null | grep -q .; then
        systemctl stop "$unit" 2>/dev/null || true
        systemctl disable "$unit" 2>/dev/null || true
    fi
done

# 若仍有遗留的 shache-camera@* 实例，一并停止
for inst in $(systemctl list-units --type=service --state=active --no-legend 'shache-camera@*' 2>/dev/null | awk '{print $1}'); do
    systemctl stop "$inst" 2>/dev/null || true
    systemctl disable "$inst" 2>/dev/null || true
done

echo "[6/6] 将默认启动目标切换为纯命令行多用户模式（释放桌面内存与中断）..."
systemctl set-default multi-user.target >/dev/null

echo "=== 调优完成，当前状态验收 ==="
echo "Wi-Fi power_save: $(iw dev wlan0 get power_save 2>&1 || true)"
echo "ap0 存在与否: $(ip link show ap0 >/dev/null 2>&1 && echo '仍存在' || echo '已关闭')"
echo "USB autosuspend: $(cat /sys/module/usbcore/parameters/autosuspend 2>/dev/null || echo unknown)"
echo "TCP wmem_max: $(sysctl -n net.core.wmem_max 2>/dev/null)"
echo "默认 target: $(systemctl get-default)"
echo "CPU governors: $(cat /sys/devices/system/cpu/cpufreq/policy*/scaling_governor 2>/dev/null | tr '\n' ' ')"
