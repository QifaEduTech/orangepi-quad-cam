# 06｜实战踩坑实录与排障手册（8 大真坑）

本文完整记录本次搭建与压测中**真实踩过并彻底解决的 8 个核心坑位**。以后无论自己排障还是新同事/AI 接手，先查这张表能省掉 90% 的返工时间。

---

## 坑 1：明明配了 `99-performance-wifi.conf`，Wi-Fi 省电怎么还开着？
- **现象**：`iw dev wlan0 get power_save` 依然返回 `Power save: on`，推流有周期性抖动。
- **根因**：系统 `/etc/NetworkManager/conf.d/` 里自带一个 `default-wifi-powersave-on.conf`（`wifi.powersave = 3`）。按 ASCII 字典序，字母 **`d` 排在数字 `9` 后面**，它直接覆盖了 `99-performance-wifi.conf`！
- **解法**：使用 **`zz-cam-wifi-powersave-off.conf`** 命名确保排在最后 + 配合 NetworkManager dispatcher 钩子和 `orangepi-cam-perf.service` / 看门狗在连网时强制执行 `iw dev wlan0 set power_save off`。

---

## 坑 2：快速切换分屏/分辨率后，画面突然永久卡死
- **现象**：界面报 `/dev/video0: Device or resource busy`，必须重启服务才恢复。
- **根因**：并发竞态 Bug——HTTP 切档线程和后台采集线程同时操作 `ffmpeg` 子进程，快速连点切档时旧 `ffmpeg` 进程没被彻底杀掉成了孤儿进程，死占 `/dev/video0`。
- **解法**：在 `cam_server.py` 中重构为**单线程独占子进程生命周期**（HTTP 线程只写 1 字节到 `os.pipe()` 控制管道唤醒 `select()`，绝不直接杀进程），并采用 `start_new_session=True` + `os.killpg` + 显式关闭 `stdout/stderr` + `Device busy` 自愈清理；经连续 10 次 0.15s~0.3s 疯狂切档压测零故障。

---

## 坑 3：画面明明不卡，但延迟越来越大（滞后 1 秒多）
- **现象**：抓包 `ss -ti sport = :8081` 看到 `Send-Q` 飙到 `2.78 MB`（约 13 帧旧画面），`rtt` 飙到 `160 ms`。
- **根因**：TCP 缓冲膨胀（Bufferbloat）。把 `SO_SNDBUF` 设得过大（2MB，Linux 翻倍成 4MB）时，只要无线瞬时速率低于摄像头码率，内核就会一口气缓存十几帧旧视频慢慢发。
- **解法**：`SO_SNDBUF` 收敛到 `512KB` + `TCP_NOTSENT_LOWAT=128KB` + 每次发帧前通过 Linux `ioctl(TIOCOUTQ)` 检查内核队列，若积压超过 1 帧直接跳过旧帧、只发最新帧。实测 `Send-Q` 从 **2,785 KB 暴降到 99 KB（降 28 倍）**。

---

## 坑 4：Wi-Fi 看门狗导致板子一直在扫描、死活连不上 Wi-Fi
- **现象**：`journalctl -u NetworkManager` 反复出现 `disconnecting for new activation request`，`wlan0` 停在 `scanning`。
- **根因**：早期看门狗每 15 秒检查一次 `iw link`，刚好打断了处于 `connecting` 扫描握手阶段的 `nmcli` 连接，形成无限死循环。
- **解法**：在 `/usr/local/sbin/cam-wifi-watchdog.sh` 开头先检查 `nmcli -t -f DEVICE,STATE dev status`，只要 `wlan0` 处于 **`connecting*`** 状态直接放行退出，且巡检间隔调整为 20 秒、去掉多余的重复 `rescan`。

---

## 坑 5：`nmcli` 强设 `802-11-wireless.band a` 导致 `aic8800` 扫不到 5G Wi-Fi
- **现象**：`nmcli dev wifi list` 明明能看到 `TCM_5G`，但 `nmcli con up cam-5g` 报 `The Wi-Fi network could not be found`。
- **根因**：设置 `band=a` 后，NetworkManager 给 `wpa_supplicant` 下发了一个包含 45 个频点（含未开放频段 `4915/5035 MHz`）的超长 `freq_list`，香橙派 `aic8800` 驱动兼容不佳导致扫描异常。
- **解法**：因为华为路由器已拆出独立纯 5G 名称 `TCM_5G`，直接清空 `802-11-wireless.band ""`，由 SSID 本身锁定 5GHz。

---

## 坑 6：华为 Wi-Fi 7 路由器刚 Reset 完，4 台香橙派 1 台都连不上
- **现象**：华为后台看不到任何一台香橙派上线。
- **根因**：① Wi-Fi 7 / WPA3 / MLO 开启时下发的 PMF / 802.11be 扩展字段会被 `aic8800` 驱动拒连；② 5G 信道设为「自动」时可能漂到香橙派 CN 区域禁用的 `100~144` 信道或 `52~64` DFS 雷达信道。
- **解法**：华为后台改为 **纯 `WPA2-PSK`** + **关闭 Wi-Fi 7 / MLO / 双频优选** + **手动固定 5G 信道 `149` / 频宽 `80MHz`**。改完 25 秒内 4 台全部自动上线并满速握手 `600.4 Mbps`。

---

## 坑 7：华为开启「Wi-Fi 中继」后，网线直连也打不开 `192.168.3.1`
- **现象**：Windows 网线插华为路由，浏览器死活打不开 `http://192.168.3.1`，同时 `TCM_5G` 名字消失了。
- **根因**：华为在「Wi-Fi 中继」模式下会关闭自身 DHCP 与 `192.168.3.1` 入口，并把无线 SSID 临时同步成上级热点名（如 `hot`）。
- **解法**：中继仅作临时联网刷机过渡；刷完机后用卡针**长按背面 `Reset` 孔满 10 秒**直到灯灭闪烁恢复纯路由模式，30 秒后 `http://192.168.3.1` 百分百恢复。

---

## 坑 8：后台看到 4 台已连 Wi-Fi，但 Windows `index.html` 全部显示离线
按顺序 30 秒必定位：
1. **实际 IP 未更新为 `.101~.104`**：在华为「终端管理」看实际 IP——绑定静态 IP 后需把 4 台香橙派**断电重插一次**才会按新静态 IP 生效；
2. **浏览器记着旧地址**：打开「节点配置」，按路由器实际分配的 IP 逐行核对并修改，再点「保存并生效」。网页端恢复默认后保存会移除新增机位；
3. **Windows 开了代理或没关 Wi-Fi**：关掉梯子/代理软件、关掉 Windows Wi-Fi（只留网线直连），用新标签页直接打开 `http://192.168.3.101:8081/` 验证连通性；
4. **手机热点抢连**：正式切回华为纯路由时，记得关闭附近曾经连过的手机热点。

---

## 附录：以后混用其他品牌摄像头时的隐形避坑（已提前内置修复）
- 部分品牌 USB 摄像头在 MJPEG 帧里带 **EXIF 缩略图**（含额外的 `\xff\xd9`），普通拆帧会截断花屏。我们的 `cam_server.py` 已改为先找正文扫描头 `SOS(\xff\xda)` 再找 `EOI(\xff\xd9)`，天然免疫所有带 EXIF 缩略图的摄像头。
