#!/usr/bin/env bash
# 一键回滚：停用新的无线摄像头服务并恢复原有的 shache 服务与图形桌面
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "请使用 root 权限运行: sudo bash $0" >&2
    exit 1
fi

echo "[1/4] 停止并禁用新摄像头服务与调优服务..."
systemctl stop orangepi-cam.service 2>/dev/null || true
systemctl disable orangepi-cam.service 2>/dev/null || true
systemctl disable orangepi-cam-perf.service 2>/dev/null || true

echo "[2/4] 清理新增的调优配置文件..."
rm -f /etc/NetworkManager/conf.d/zz-cam-wifi-powersave-off.conf \
      /etc/NetworkManager/dispatcher.d/99-wifi-powersave-off \
      /etc/modprobe.d/99-usb-no-autosuspend.conf \
      /etc/udev/rules.d/99-usb-cam-no-autosuspend.rules \
      /etc/sysctl.d/99-cam-stream-perf.conf
udevadm control --reload-rules 2>/dev/null || true

echo "[3/4] 恢复图形桌面启动目标..."
systemctl set-default graphical.target >/dev/null
systemctl enable lightdm.service 2>/dev/null || true
systemctl start lightdm.service 2>/dev/null || true

echo "[4/4] 恢复原有 shache 服务..."
for unit in shache-ap.service shache-web.service shache-video.service shache-camera-discover.timer; do
    if systemctl list-unit-files "$unit" --no-legend 2>/dev/null | grep -q .; then
        systemctl enable "$unit" 2>/dev/null || true
        systemctl start "$unit" 2>/dev/null || true
    fi
done

echo "回滚完成！当前活动服务："
systemctl list-units --type=service --state=running | grep -E "shache|lightdm" || true
