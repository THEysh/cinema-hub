# Cinema Hub（找片助手）

> 一站式自托管家庭影院与 PT 自动化管家：多 PT 站直连搜片 · 智能硬链入库 · `.seed_vault` 锚点保种 · 边下边播 · 自动刷流 · 实时片库 · iOS PWA 与外部播放器联动 · Web 开机向导与自动检测 qB 端口 · 容器版本检测与手动更新。

[![CI & Docker Release](https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml/badge.svg)](https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## 核心特性

- **发现页智能挑种与可扩展 PT 站直连搜片**：接入 TMDB 热榜与内置 M-Team（馒头）官方 API（通过 `tools/pt_sites/` 插件化适配层支持后续扩展更多 PT 站），SSE 实时流式推送结果；内置抗 OpenSSL 3.x `SSLEOFError` 多边缘 IP 并发传输层；支持 **`tmdb_id → imdb_id` 精确防串片匹配**、详情卡内联「智能挑种 Top 5」（支持 `4K / 1080P / HDR / DV / REMUX / 中字` 及自定义偏好标签即时重排与整季去重组合）、虚拟化可折叠种子文件树（支持按目录三态勾选挑集下载）。
- **自动订阅追更中心**：支持按 TMDB 作品一键订阅追剧/追番/追电影（含全季与指定起始集），内置 **IMDb 直搜 + 缺集精准补漏**、24 小时自动同步 TMDB 播出进度、qBittorrent 实时下载进度与本地片库多状态分集格联动、热/温/冷智能分档调度与干跑试搜预览。
- **Web 首次开机配置向导（免 `.env`）+ 自动检测 qB 端口**：全新部署打开网页自动弹出 5 步可视化向导，支持 **自动检测 qBittorrent 端口**、**一键测试连接**（含 Docker `localhost` 智能探测与一键修复）、**可视化目录浏览器**，保存写入服务端 `settings.json` 即刻热生效，无需手改 `.env` 或重启容器；同时完全兼容老用户的 `.env` 配置。
- **Finder 版本检测与手动更新**：在 **管理中心 → 系统设置** 顶部直接检测 GitHub 最新 Release 与更新日志；挂载 `docker.sock`（叠加 `compose/docker-compose.updater.yml`）支持网页一键拉取新镜像并安全重建 `finder`（失败自动回滚），未挂载时提供宿主机一键更新脚本与命令。
- **`.seed_vault` 做种锚点护航（Mode A）**：下载完成后自动硬链入库并迁入独立做种锚点目录；在媒体库随意**改名、移动、打散甚至局部删减文件均不掉种**，零额外空间占用，支持一键补回或忽略局部删减。
- **实时媒体片库**：
  - 电影 / 剧集片库墙直连 **Jellyfin API + 实时磁盘校验**，改名/删片即时同步，内置多状态分集进度格并支持一键订阅与直达 Jellyfin；
  - 独立目录浏览模式支持真实磁盘树浏览、自动配对同名封面图、ffmpeg 8×8 缩略图与首帧截帧缓存、原生缩放看图、网页全屏与 90° 旋屏播放。
- **边下边播（Cinema Streamer）**：直连 qBittorrent 分片状态实时流式播放，支持 iOS fMP4 HEVC 零转码硬解、自动黑屏检测切 H.264 转码、中文字幕/图形字幕（PGS）按段提取、跨设备续播记忆与连播。
- **iOS 轻量手机版 & 原生播放器联动**：支持 Safari「添加到主屏幕」全屏 PWA；内置短时签名播放票据，一键唤起 **Infuse / VidHub / SenPlayer / VLC / Streamyfin** 原画直放。
- **自动化刷流、免费挑片与运维中心**：内置空间配额控盘刷流引擎、实时速率曲线、多盘调度与 SMART 温度告警；**免费候选池**提供规格/中字/分区筛选与一键「下载入库」；管理页与下载抽屉内置同步的 **qBittorrent 偏好设置面板**。

---

## 架构概览

```mermaid
flowchart LR
  subgraph Client["桌面浏览器 / iOS PWA / 外部播放器"]
    WEB["React + Tailwind 前端 (/)"]
    PLAYER["Infuse / VidHub / VLC / Streamyfin"]
  end
  subgraph Server["Docker 核心容器（3 容器 / 轻量 2 容器）"]
    FINDER["Cinema Hub (finder :8899)"]
    STREAM["Cinema Streamer (:8900)"]
    JF["Jellyfin (模式一内置 / 模式二外部)"]
    PT["PT 站点适配层 (内置 M-Team，可扩展)"]
    DB["resources.db (SQLite 单一账本)"]
    VAULT[".seed_vault 锚点 ↔ media 硬链接"]
  end
  QB["qBittorrent（宿主机 / NAS 自装，支持自动检测端口）"]
  WEB <--> FINDER
  PLAYER <--> FINDER
  FINDER <--> STREAM
  FINDER <--> QB
  FINDER <--> JF
  FINDER <--> PT
  FINDER <--> DB
  QB <--> VAULT
  JF --> VAULT
```

---

## 快速部署（两种接入模式，免 `.env` 开箱即用）

Cinema Hub 直接使用 GitHub Container Registry 预构建的多架构镜像（支持 `linux/amd64` 与 `linux/arm64`，群晖 / 飞牛 / Unraid / 威联通 / Linux / Windows 均可）。

### 推荐：一键初始化脚本（新用户 1 分钟完成）
只需回答 **1 个问题**（你的大容量数据盘路径，如 `D:/media` 或 `/mnt/disk1/media`），自动建好 `downloads/`、`media/` 目录、写入 `.env` 并启动容器，彻底避免下进系统盘：

```bash
git clone https://github.com/THEysh/cinema-hub.git
cd cinema-hub

# Windows：直接双击 setup.bat（或在终端运行 .\setup.bat）
# Linux / macOS / NAS：
bash setup.sh
```

也可以按下面 **2 种接入模式** 手动启动：

### 模式一：基础（`finder` + `streamer`）+ `jellyfin`（3 容器完整部署）

适合**尚未安装 Jellyfin** 的用户，一条命令同时拉起 `finder`、`streamer`、`jellyfin` 三个容器：

```bash
git clone https://github.com/THEysh/cinema-hub.git
cd cinema-hub

# 方式 1：零配置直接启动（数据默认存在当前目录 ./data）
docker compose up -d

# 方式 2（推荐）：指定大容量数据盘目录再启动
# Linux / NAS：
D1_ROOT=/mnt/disk1/media docker compose up -d
# Windows PowerShell：
# $env:D1_ROOT="D:/media"; docker compose up -d
```

- 启动后先初始化 Jellyfin：`http://<主机IP>:8096`（添加电影库 `/media/movies`、剧集库 `/media/tv`，并在 **控制台 → 高级 → API 密钥 → `+`** 新建一把 API Key）；
- 再打开 Cinema Hub：`http://<主机IP>:8899` 完成首次开机配置向导。

> 硬盘目录约定：挂载到容器 `/data` 后会自动使用 `downloads/`（下载区）、`media/{movies,tv,adult,...}`（媒体库）与 `.seed_vault/`（保种锚点）。**下载目录和媒体库同在一块物理盘内**，即可实现 0 额外空间占用的秒级硬链入库。

---

### 模式二：基础（`finder` + `streamer`）（2 容器轻量接入）

适合**本机或 NAS 上已经装好 Jellyfin** 的用户，只需下载单个 `docker-compose.lite.yml`，仅启动 `finder` 与 `streamer` 两个容器：

```bash
mkdir cinema-hub && cd cinema-hub
curl -fsSLO https://raw.githubusercontent.com/THEysh/cinema-hub/main/docker-compose.lite.yml

# 直接启动（默认挂载 ./data，也可通过 D1_ROOT 指定现有媒体盘目录）
D1_ROOT=/volume1/media docker compose -f docker-compose.lite.yml up -d
```

- 启动后打开 Cinema Hub：`http://<主机IP>:44881` 完成首次开机配置向导，填入你现有 Jellyfin 与 qBittorrent 的地址即可接管。

### 数据持久化与 `.seed_vault` 说明（不会丢数据）
所有媒体文件、做种锚点与系统状态**均持久化在宿主机硬盘上，不在容器可写层内**，删除或升级容器不会丢失任何数据：

| 数据目录 | 容器内路径 | 宿主机默认落点 | 说明 |
| :--- | :--- | :--- | :--- |
| `downloads/`、`media/`、**`.seed_vault/`** | `/data` | `${D1_ROOT}`（建议指向大容量数据盘） | 同盘硬链接 0 空间入库；`.seed_vault` 用于改名/移动不掉种 |
| `settings.json`、`resources.db`、`seedbank` | `/state` | 模式一 `./state`；模式二命名卷 `finder-state` | 全部系统配置、订阅、入库台账与种子仓库 |
| 字幕缓存 | `/subs` | Docker 命名卷 `streamer-subs` | 边下边播抽取的字幕缓存 |
| Jellyfin 配置 | `/config` | `./jellyfin/config`（模式一） | Jellyfin 媒体库元数据与用户配置 |

---

## 安装与配置 qBittorrent（下载器）

为避免 Docker 虚拟网络对 BT 连通性、IPv6 与磁盘 I/O 的损耗，**推荐直接在宿主机 / NAS 原生安装 qBittorrent**（也支持自动检测端口一键对接）：

### 1. 下载安装 qBittorrent
- **官方 GitHub Releases（推荐）**：https://github.com/qbittorrent/qBittorrent/releases
- **qBittorrent 官网下载页（Windows / macOS / Linux）**：https://www.qbittorrent.org/download
- **NAS 用户（群晖 / 威联通 / 飞牛 / Unraid）**：直接从各自应用商店 / 套件中心安装 qBittorrent 即可。

### 2. 开启 Web UI 并配置保存路径（约 30 秒）
1. 打开 qBittorrent → **工具 → 选项（设置）→ Web UI**；
2. 勾选 **「Web 用户界面（远程控制）」**：
   - **端口**：记下端口号（常见默认 `8080`，如被占用可改成 `8081`、`8999` 或任意高位端口）；
   - **用户名 / 密码**：设置你的管理员账号与强密码并保存；
3. 进入 **选项 → 下载**，将默认保存路径设为数据盘下的 `downloads` 目录（与媒体库 `media` 在同一块盘下，确保硬链生效）；
4. **路径自动映射**：当你在宿主机原生运行 qB（`host.docker.internal` 或 Windows 盘符 `D1_ROOT`）时，Cinema Hub 会**自动推导 `/data=<D1_ROOT>` 映射**，无需手动填写 `QB_PATH_MAP`！

### 3. 在 Cinema Hub 中自动检测并连接
打开 Cinema Hub 首次开机向导（或 **管理中心 → 系统设置 → qBittorrent 下载器**）：
1. 点击 **「自动检测端口」** —— 系统会自动并发扫描宿主机与容器内常见 qB 端口并校验指纹，识别后自动填入地址；
2. 填入刚才设置的用户名和密码 → 点击 **「测试连接」**，看到绿色版本号即配置成功！如果检测到 qB 默认保存路径与数据盘不一致，向导还会提示并提供 **「一键对齐保存路径」** 按钮。

> *(可选)* 如果你确实希望在 Docker 中运行 qBittorrent，项目 `compose/` 目录仍保留了可选叠加层 [compose/docker-compose.qb.yml](compose/docker-compose.qb.yml)，通过 `COMPOSE_FILE=docker-compose.yml;compose/docker-compose.qb.yml` 即可一并拉起。

---

## 完成首次开机配置向导

打开 Cinema Hub 网页会自动弹出 5 步可视化向导（无需手改 `.env`）：
1. **步骤 1（部署与安全）**：选择接入模式；如需公网访问可设置管理员账号密码（仅局域网可留空）。
2. **步骤 2（qBittorrent）**：点「**自动检测端口**」或手填地址（容器访问宿主机请填 `http://host.docker.internal:<端口>` 或局域网 IP，勿填 `localhost`）→ 填账号密码 → 点「**测试连接**」。
3. **步骤 3（Jellyfin）**：模式一保持默认 `http://jellyfin:8096`，模式二填现有 Jellyfin 地址 → 粘贴 API Key → 点「**测试连接**」。
4. **步骤 4（片源与刮削）**：
   - **TMDB**：内置公共体验 Key 开箱可用；建议前往 [themoviedb.org/settings/api](https://www.themoviedb.org/settings/api) 免费申请自己的 Key 填入（支持逗号分隔多把 Key 自动轮换）。
   - **M-Team（馒头 PT）**：在馒头网页「控制台 → 实验室 → 存取令牌」生成 `x-api-key` 填入 → 点「**测试馒头**」。
5. **步骤 5（存储目录）**：点「**浏览**」确认 `/data/downloads`、`/data/media/movies` 等目录无误 → 点「**保存并立即生效**」，配置即刻热重载，**无需重启容器**。

---

## 版本检测、手动更新与扩展

### 1. Finder 容器版本检测与网页一键更新
- 进入 **管理中心 → 系统设置** 顶部的 **「Finder 版本与更新」** 卡片，可随时点击「**检查更新**」查询 GitHub 最新 Release 与更新日志；
- **开箱即用 Web 一键更新**：默认编排（`docker-compose.yml` 与 `docker-compose.lite.yml`）已配置 `/var/run/docker.sock` 挂载，发现新版本时直接在网页点击「**立即更新**」，即可自动拉取最新 `ghcr.io/theysh/cinema-hub` 镜像并安全重建 `finder`（新容器启动失败时自动回滚旧容器）；
- **无 `docker.sock` 宿主机手动更新**：若出于安全策略注释掉了 `docker.sock` 挂载，可直接双击 [update-finder.bat](update-finder.bat)（Windows）或运行 [update-finder.sh](update-finder.sh)（Linux/NAS），或执行：

```bash
# 模式一（3 容器）
docker compose pull && docker compose up -d --remove-orphans

# 模式二（2 容器轻量版）
docker compose -f docker-compose.lite.yml pull && docker compose -f docker-compose.lite.yml up -d
```

### 2. 可扩展多 PT 站点架构（`tools/pt_sites/`）
自 `v2.2.0` 起，Cinema Hub 废弃了高内存占用的 Prowlarr / FlareSolverr，改用内置的插件化 PT 站点适配层：
- `PTSiteAdapter`（[base.py](tools/pt_sites/base.py)）与 `PTSiteRegistry`（[registry.py](tools/pt_sites/registry.py)）统一抽象搜片、订阅、源列表与连通性测试；
- 内置 `MTeamAdapter`（[mteam.py](tools/pt_sites/mteam.py)）并预留通用 `NexusPHPAdapter` 基类骨架（[nexusphp_base.py](tools/pt_sites/nexusphp_base.py)），方便后续快速扩展更多 PT 站；
- 共享抗 OpenSSL 3.x `SSLEOFError` 的多 IP 并发 TLS 传输层（[http_client.py](tools/pt_sites/http_client.py)）。

### 3. 可选部署叠加层（`compose/`）
| 文件 | 用途 |
| :--- | :--- |
| [compose/docker-compose.updater.yml](compose/docker-compose.updater.yml) | 挂载 `/var/run/docker.sock`，开启网页一键更新 `finder` |
| [compose/docker-compose.gpu.yml](compose/docker-compose.gpu.yml) | 为 Jellyfin 开启 NVIDIA NVENC 硬件转码 |
| [compose/docker-compose.proxy.yml](compose/docker-compose.proxy.yml) | 外网字幕 / 刮削按需走宿主机代理 |
| [compose/docker-compose.qb.yml](compose/docker-compose.qb.yml) | 在 Docker 内运行内置 qBittorrent（适合未装宿主机 qB 时） |
| [compose/docker-compose.dev.yml](compose/docker-compose.dev.yml) | 本地开发热挂载模式（`./tools:/app:ro` + 本地构建） |

---

## iPhone / iOS 使用指南

1. 用 iPhone Safari 打开 Cinema Hub 地址（局域网 IP 或公网 HTTPS 域名）；
2. 点底部「分享」→「**添加到主屏幕**」，获得无地址栏全屏 App 体验；
3. 点顶栏 **⚙ 设置**，选择外部播放器（**Infuse / VidHub / SenPlayer / VLC / Streamyfin**），一键原画直放 `.mkv / .wmv / 4K` 视频；
4. 在片库独立目录中网页看片时，支持原生全屏（画中画 + AirPlay）、网页沉浸全屏 + 90° 旋屏及倍速控制。

---

## 常见问题（FAQ）

1. **为什么填 `http://localhost:8080` 测试连接失败，但宿主机浏览器能打开？**
   - 因为测试连接是从 Docker 容器内发起的，容器内的 `localhost` 指向容器自身。请点「**自动检测端口**」，或填入 `http://host.docker.internal:<端口>` / 宿主机局域网 IP（模式一内置 Jellyfin 填 `http://jellyfin:8096`）。
2. **下载完成后没有自动硬链入库 / 占了双倍空间？**
   - 硬链接要求下载目录与媒体库目录位于**同一块物理硬盘 / 同一挂载卷**下；若宿主机运行 qB，请确认 `.env` 中 `QB_PATH_MAP`（如 `/data=I:/lib`）配置正确。
3. **老用户升级后会不会强制弹出向导覆盖 `.env`？**
   - **不会**。只要 `.env` 中已配置任意核心服务凭据（qB / Jellyfin / TMDB / 馒头），系统会自动识别并一次性迁移，不打扰老用户。

---

## 本地开发与测试

```bash
# 前端开发（React 19 + Vite + Tailwind CSS v4）
cd web
npm install
npm run dev      # 本地热更新
npm run build    # 构建产物输出到 tools/web-dist/

# 运行 Python 单元测试
python -m unittest tools/tests/test_subscribe.py tools/tests/test_brush_engine.py tools/tests/test_jav_meta.py tools/tests/test_file_vault.py tools/tests/test_resource_sync.py tools/tests/test_disk_manager.py tools/tests/test_stream_split.py tools/tests/test_settings_store.py tools/tests/test_pt_sites.py tools/tests/test_updater.py
python tools/tests/test_hls.py
python tools/tests/test_stream_playopts.py
```

---

## 免责声明与许可

- 本项目仅作为个人自托管媒体管理与播放效率工具，不提供、不索引、不托管任何受版权保护的媒体内容，请遵守当地法律法规与相关站点规则。
- 基于 [MIT License](LICENSE) 开源。
