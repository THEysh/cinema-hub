# Cinema Hub（找片助手）

> 一站式自托管家庭影院与 PT 自动化管家：聚合搜片 · 智能硬链入库 · `.seed_vault` 锚点保种 · 边下边播 · 自动刷流 · 实时片库 · iOS PWA 与外部播放器联动。

[![CI & Docker Release](https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml/badge.svg)](https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## 核心特性

- **发现与全站聚合搜片**：接入 TMDB 热榜、Prowlarr 公开源与 M-Team（馒头）官方 API，SSE 实时流式推送结果；支持种子文件树预览、挑集下载、图片内联预览。
- **`.seed_vault` 做种锚点护航（Mode A）**：下载完成后自动硬链入库并迁入独立做种锚点目录；在媒体库随意**改名、移动、打散甚至局部删减文件均不掉种**，零额外空间占用，支持一键补回或忽略局部删减。
- **实时媒体片库**：
  - 电影 / 剧集片库墙直连 **Jellyfin API + 实时磁盘校验**，改名/删片即时同步，点击一键直达 Jellyfin 对应影片详情页；
  - 独立目录浏览模式支持真实磁盘树浏览、自动配对同名封面图、ffmpeg 首帧截帧缓存、图片/GIF 灯箱左右滑切图、网页全屏与 90° 旋屏播放。
- **边下边播（Cinema Streamer）**：直连 qBittorrent 分片状态实时流式播放，支持 iOS fMP4 HEVC 零转码硬解、自动黑屏检测切 H.264 转码、中文字幕/图形字幕（PGS）按段提取、跨设备续播记忆与连播。
- **iOS 轻量手机版 & 原生播放器联动**：支持 Safari「添加到主屏幕」全屏 PWA；内置短时签名播放票据，一键唤起 **Infuse / VidHub / SenPlayer / VLC / Streamyfin** 原画直放。
- **Web 首次开机配置向导（去 `.env` 化）**：全新部署打开网页自动弹出 5 步可视化向导，支持新手全家桶 / 老鸟 NAS 接入双模式切换、**一键测试连接**（qB / Jellyfin / TMDB / 馒头 / Prowlarr）、**可视化目录浏览器**，保存写入服务端 `settings.json` 即刻热生效，无需手改 `.env` 或重启容器；同时完全兼容老用户的 `.env` 配置。
- **自动化刷流与磁盘健康运维**：内置空间配额控盘刷流引擎、实时速率曲线、TB/GB/MB 单位切换、多盘调度与 SMART 温度告警。

---

## 架构概览

```mermaid
flowchart LR
  subgraph Client["桌面浏览器 / iOS PWA / 外部播放器"]
    WEB["React + Tailwind 前端 (/)"]
    PLAYER["Infuse / VidHub / VLC / Streamyfin"]
  end
  subgraph Server["Docker 服务端载体（NAS / Linux / Windows）"]
    FINDER["Cinema Hub (finder :8899)"]
    STREAM["Cinema Streamer (:8900)"]
    QB["qBittorrent"]
    JF["Jellyfin"]
    PR["Prowlarr (可选)"]
    DB["resources.db (SQLite 单一账本)"]
    VAULT[".seed_vault 锚点 ↔ media 硬链接"]
  end
  WEB <--> FINDER
  PLAYER <--> FINDER
  FINDER <--> STREAM
  FINDER <--> QB
  FINDER <--> JF
  FINDER <--> PR
  FINDER <--> DB
  QB <--> VAULT
  JF --> VAULT
```

---

## 快速开始（Docker Compose · 免 `.env` 开箱即用）

无需提前手改 `.env`！支持两种部署模式，任选其一直接拉起，**首次打开网页自动弹出 5 步可视化配置向导**：

### 模式 A：新手全家桶（一键拉起全套服务）

包含 `Cinema Hub + Streamer + qBittorrent + Jellyfin + Prowlarr + FlareSolverr`：

```bash
git clone https://github.com/THEysh/cinema-hub.git
cd cinema-hub
docker compose up -d
```

### 模式 B：轻量接入模式（已有 qBittorrent & Jellyfin 的 NAS 玩家）

直接使用 GitHub Container Registry 预构建的多架构镜像（支持 `linux/amd64` 与 `linux/arm64`），仅需一个 `docker-compose.lite.yml`：

```bash
# 可选：D1_ROOT=/volume1/media docker compose -f docker-compose.lite.yml up -d
docker compose -f docker-compose.lite.yml up -d
```

启动后访问：`http://<你的主机IP>:44881`（全家桶默认 `8899`，可在 `.env` 中自定义 `FINDER_PORT` 与 `D1_ROOT`），按页面向导填入 qB / Jellyfin / 馒头 Key 并点「测试连接」即可立即生效（已内置公共 TMDB 体验 Key，开箱即可浏览热榜与海报）。

### 日常更新

```bash
# 轻量镜像版
docker compose -f docker-compose.lite.yml pull && docker compose -f docker-compose.lite.yml up -d

# 源码版
git pull && docker compose up -d --build
```

---

## iPhone / iOS 使用指南

1. 用 iPhone Safari 打开你的 Cinema Hub 地址（局域网 IP 或公网 HTTPS 域名）；
2. 点底部「分享」→「**添加到主屏幕**」，获得无地址栏全屏 App 体验；
3. 点顶栏 **⚙ 设置**，选择你常用的播放器（**Infuse / VidHub / SenPlayer / VLC / Streamyfin**），即可一键原画直放 `.mkv / .wmv / 4K` 视频。

---

## 本地开发

```bash
# 前端开发（React 19 + Vite + Tailwind CSS v4）
cd web
npm install
npm run dev      # 本地热更新
npm run build    # 构建产物输出到 tools/web-dist/

# 运行 Python 单元测试
python -m unittest tools/tests/test_file_vault.py tools/tests/test_resource_sync.py tools/tests/test_disk_manager.py
python tools/tests/test_hls.py
```

---

## 免责声明与许可

- 本项目仅作为个人自托管媒体管理与播放效率工具，不提供、不索引、不托管任何受版权保护的媒体内容，请遵守当地法律法规与相关站点规则。
- 基于 [MIT License](LICENSE) 开源。
