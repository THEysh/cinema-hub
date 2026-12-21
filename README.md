# Cinema Hub（找片助手）

> 一站式自托管家庭影院管家：搜片下载 · 自动整理入库 · 改名不掉种 · 边下边播 · 自动追剧 · PT 自动刷流 · 网页一键更新。

[![CI & Docker Release](https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml/badge.svg)](https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## 能做什么

- **发现热榜 & 精准搜片**：内置 TMDB 热门影视榜与 M-Team（馒头）PT 直连，自动按画质（4K / 1080P / HDR / 中字）挑种，支持勾选单集下载。
- **自动入库 & 改名不掉种**：下载完成后秒级硬链接整理进 Jellyfin 媒体库（**不占双倍空间**），并在后台维护隐藏做种目录 `.seed_vault`，你在片库随便改名、移动都不会掉种。
- **自动订阅追剧**：一键订阅正在连载的剧集/番剧，新集一发布自动下载并补齐缺集。
- **边下边播 & 手机看片**：种子刚下几分钟就能直接在线播放；支持 iPhone 添加到主屏幕全屏使用，并可一键唤起 Infuse / VidHub / VLC 原画直放。
- **PT 自动刷流**：内置控盘刷流引擎，自动挑选免费热门种赚取上传量，与影视媒体库物理隔离，绝不污染片库。
- **网页可视化配置 & 一键更新**：全程网页点选配置（无需手改复杂配置文件），有新版本时在网页点一下即可带进度条自动升级。

---

## 新手 5 分钟部署指南

开始前只需准备好两样东西：**Docker**（Windows/macOS 装 [Docker Desktop](https://www.docker.com/products/docker-desktop/)，NAS 用自带 Docker）和 **qBittorrent**。

---

### 第 1 步：安装并配置 qBittorrent（约 1 分钟）

推荐直接在电脑或 NAS 上安装原生 qBittorrent（下载速度最稳、不耗代理流量）：

1. **下载安装**：
   - GitHub 官方下载：https://github.com/qbittorrent/qBittorrent/releases
   - 官网下载（Windows / macOS / Linux）：https://www.qbittorrent.org/download
   - NAS 用户（群晖 / 飞牛 / 威联通 / Unraid）：直接在应用商店搜索安装 `qBittorrent`。
2. **开启 Web UI**：
   - 打开 qBittorrent → **工具 → 选项（设置）→ Web UI**；
   - 勾选 **「Web 用户界面（远程控制）」**；
   - 记下端口号（默认 `8080`，如果被占用可改成 `8081` 等），设置好你的 **用户名** 和 **密码**，点保存。
3. **设置默认下载路径**：
   - 在 **选项 → 下载** 里，把「默认保存路径」设为大容量硬盘下的 `downloads` 目录（例如 `D:\media\downloads`）。

---

### 第 2 步：启动 Cinema Hub 容器（二选一，约 2 分钟）

#### 方式 A：一键初始化脚本（最推荐，自动建目录并启动）

适合绝大多数新手，只需回答 **1 个问题**（存放影片的大容量硬盘路径，例如 `D:/media`）：

```bash
git clone https://github.com/THEysh/cinema-hub.git
cd cinema-hub
```

- **Windows**：直接双击项目文件夹里的 **`setup.bat`**（按提示输入数据盘路径，选模式 1 或模式 2 即可）。
- **Linux / macOS / NAS**：在终端执行：
  
  ```bash
  bash setup.sh
  ```

---

#### 方式 B：手动启动（两种接入模式）

如果你习惯直接用 `docker compose` 命令，按是否已有 Jellyfin 选择一种：

**模式一：完整 3 容器（`finder` + `streamer` + `jellyfin`）** — 适合还没装 Jellyfin 的用户

```bash
git clone https://github.com/THEysh/cinema-hub.git
cd cinema-hub

# Linux / NAS（把 /mnt/disk1/media 换成你的大容量硬盘目录）：
D1_ROOT=/mnt/disk1/media docker compose up -d

# Windows PowerShell：
$env:D1_ROOT="D:/media"; docker compose up -d
```

- 浏览器先打开 `http://<你的IP>:8096` 完成 Jellyfin 初始向导：
  1. 添加媒体库：电影选 `/media/movies`，剧集选 `/media/tv`；
  2. 进入 **控制台 → 高级 → API 密钥 → `+`**，新建一把 API Key 复制备用。
- 然后打开 Cinema Hub：`http://<你的IP>:8899`。

**模式二：轻量 2 容器（`finder` + `streamer`）** — 适合已有 Jellyfin 的用户

```bash
mkdir cinema-hub && cd cinema-hub
curl -fsSLO https://raw.githubusercontent.com/THEysh/cinema-hub/main/docker-compose.lite.yml

# 把 /volume1/media 换成你的大容量硬盘目录：
D1_ROOT=/volume1/media docker compose -f docker-compose.lite.yml up -d
```

- 启动后打开 Cinema Hub：`http://<你的IP>:44881`。

---

### 第 3 步：完成网页开机向导（约 2 分钟）

首次打开 Cinema Hub 网页会自动弹出 **5 步配置向导**，跟着点完即可直接使用：

1. **部署与安全**：选择刚才启动的模式（3 容器或 2 容器）；如果只在家里局域网用，管理员密码可留空。
2. **连接 qBittorrent**：
   - 点击右上角 **「自动检测端口」**，系统会自动找到你的 qB 地址并填入；
   - 填好第 1 步设置的用户名和密码 → 点 **「测试连接」**；
   - 如果下方提示 qB 保存路径不一致，直接点 **「一键对齐保存路径」** 即可（宿主机原生 qB 会自动完成路径映射，无需手动折腾）。
3. **连接 Jellyfin**：
   - 模式一地址保持默认 `http://jellyfin:8096`，模式二填你现有 Jellyfin 的局域网地址；
   - 粘贴 Jellyfin API Key → 点 **「测试连接」** 通过。
4. **片源与刮削**：
   - **TMDB**：已内置公共体验 Key，直接就能显示海报和热榜（有空建议去 [themoviedb.org/settings/api](https://www.themoviedb.org/settings/api) 免费申请一把自己的 Key）；
   - **M-Team（馒头 PT）**：
     - **获取 API 令牌**：登录馒头网页 → **控制台 → 實驗室 → 存取令牌** → 生成并复制 `x-api-key`，填入后点 **「测试馒头」**；
     - **防 40 天不登录删号保活（推荐，在「系统设置 → M-Team 馒头 PT」填写）**：进入馒头网页 **控制台 → 安全設定** → 开启 **「啟用密碼+動態驗證碼二級驗證」**，先用手机验证器扫码完成绑定，同时把页面显示的 **Base32 字母数字密钥**（不是 6 位临时数字）连同登录用户名、密码一起填入系统设置保存，系统每天凌晨 03:00 自动真登录保活。
5. **存储硬盘**：确认目录无误后点击 **「保存并立即生效」**，无需重启容器，立刻开始用！

---

## 日常如何更新版本

以后项目发布新版本时，不需要重装：

1. **网页一键更新（推荐，默认已开启）**：
   - 进入 **管理中心 → 系统设置**，在顶部 **「Finder 版本与更新」** 卡片点 **「检查更新」**；
   - 发现新版本后直接点 **「立即更新」**，页面会显示实时下载进度条，完成后自动重启并刷新（失败会自动回滚旧版本）。
2. **宿主机脚本更新（备用）**：
   - **Windows**：双击根目录的 `update-finder.bat`；
   - **Linux / macOS / NAS**：运行 `bash update-finder.sh`。

---

## 数据存在哪？升级容器会丢电影吗？

**不会丢数据。** 所有电影、做种文件和系统配置都保存在宿主机硬盘上，不在容器内部：

| 内容                        | 宿主机位置                                   | 说明                 |
|:------------------------- |:--------------------------------------- |:------------------ |
| 下载文件、电影/剧集库、`.seed_vault` | 你设置的 `D1_ROOT` 数据盘                      | 同一块盘内秒级硬链入库，不占双倍空间 |
| 系统配置、订阅、入库记录、种子库          | `./state`（轻量版为 Docker 卷 `finder-state`） | 升级或重装容器配置全保留       |
| Jellyfin 海报与媒体库配置         | `./jellyfin/config`（模式一）                | 随宿主机持久化            |

---

## 新手常见问题（FAQ）

1. **填 `http://localhost:8080` 测试连接失败，但浏览器明明能打开？**
   - 容器里的 `localhost` 指的是容器自己，不是你的电脑。请直接点 **「自动检测端口」**，或改成 `http://host.docker.internal:8080` / 电脑局域网 IP（如 `http://192.168.1.10:8080`）。
2. **下载完成后没自动入库，或者占了双倍硬盘空间？**
   - 请确保 qB 的默认保存路径与 `D1_ROOT` 在**同一块物理硬盘**下的 `downloads` 目录；在开机向导或系统设置里点一下 **「测试连接」**，按提示点 **「一键对齐保存路径」** 即可。
3. **手机（iPhone）怎么用最方便？**
   - 用 Safari 打开 Cinema Hub 地址 → 点底部「分享」→ **「添加到主屏幕」** 即可像独立 App 一样全屏使用；在右上角设置里选好 Infuse / VidHub / VLC 即可一键调用外部播放器。
4. **网页点「立即更新」拉镜像报错或很慢？**
   - 国内直连 GitHub 镜像源（`ghcr.io`）可能不稳定。如本机开了代理工具（如 v2rayN），请在 Docker Desktop 的 **Settings → Resources → Proxies** 填入本地代理端口（例如 `http://127.0.0.1:10808`），并在代理路由里把 `qbittorrent.exe` 设为直连（不要把 `com.docker.backend.exe` 设为直连）。

<details>
<summary>进阶：可选叠加层（NVIDIA 显卡硬解 / 按需代理 / Docker 版 qB）</summary>

在项目目录的 `.env` 文件中通过 `COMPOSE_FILE` 按需叠加（Windows 用 `;` 分隔，Linux/macOS 用 `:` 分隔）：

- `compose/docker-compose.gpu.yml`：为 Jellyfin 开启 NVIDIA 显卡硬件转码
- `compose/docker-compose.proxy.yml`：外网字幕/刮削走宿主机代理
- `compose/docker-compose.qb.yml`：如不想在宿主机装 qB，改在 Docker 内运行 qBittorrent

</details>

---

## 免责声明与许可

- 本项目仅作为个人自托管媒体管理与播放工具，不提供、不索引、不托管任何受版权保护的媒体内容，请遵守当地法律法规与相关站点规则。
- 基于 [MIT License](LICENSE) 开源。
