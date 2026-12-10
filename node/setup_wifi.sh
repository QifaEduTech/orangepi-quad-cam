#!/usr/bin/env bash
# 配置香橙派 5GHz 专用 Wi-Fi + 静态 IP + 无限自动重连 + 15秒断线自愈看门狗
# 用法:
#   sudo bash setup_wifi.sh <SSID> <PASSWORD> [STATIC_IP/PREFIX] [GATEWAY]
# 示例:
#   sudo bash setup_wifi.sh TCM_5G '<password>' 192.168.3.101/24 192.168.3.1
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "请使用 root 权限运行: sudo bash $0 <SSID> <PASSWORD> [STATIC_IP/PREFIX] [GATEWAY]" >&2
    exit 1
fi

SSID="${1:-}"
PASS="${2:-}"
STATIC_CIDR="${3:-}"
GATEWAY="${4:-}"
CON_NAME="cam-5g"

if [[ -z "${SSID}" || -z "${PASS}" ]]; then
    echo "用法: sudo bash $0 <SSID> <PASSWORD> [STATIC_IP/PREFIX] [GATEWAY]" >&2
    exit 1
fi

echo "[1/4] 写入 5GHz 专用 NetworkManager 连接 (${CON_NAME} -> ${SSID})..."
nmcli connection delete "${CON_NAME}" >/dev/null 2>&1 || true

nmcli connection add \
    type wifi \
    ifname wlan0 \
    con-name "${CON_NAME}" \
    ssid "${SSID}" \
    wifi-sec.key-mgmt wpa-psk \
    wifi-sec.psk "${PASS}" \
    802-11-wireless.powersave 2 \
    connection.autoconnect yes \
    connection.autoconnect-priority 100 \
    connection.autoconnect-retries 0 >/dev/null

if [[ -n "${STATIC_CIDR}" && -n "${GATEWAY}" ]]; then
    echo "[2/4] 配置静态 IP: ${STATIC_CIDR} (网关 ${GATEWAY})..."
    nmcli connection modify "${CON_NAME}" \
        ipv4.method manual \
        ipv4.addresses "${STATIC_CIDR}" \
        ipv4.gateway "${GATEWAY}" \
        ipv4.dns "${GATEWAY} 223.5.5.5" \
        ipv4.never-default no
else
    echo "[2/4] 使用 DHCP 自动获取 IP..."
    nmcli connection modify "${CON_NAME}" ipv4.method auto
fi

# 调低其他旧 Wi-Fi 优先级，避免重启后抢连 2.4G 旧热点
while IFS=: read -r cname ctype; do
    if [[ "${ctype}" == "802-11-wireless" && "${cname}" != "${CON_NAME}" ]]; then
        nmcli connection modify "${cname}" connection.autoconnect-priority 10 >/dev/null 2>&1 || true
    fi
done < <(nmcli -t -f NAME,TYPE connection show)

echo "[3/4] 安装 15 秒 Wi-Fi 断线自动重连守护（orangepi-wifi-watchdog）..."
cat >/usr/local/sbin/cam-wifi-watchdog.sh <<EOF
#!/bin/bash
set -u
CON_NAME="${CON_NAME}"
GW="${GATEWAY}"
FAIL_FILE="/run/cam-wifi-fail-count"

# 确保无线处于开启状态且关闭省电
nmcli radio wifi on >/dev/null 2>&1 || true
if ip link show wlan0 >/dev/null 2>&1; then
    iw dev wlan0 set power_save off >/dev/null 2>&1 || true
fi

# 检查 NetworkManager 状态：正在连接中切勿打断！
NM_STATE=\$(nmcli -t -f DEVICE,STATE dev status 2>/dev/null | awk -F: '\$1=="wlan0"{print \$2}')
if [[ "\${NM_STATE}" == connecting* ]]; then
    exit 0
fi

# 检查 wlan0 是否已连接到目标 Wi-Fi
CONNECTED=0
if iw dev wlan0 link 2>/dev/null | grep -q "Connected to"; then
    CONNECTED=1
fi

if [[ "\${CONNECTED}" -eq 0 ]]; then
    echo "[wifi-watchdog] wlan0 未连接(state=\${NM_STATE:-unknown})，拉起 \${CON_NAME}..."
    nmcli connection up "\${CON_NAME}" >/dev/null 2>&1 || true
    iw dev wlan0 set power_save off >/dev/null 2>&1 || true
    echo 0 > "\${FAIL_FILE}"
    exit 0
fi

# 巡检当前 wlan0 网关连通性（连续 3 次不通则强制重连；动态检测网关兼容中继与独立路由模式）
CUR_GW="\${GW}"
if [[ -z "\${CUR_GW}" ]]; then
    CUR_GW=\$(ip route show dev wlan0 2>/dev/null | awk '/default/ {print \$3; exit}')
fi
if [[ -n "\${CUR_GW}" ]]; then
    if ping -I wlan0 -c 1 -W 2 "\${CUR_GW}" >/dev/null 2>&1; then
        echo 0 > "\${FAIL_FILE}"
    else
        CNT=\$(cat "\${FAIL_FILE}" 2>/dev/null || echo 0)
        CNT=\$((CNT + 1))
        echo "\${CNT}" > "\${FAIL_FILE}"
        if [[ "\${CNT}" -ge 3 ]]; then
            echo "[wifi-watchdog] 网关 \${CUR_GW} 连续 \${CNT} 次不可达，强制重连 \${CON_NAME}..."
            nmcli connection down "\${CON_NAME}" >/dev/null 2>&1 || true
            sleep 1
            nmcli device wifi rescan ifname wlan0 >/dev/null 2>&1 || true
            nmcli connection up "\${CON_NAME}" >/dev/null 2>&1 || true
            iw dev wlan0 set power_save off >/dev/null 2>&1 || true
            echo 0 > "\${FAIL_FILE}"
        fi
    fi
fi
exit 0
EOF
chmod 755 /usr/local/sbin/cam-wifi-watchdog.sh

cat >/etc/systemd/system/orangepi-wifi-watchdog.service <<'EOF'
[Unit]
Description=Orange Pi 5GHz Wi-Fi Auto-Reconnect Watchdog
After=NetworkManager.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/cam-wifi-watchdog.sh
EOF

cat >/etc/systemd/system/orangepi-wifi-watchdog.timer <<'EOF'
[Unit]
Description=Run Orange Pi Wi-Fi Watchdog every 15s

[Timer]
OnBootSec=25s
OnUnitActiveSec=20s
AccuracySec=2s

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now orangepi-wifi-watchdog.timer >/dev/null

echo "[4/4] 立即尝试连接 ${SSID}..."
nmcli connection up "${CON_NAME}" || echo "提示：暂时未立刻连上，后台看门狗将每 20 秒持续自动重试"
iw dev wlan0 set power_save off >/dev/null 2>&1 || true

echo "=== 当前 wlan0 状态 ==="
ip -brief addr show wlan0 || true
iw dev wlan0 link 2>&1 || true
iw dev wlan0 get power_save 2>&1 || true
