#!/usr/bin/env bash
# 一键部署香橙派无线高清摄像头节点（方案 A：极限调优 + 零拷贝 MJPEG 服务端 + 可选 5G Wi-Fi 配置）
#
# 用法:
#   ./scripts/deploy_node.sh <ssh_target> [cam_name] [default_profile] [port]
#
# 可选通过环境变量同时配置 5G Wi-Fi（密码仅通过运行时环境变量传入，不写入任何脚本文件）:
#   WIFI_SSID="TCM_5G" WIFI_PASS="<你的Wi-Fi密码>" ./scripts/deploy_node.sh orangepi@192.168.3.101 cam1 720p60
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NODE_DIR="$(cd "${SCRIPT_DIR}/../node" && pwd)"

HOST_TARGET="${1:-}"
CAM_NAME="${2:-cam1}"
DEFAULT_PROFILE="${3:-720p60}"
CAM_PORT="${4:-8081}"
WIFI_SSID="${WIFI_SSID:-}"
WIFI_PASS="${WIFI_PASS:-}"

if [[ -z "${HOST_TARGET}" ]]; then
    echo "用法: $0 <ssh_target> [cam_name] [default_profile] [port]" >&2
    echo "示例: WIFI_SSID=TCM_5G WIFI_PASS='<密码>' $0 orangepi@192.168.3.101 cam1 720p60 8081" >&2
    exit 1
fi

echo "==> [1/3] 上传调优脚本、回滚脚本、Wi-Fi 守护脚本与摄像头服务端到 ${HOST_TARGET}..."
scp -q \
    "${NODE_DIR}/tune_performance.sh" \
    "${NODE_DIR}/rollback_shache.sh" \
    "${NODE_DIR}/setup_wifi.sh" \
    "${NODE_DIR}/cam_server.py" \
    "${NODE_DIR}/orangepi-cam.service" \
    "${HOST_TARGET}:/tmp/"

echo "==> [2/3] 在 ${HOST_TARGET} 上执行性能调优并安装 systemd 服务（需要远端 sudo 权限）..."
ssh -o ConnectTimeout=10 "${HOST_TARGET}" "cat >/tmp/run_cam_install.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
mkdir -p /opt/orangepi-cam /var/lib/orangepi-cam
chown orangepi:video /var/lib/orangepi-cam 2>/dev/null || true

install -m 755 /tmp/tune_performance.sh /opt/orangepi-cam/tune_performance.sh
install -m 755 /tmp/rollback_shache.sh /opt/orangepi-cam/rollback_shache.sh
install -m 755 /tmp/setup_wifi.sh /opt/orangepi-cam/setup_wifi.sh
install -m 755 /tmp/cam_server.py /opt/orangepi-cam/cam_server.py
install -m 644 /tmp/orangepi-cam.service /etc/systemd/system/orangepi-cam.service
rm -f /tmp/tune_performance.sh /tmp/rollback_shache.sh /tmp/setup_wifi.sh /tmp/cam_server.py /tmp/orangepi-cam.service

cat >/etc/orangepi-cam.env <<ENVEOF
CAM_NAME=${CAM_NAME}
CAM_PORT=${CAM_PORT}
CAM_PROFILE=${DEFAULT_PROFILE}
CAM_ROTATE=0
CAM_IDLE_STANDBY_S=25
ENVEOF

/opt/orangepi-cam/tune_performance.sh

if [[ -n "${WIFI_SSID}" && -n "${WIFI_PASS}" ]]; then
    /opt/orangepi-cam/setup_wifi.sh "${WIFI_SSID}" "${WIFI_PASS}"
fi

systemctl daemon-reload
systemctl enable orangepi-cam.service >/dev/null
systemctl restart orangepi-cam.service
sleep 1
systemctl is-active orangepi-cam.service
rm -f /tmp/run_cam_install.sh
EOF

ssh -t -o ConnectTimeout=10 "${HOST_TARGET}" "sudo bash /tmp/run_cam_install.sh"

echo "==> [3/3] 远端状态验收..."
ssh -o BatchMode=yes -o ConnectTimeout=10 "${HOST_TARGET}" \
    "curl -sS --max-time 5 http://127.0.0.1:${CAM_PORT}/status"
echo ""
echo "==> 部署完成！节点 ${CAM_NAME} 已在 ${HOST_TARGET}:${CAM_PORT} 上线。"
echo "    如需恢复原有 shache 服务与桌面，在节点执行: sudo /opt/orangepi-cam/rollback_shache.sh"
