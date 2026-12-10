#!/usr/bin/env bash
# 4 路香橙派无线摄像头一键健康巡检脚本（支持自定义传入 IP 列表）
#
# 用法:
#   ./scripts/health_check.sh
#   ./scripts/health_check.sh 192.168.3.101 192.168.3.102 192.168.3.103 192.168.3.104
set -euo pipefail

if [[ "$#" -gt 0 ]]; then
    IPS=("$@")
else
    IPS=("192.168.3.101" "192.168.3.102" "192.168.3.103" "192.168.3.104")
fi

PORT="${CAM_PORT:-8081}"

printf "%-15s %-7s %-11s %-8s %-9s %-8s %-6s %-6s %-16s\n" \
    "IP" "NAME" "STATE" "PROFILE" "FPS" "MBPS" "CPU%" "TEMP" "WIFI"
printf "%s\n" "--------------------------------------------------------------------------------------------"

for ip in "${IPS[@]}"; do
    json=$(curl -sS --max-time 2 "http://${ip}:${PORT}/status" 2>/dev/null || true)
    if [[ -z "${json}" ]]; then
        printf "%-15s %-7s %-11s %-8s %-9s %-8s %-6s %-6s %-16s\n" \
            "${ip}" "-" "OFFLINE" "-" "-" "-" "-" "-" "无法访问:${PORT}"
        continue
    fi
    python3 - "${ip}" "${json}" <<'PY'
import json, sys
ip, raw = sys.argv[1], sys.argv[2]
try:
    s = json.loads(raw)
except Exception:
    print(f"{ip:<15} {'?':<7} {'BAD_JSON':<11}")
    raise SystemExit(0)
freq = s.get("wifi_freq_mhz")
band = "5G" if (freq and freq > 4000) else ("2.4G" if freq else "-")
sig = s.get("wifi_signal_dbm")
tx = s.get("wifi_tx_mbps")
wifi = f"{band} {sig}dBm {tx}M" if sig is not None else "-"
fps = f"{s.get('actual_fps', 0)}/{s.get('target_fps', 0)}"
temp = f"{s.get('cpu_temp_c')}C" if s.get("cpu_temp_c") is not None else "-"
print(
    f"{ip:<15} {str(s.get('name','-')):<7} {str(s.get('state','-')):<11} "
    f"{str(s.get('profile','-')):<8} {fps:<9} {str(s.get('bitrate_mbps',0)):<8} "
    f"{str(s.get('cpu_percent',0)):<6} {temp:<6} {wifi:<16}"
)
PY
done
