# 4 路无线高清摄像头系统（Orange Pi 4 Pro × 4 + 华为路由 + Windows）

一套面向**高清、高帧率、超低延迟、纯离线稳定运行（1 小时+）**的 4 路无线图传与四分屏监控方案。  
所有核心能力均已落地并经真实硬件压测验证，**无需外网、零云端依赖、插电即用**。

> 👤 **给人看（推荐可视化版）**：直接用浏览器双击打开 **[方案全景手册.html](方案全景手册.html)**（零依赖离线网页，含拓扑图、性能柱状图、一键复制 MAC/IP、华为路由可勾选清单、键帽快捷键图与 8 大踩坑筛选卡片）。
>
> 🤖 **发给 AI Agent 接手用**：直接把 **[AGENT_HANDOFF.md](AGENT_HANDOFF.md)** 发给任何 AI 助手（Antigravity / Claude Code / Codex / Cursor 等），即可按标准契约与防回退红线直接运维、扩容或二开。

---

## 一、系统长什么样？

```mermaid
flowchart LR
    C1["1号机 · Orange Pi 4 Pro<br/>192.168.3.101:8081"] -->|"5GHz Wi-Fi 6 · 600Mbps"| R["华为 Wi-Fi 7 路由器<br/>纯离线路由模式 · TCM_5G"]
    C2["2号机 · Orange Pi 4 Pro<br/>192.168.3.102:8081"] -->|"5GHz Wi-Fi 6 · 600Mbps"| R
    C3["3号机 · Orange Pi 4 Pro<br/>192.168.3.103:8081"] -->|"5GHz Wi-Fi 6 · 600Mbps"| R
    C4["4号机 · Orange Pi 4 Pro<br/>192.168.3.104:8081"] -->|"5GHz Wi-Fi 6 · 600Mbps"| R
    R -->|"千兆 / 2.5G 有线网线"| PC["Windows 电脑<br/>(关闭自身 Wi-Fi)<br/>启动四分屏监控.bat"]
```

### 核心亮点（为什么这套方案很稳、很清晰）
1. **榨干香橙派而不发热**：采用**方案 A（零拷贝原生 MJPEG 直出）**，直接转发摄像头硬件编码画面，即使跑 **4K@30fps（187 Mbps）** 香橙派 CPU 占用也仅 **6.4%、温度 ~42°C**。
2. **自选分屏与单路智能切换**（以四台设备为例）：
   - **2×2 四分屏**：默认 `720p@60fps`（单路约 30 Mbps，4 路并发轻松跑在 5GHz Wi-Fi 6 舒适区）。
   - **点击画面或按 `1`~`9`**：临时放大单路并断开其他视频流。开启智能切档时默认切至 `1080p60`，按 `Esc` 返回所选组合。
3. **不积压延迟、不怕跑久卡死**：
   - 后端有 **`TIOCOUTQ` 内核队列防缓冲膨胀**（队列压超 1 帧自动跳旧帧，实测将发送积压直降 28 倍）+ **4.5 秒防假死看门狗** + **单线程独占 `ffmpeg` 生命周期**（彻底杜绝切档产生孤儿进程）。
   - 前端采用 `fetch + ReadableStream + AbortController + Canvas`（解码忙自动丢旧帧、5 秒断流自动重连、90°/270° 旋转无裁边）。
4. **插电即用、抗断网**：4 台香橙派均配置了**开机自启调优 + 开机自启摄像头服务 + 无限重试 20 秒 Wi-Fi 断线自愈看门狗**，路由器比板子晚开机或中途重启也能自动连回。

---

## 二、日常使用只需 3 步（5 分钟上手）

1. **通电**：给华为路由器（不插宽带线）和 4 台香橙派（插好足额 5V/3A 电源与 USB 摄像头，不插网线）通电，等待约 30 秒让 4 台自动连上 `TCM_5G`。
   *(注意：正式使用时请关掉附近曾连过的手机热点，避免抢连。)*
2. **接电脑**：用一根网线把 **Windows 电脑直连华为路由器任意网口**，并**关掉 Windows 的 Wi-Fi**（以及代理软件）。
3. **开大屏**：把整个 [console](console/) 文件夹拷到 Windows 桌面，双击 **`启动四分屏监控.bat`**！
   - 网页和桌面端均可直接勾选顶部机位编号，自动排布并记住选择。通过「节点配置 → 添加机位」填写新节点地址并保存，即可继续接入第 5 路及更多机位。
   - `1`~`9` 或点击画面：单路全屏 · `0` / `Esc`：回所选分屏 · `Space`：全屏下互切 `1080p60 / 4k30` · `H`：藏浮层 · `F`：全屏 · `S`：抓拍当前可见机位。

---

## 三、完整文档与文件导航

| 类别 | 文件 | 给谁看 / 解决什么问题 |
| :--- | :--- | :--- |
| **AI 交接** | [AGENT_HANDOFF.md](AGENT_HANDOFF.md) | **专门发给 AI Agent**：完整技术契约、禁止回退红线、排障与扩容标准动作 |
| **方案原理** | [docs/01-architecture-and-benchmarks.md](docs/01-architecture-and-benchmarks.md) | 为什么选方案 A、5 档完整实测数据、降延迟对比、HTML vs 原生桌面分析 |
| **硬件清单** | [docs/02-hardware-bom.md](docs/02-hardware-bom.md) | 路由器/香橙派/摄像头/供电/网线采购规格与 4 台现役设备资产表 |
| **路由配置** | [docs/03-router-setup-huawei.md](docs/03-router-setup-huawei.md) | 华为 Wi-Fi 7 路由器一步步配置 SOP（离线路由、WPA2、信道 149、静态 IP 表） |
| **板端运维** | [docs/04-orangepi-setup-sop.md](docs/04-orangepi-setup-sop.md) | 香橙派一键刷机、3 个自启服务说明、HTTP API 接口与一键回滚原系统 |
| **观看手册** | [网页控制台](docs/05-windows-console-guide.md) · [原生桌面端](desktop/README.md) | 自选分屏、添加机位、快捷键与录像注意事项 |
| **排障宝典** | [docs/06-troubleshooting-and-lessons.md](docs/06-troubleshooting-and-lessons.md) | 本次亲历的 **8 个真实坑位**（现象 → 根因 → 一招解决），防止任何返工 |
| **板端代码** | [node/](node/) | `cam_server.py`、`tune_performance.sh`、`setup_wifi.sh`、`rollback_shache.sh`、`orangepi-cam.service` |
| **网页控制台** | [console/](console/) | `index.html`、`启动四分屏监控.bat`（零安装，整目录拷去 Windows 双击即用） |
| **原生桌面端** | [desktop/](desktop/) | `main.py`（PySide6/Qt6 原生解码 + 按 `R` 零 CPU 无损录像）、`启动原生桌面端.bat`、`打包Windows_EXE.bat` |
| **运维脚本** | [scripts/](scripts/) | `deploy_node.sh`（单机一键部署）、`health_check.sh`（4 路一键巡检） |
