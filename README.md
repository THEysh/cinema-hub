# Cinema Hub（找片助手）

> 一站式自托管家庭影院与 PT 自动化管家：聚合搜片 · 智能硬链入库 · `.seed_vault` 锚点保种 · 边下边播 · 自动刷流 · 实时片库 · iOS PWA 与外部播放器联动 · Web 开机配置向导（免 `.env`）。

[![CI & Docker Release](https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml/badge.svg)](https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## 核心特性

- **发现页智能挑种与全站聚合搜片**：接入 TMDB 热榜、Prowlarr 公开源与 M-Team（馒头）官方 API，SSE 实时流式推送结果；支持 **`tmdb_id → imdb_id` 精确防串片匹配**、详情卡内联「智能挑种 Top 5」（支持 `4K / 1080P / HDR / DV / REMUX / 中字` 及自定义偏好标签即时重排与整季去重组合）、虚拟化可折叠种子文件树（支持按目录三态勾选挑集下载）。
- **自动订阅追更中心**：支持按 TMDB 作品一键订阅追剧/追番/追电影（含全季与指定起始集），内置 **IMDb 直搜 + 缺集精准补漏**、24 小时自动同步 TMDB 播出进度、qBittorrent 实时下载进度与本地片库多状态分集格联动、热/温/冷智能分档调度（支持自定义检查间隔且编辑实时生效）与干跑试搜预览。
- **Web 首次开机配置向导（去 `.env` 化）**：全新部署打开网页自动弹出 5 步可视化向导，支持新手全家桶 / 老鸟 NAS 接入双模式切换、**一键测试连接**（含 Docker `localhost` 智能探测与一键修复）、**可视化目录浏览器**，保存写入服务端 `settings.json` 即刻热生效，无需手改 `.env` 或重启容器；同时完全兼容老用户的 `.env` 配置。
- **`.seed_vault` 做种锚点护航（Mode A）**：下载完成后自动硬链入库并迁入独立做种锚点目录；在媒体库随意**改名、移动、打散甚至局部删减文件均不掉种**，零额外空间占用，支持一键补回或忽略局部删减。
- **实时媒体片库**：
  - 电影 / 剧集片库墙直连 **Jellyfin API + 实时磁盘校验**，改名/删片即时同步，内置多状态分集进度格（已入库点播 / 下载中·待入库 / 缺集点搜）并支持一键订阅与直达 Jellyfin；
  - 独立目录浏览模式支持真实磁盘树浏览、自动配对同名封面图、ffmpeg 首帧截帧缓存、图片/GIF 灯箱左右滑切图、网页全屏与 90° 旋屏播放。
- **边下边播（Cinema Streamer）**：直连 qBittorrent 分片状态实时流式播放，支持 iOS fMP4 HEVC 零转码硬解、自动黑屏检测切 H.264 转码、中文字幕/图形字幕（PGS）按段提取、跨设备续播记忆与连播。
- **iOS 轻量手机版 & 原生播放器联动**：支持 Safari「添加到主屏幕」全屏 PWA；内置短时签名播放票据，一键唤起 **Infuse / VidHub / SenPlayer / VLC / Streamyfin** 原画直放。
- **自动化刷流、免费挑片与运维中心**：内置空间配额控盘刷流引擎、实时速率曲线、TB/GB/MB 单位切换、多盘调度与 SMART 温度告警；**免费候选池**提供搜片同款规格/中字/分区标签、快捷筛选、按需翻页与**一键「下载入库」**；管理页与下载抽屉内置同步的 **qBittorrent 偏好设置面板**。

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
    PR["Prowlarr + FlareSolverr (可选)"]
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

## 从 0 开始完整部署教程（免 `.env` 开箱即用）

无需提前手改 `.env`！请根据你的设备情况选择 **模式 A（新手全家桶）** 或 **模式 B（已有 qB / Jellyfin 轻量接入）**：

### 模式 A：新手全家桶（从 0 一键拉起全套服务）

适合刚准备搭建家庭影院、还没有安装 qBittorrent 和 Jellyfin 的用户。包含：`Cinema Hub + Streamer + qBittorrent + Jellyfin + Prowlarr + FlareSolverr`。

#### 第 1 步：拉起容器

```bash
git clone https://github.com/THEysh/cinema-hub.git
cd cinema-hub

# 方式 1：零配置直接启动（数据默认存在当前目录 ./data）
docker compose up -d

# 方式 2（推荐）：指定你的大容量硬盘作为数据盘再启动
# Linux / NAS：
D1_ROOT=/mnt/disk1/media docker compose up -d
# Windows PowerShell：
# $env:D1_ROOT="D:/media"; docker compose up -d
```

> 硬盘目录约定：挂载到容器 `/data` 后会自动生成 `downloads/`（下载区）、`media/{movies,tv,adult,...}`（媒体库）与 `.seed_vault/`（保种锚点）。**下载目录和媒体库同在一块盘内**，即可实现 0 额外空间占用的秒级硬链入库。

#### 第 2 步：初始化 qBittorrent（约 30 秒）

1. 查看 qBittorrent 首次启动生成的随机临时密码：
   ```bash
   docker logs qbittorrent | grep -i password
   ```
2. 浏览器打开 `http://<主机IP>:8080`，使用用户名 `admin` 与临时密码登录；
3. 进入 **设置 → Web UI**，修改为你自己记得住的密码并保存；
4. 进入 **设置 → 下载**，确认默认保存路径为 `/data/downloads`。

#### 第 3 步：初始化 Jellyfin 并获取 API Key（约 1 分钟）

1. 浏览器打开 `http://<主机IP>:8096`，按页面提示完成语言与管理员账号初始化；
2. 添加媒体库（容器内对应路径为 `/media`）：
   - **电影** → 文件夹选 `/media/movies`
   - **节目（剧集/番剧）** → 文件夹选 `/media/tv`
   - （可选）独立目录库 → 文件夹选 `/media/adult`
3. 进入 **控制台 → 高级 → API 密钥 → `+`**，新建一把名称为 `CinemaHub` 的 API Key 并复制备用。

#### 第 4 步：打开 Cinema Hub 完成 5 步可视化向导

浏览器打开 `http://<主机IP>:8899`，首次进入会自动弹出 **「Cinema Hub 开机配置向导」**：

1. **步骤 1（部署与安全）**：选择「**新手全家桶模式**」（自动预填容器内网地址）；如需公网访问，可顺手设置管理员账号密码（仅局域网使用可留空）。
2. **步骤 2（qBittorrent）**：地址保持默认 `http://qbittorrent:8080`，填入刚才改好的用户名和密码 → 点 **「测试连接」**，看到绿色版本号即通过。
3. **步骤 3（Jellyfin）**：地址保持默认 `http://jellyfin:8096`，粘贴 Jellyfin API Key → 点 **「测试连接」**，看到服务器名与版本号即通过。
4. **步骤 4（片源与刮削）**：
   - **TMDB**：已内置开源社区公共体验 Key，开箱即可浏览发现页热榜与海报；建议有空去 [themoviedb.org/settings/api](https://www.themoviedb.org/settings/api) 免费申请自己的 Key 填入（支持逗号分隔填多把 Key 自动故障轮换）。
   - **M-Team（馒头 PT）**：如有账号，在馒头网页「控制台 → 实验室 → 存取令牌」生成 `x-api-key` 填入 → 点 **「测试馒头」**（直连 API，无需 Prowlarr）。
   - **Prowlarr（可选）**：如需要搜公开 BT 源，见下方 [公开 BT 源配置指南](#进阶配置prowlarr--flaresolverr-公开索引器)。
5. **步骤 5（存储目录）**：点「**浏览**」确认 `/data/downloads`、`/data/media/movies` 等目录无误 → 点 **「保存并立即生效」**，系统会热加载全部配置，**无需重启容器**！

---

### 模式 B：轻量接入模式（NAS 上已有 qBittorrent & Jellyfin 的玩家）

直接使用 GitHub Container Registry 预构建的多架构镜像（支持 `linux/amd64` 与 `linux/arm64`，群晖 / 飞牛 / Unraid / 威联通 / Linux / Windows 均可），只需下载单个 `docker-compose.lite.yml`：

```bash
mkdir cinema-hub && cd cinema-hub
curl -fsSLO https://raw.githubusercontent.com/THEysh/cinema-hub/main/docker-compose.lite.yml

# 直接启动（默认挂载 ./data，也可通过 D1_ROOT 指定 NAS 现有媒体目录）
D1_ROOT=/volume1/media docker compose -f docker-compose.lite.yml up -d
```

启动后访问 `http://<你的主机IP>:44881`，自动弹出开机向导：
- 在第 1 步选择「**老鸟 NAS 接入模式**」；
- 填入你现有 qBittorrent 与 Jellyfin 的地址（**重要：Docker 容器内请填 `http://host.docker.internal:<端口>` 或宿主机局域网 IP 如 `http://192.168.1.10:8096`，不要填 `localhost`**；若误填了 `localhost`，点击「测试连接」时系统会自动探测可用地址并提供「一键改用并重测」按钮）；
- 全部测通后点击「保存并立即生效」即可接管。

#### 附：零风险独立沙盒体验（不影响现有服务）

如果你想在不干扰现有生产环境的前提下体验全新 0 配置流程，可用独立项目名和端口拉起一个沙盒：

```powershell
# Windows PowerShell 示例（Linux/macOS 将 $env: 改为前缀变量即可）
mkdir F:\cinema-test\data -Force
cd F:\cinema-test
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/THEysh/cinema-hub/main/docker-compose.lite.yml" -OutFile "docker-compose.lite.yml"
$env:FINDER_PORT="45881"; $env:STREAMER_PORT="45092"
docker compose -p cinema-test -f docker-compose.lite.yml up -d
# 访问 http://localhost:45881 体验首次向导；测完一键彻底清理：
# docker compose -p cinema-test -f docker-compose.lite.yml down -v
```

---

## 进阶配置：Prowlarr + FlareSolverr 公开索引器

> **如果你只用 M-Team（馒头）PT 站，本节可完全跳过！** Cinema Hub 直连馒头官方 API，不依赖 Prowlarr；且不配 Prowlarr 时，公开搜片也会自动降级直连 `dmhy`（动漫花园）保底。

如果你希望一次性聚合搜索数十个公开 BT 源（Nyaa / YTS / dmhy / Mikan / 1337x 等），全新启动的 Prowlarr 默认是空的，按以下 3 步配置一次即可：

### 1. 获取 Prowlarr API Key 并接入 Cinema Hub
1. 浏览器打开 `http://<主机IP>:9696` 完成 Prowlarr 初始登录设置；
2. 进入 **Settings → General → Security**，复制 **API Key**；
3. 在 Cinema Hub 的开机向导（或 **管理中心 → 系统设置**）中填入：
   - Prowlarr 地址：`http://prowlarr:9696`（轻量模式填宿主机 IP 或 `http://host.docker.internal:9696`）
   - Prowlarr API Key：粘贴刚才复制的 Key
4. 点击 **「测试 Prowlarr」** 并保存。

### 2. 添加免登录公开 BT 索引器
进入 **Prowlarr → Indexers → `+ Add Indexer`**，筛选 `Privacy: Public`，推荐勾选以下常用高命中公开站：
- **动漫 / 番剧**：`dmhy`（动漫花园）、`Nyaa.si`、`Mikan`（蜜柑计划）、`ACG.RIP`、`Bangumi Moe`
- **电影 / 剧集**：`YTS`、`The Pirate Bay`、`TorrentGalaxy`、`TorrentDownloads`

### 3. 按需绑定 FlareSolverr（破解 Cloudflare 五秒盾）
部分站点（如 `1337x`、`EZTV`、`TorrentDownloads`）带有 Cloudflare JS 挑战，直连会返回 403 / 0 结果，需借助同套件中的 `flaresolverr` 容器：

1. 进入 **Prowlarr → Settings → Indexers → Indexer Proxies → `+` → 选择 `FlareSolverr`**；
2. 填写：
   - **Name**：`FlareSolverr`
   - **Tags**：输入 `flaresolverr` 并回车生成标签
   - **Host**：`http://flaresolverr:8191/`
3. 点 **Test** 确认绿色通过后保存；
4. 回到 **Indexers**，**只编辑那些被 Cloudflare 拦截的站点**（如 `1337x`、`EZTV`），在 `Tags` 中加上 `flaresolverr` 并保存。

> ⚠️ **性能避坑**：**千万不要给所有公开站都打 `flaresolverr` 标签！** 公开无盾站点（如 `dmhy`、`Nyaa.si`、`YTS`、`Mikan`）直连只需 0.5 秒；全挂 FlareSolverr 会让每次搜索启动大量无头 Chromium，把搜索耗时拖慢到几十秒。

*(进阶：源码目录下也附带了命令行批量导入脚本 `tools/indexer_add.py` 与 `tools/indexer_add_proxy.py`，可在 `.env` 配好 `PROWLARR_API_KEY` 后通过脚本一键添加并测试索引器。)*

---

## 日常更新与常用操作

```bash
# 轻量镜像版（推荐，拉取最新预构建镜像）
docker compose -f docker-compose.lite.yml pull && docker compose -f docker-compose.lite.yml up -d

# 全家桶源码版
git pull && docker compose up -d --build
```

- **随时修改配置 / 重跑向导**：所有参数均可在网页端 **「管理中心 → 系统设置」** 随时修改并热重载生效，也可点击右上角「**打开配置向导**」重新走一遍引导流程。
- **自定义端口与多硬盘（可选 `.env`）**：如需自定义映射端口、外网域名、或挂载多块数据盘（`D1_ROOT` / `D2_ROOT`），可参考 [.env.example](.env.example) 复制一份 `.env` 按需修改；也可直接在 **「管理中心 → 存储与硬盘」** 可视化增删磁盘。
- **可选部署叠加层**：`compose/` 目录下提供 [compose/docker-compose.gpu.yml](compose/docker-compose.gpu.yml)（NVIDIA NVENC 硬解）与 [compose/docker-compose.proxy.yml](compose/docker-compose.proxy.yml)（qB 直连 + 外网索引/字幕按需走宿主机代理），可按需通过 `-f` 或 `COMPOSE_FILE` 叠加使用。

---

## iPhone / iOS 使用指南

1. 用 iPhone Safari 打开你的 Cinema Hub 地址（局域网 IP 或公网 HTTPS 域名）；
2. 点底部「分享」→「**添加到主屏幕**」，获得无地址栏全屏 App 体验；
3. 点顶栏 **⚙ 设置**，选择你常用的外部播放器（**Infuse / VidHub / SenPlayer / VLC / Streamyfin**），即可一键生成短时签名票据并原画直放 `.mkv / .wmv / 4K` 视频；
4. 在片库独立目录中直接网页看片时，支持双指/按钮切换 **原生全屏（自动旋屏 + 画中画 + AirPlay）**、**网页沉浸全屏 + 90° 旋屏（无视竖屏锁定）** 及倍速控制。

---

## 常见问题（FAQ）

1. **为什么在「系统设置」里填 `http://localhost:8096` 或 `http://localhost:26296` 测试连接失败，但浏览器能打开？**
   - 因为「测试连接」是从 Docker 容器内部发起的，容器内的 `localhost` 指向容器自身，而非宿主机。
   - **解决方法**：同套 Docker 全家桶请填容器服务名（`http://jellyfin:8096`、`http://qbittorrent:8080`）；宿主机或其他 NAS 上的服务请填 `http://host.docker.internal:<端口>` 或局域网 IP（如 `http://192.168.1.10:8096`）。系统测试失败时也会自动探测可用地址并提供「一键改用」按钮。
2. **下载完成后没有自动硬链入库 / 占了双倍空间？**
   - 硬链接要求下载目录（`/data/downloads`）与媒体库目录（`/data/media`）必须位于**同一挂载卷 / 同一块物理硬盘**下，且 qBittorrent 与 Cinema Hub 看到的容器内路径保持一致（同为 `/data`）。
3. **老用户升级后会不会强制弹出向导覆盖我原来的 `.env`？**
   - **不会**。只要 `.env` 中已配置任意核心服务凭据（qB / Jellyfin / TMDB / 馒头 / Prowlarr），系统会自动识别为已配置用户，不弹出向导；后续仅在你在「系统设置」主动点击保存时才会将变更写入 `settings.json`。

---

## 本地开发

```bash
# 前端开发（React 19 + Vite + Tailwind CSS v4）
cd web
npm install
npm run dev      # 本地热更新
npm run build    # 构建产物输出到 tools/web-dist/

# 运行 Python 单元测试
python -m unittest tools/tests/test_subscribe.py tools/tests/test_brush_engine.py tools/tests/test_settings_store.py tools/tests/test_file_vault.py tools/tests/test_resource_sync.py tools/tests/test_disk_manager.py
python tools/tests/test_hls.py
```

---

## 免责声明与许可

- 本项目仅作为个人自托管媒体管理与播放效率工具，不提供、不索引、不托管任何受版权保护的媒体内容，请遵守当地法律法规与相关站点规则。
- 基于 [MIT License](LICENSE) 开源。
