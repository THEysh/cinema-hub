<div align="center">

# Cinema Hub · 影视助手

**一站式自托管家庭影院与 PT 自动化管家**

搜片下载 · 零空间硬链入库 · 改名永不掉种 · 边下边播 · 自动追剧 · PT 刷上传 / 刷时魔 · 网页一键更新

<p>
  <a href="https://github.com/THEysh/cinema-hub/releases/latest">
    <img src="https://img.shields.io/github/v/release/THEysh/cinema-hub?style=flat-square&color=3b82f6&label=Release" alt="Latest Release" />
  </a>
  <a href="https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml">
    <img src="https://github.com/THEysh/cinema-hub/actions/workflows/ci-release.yml/badge.svg" alt="CI & Docker Release" />
  </a>
  <img src="https://img.shields.io/badge/Docker-GHCR%20Multi--Arch-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker Multi-Arch" />
  <img src="https://img.shields.io/badge/React%2019%20%2B%20Python%203-Full--Stack-10b981?style=flat-square" alt="Tech Stack" />
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-6366f1?style=flat-square" alt="MIT License" />
  </a>
</p>

<p>
  <a href="#-核心亮点">核心亮点</a> ·
  <a href="#-界面预览">界面预览</a> ·
  <a href="#-为什么选择-cinema-hub">对比优势</a> ·
  <a href="#-自动化工作链路">工作链路</a> ·
  <a href="#-新手-5-分钟部署指南">5 分钟部署</a> ·
  <a href="#-日常升级与数据安全">升级与数据</a> ·
  <a href="#-新手常见问题-faq">FAQ</a>
</p>

<br />

<img src="docs/assets/preview-discover.jpg" alt="Cinema Hub 影视助手发现页与热门影视榜" width="100%" />

</div>

---

## ✨ 核心亮点

- **🎬 发现热榜 & 精准搜片 & 馒头分类库**：内置 TMDB 热门影视榜、M-Team（馒头）PT 官方 API 全站直连与 **馒头分类库**（动态同步官网两级分类树与「我的收藏」+ 本地 SQLite 缓存 + 视口懒识别 TMDB/JAV）；自动识别 4K / 1080P / HDR / 杜比视界 / 中文字幕并智能推荐最佳种子，支持剧集勾选单集下载与缺失集一键凑齐。
- **🔗 零空间硬链入库 & 改名永不掉种（支持 Jellyfin / Emby）**：下载完成后秒级硬链接整理进 **Jellyfin 或 Emby** 媒体库（**不占双倍磁盘空间**），系统可自动识别媒体服务器类型；后台维护隐藏保种仓库 `.seed_vault`，在片库里任意改名、归类或在 qB 自由移动都不会掉种，并支持三向删除同步。
- **▶️ 边下边播 & 全平台原画直放（iOS / Android / 纯血鸿蒙）**：种子刚下几分钟即可在线流畅播放（内置 H.264 自动转码与内嵌字幕抽取，支持一键顺序下载预热与封面五态可播提示）；支持手机 PWA 全屏安装，一键唤起 **Infuse / VidHub / Fileball / VLC / SenPlayer / mpvKt / Next Player / Nova / Just Player / Reex / nPlayer / MX Player**，并提供 **纯血鸿蒙（OpenHarmony）识别** 与 **一键复制局域网原画直链**（支持剧集点集复制与 iOS Safari 同步复制）。
- **🔥 PT 自动刷流 & 刷时魔双模式引擎**：
  - **🚀 刷上传模式**：专追免费首发热门新种，支持高产保护、无 Peer 提前换血、用户看片自动让路；
  - **✨ 刷时魔模式**：默认锁定 `50~500` 人免费老种甜蜜区（单种 `5~100 GB`），下完 0 上传永久保种、满盘自动停手养老不删种，并实时对接站方真实每小时时魔；
  - **🛡️ 家宽与账号护栏**：内置**低分享率防封号拦截（默认 0.30，免费/刷流不受影响）**、**每日全机上传上限（24h 00:00 自动重置，达标压至 1 KB/s 保活不掉时魔）**、**代理出口防风控保护**、**qB 家宽参数一键体检优化**，以及 **M-Team 每日 03:00 自动网页登录保活**（防 40 天删号）。
- **📺 自动追剧订阅 · 内容分级锁 · 多端通知推送**：一键订阅连载剧集/番剧；支持 **6 位 PIN 码分级锁（L1 纯净模式 ↔ L2 完整模式）**；支持 **Bark（iOS）与 MeoW（安卓/鸿蒙）** 入库与告警消息推送；内置磁盘 SMART 温度/健康监控与跨盘容量管理。
- **⚡ 零手改配置 & 网页一键升级**：首次打开自动弹出 5 步可视化向导，全程网页点选；新版本支持**多镜像源并发测速自动选源**、带实时速度与进度条的一键升级（支持随时取消与失败自动回滚）。

---

## 📸 界面预览

### 1. PT 自动刷流 & 刷时魔控制台

站内分享率与真实时魔总览 · 实时上传/下载曲线 · 刷上传 / 刷时魔双模式切换 · 每日上传上限熔断守护 · 馒头防删号保活：

<img src="docs/assets/preview-brush.jpg" alt="Cinema Hub PT 自动刷流与刷时魔控制台" width="100%" />

### 2. 片库详情与分集状态矩阵

单集绿点进度矩阵 · 自动检测缺集并一键补齐 · 支持 Jellyfin 与外部原生播放器直放 · 同盘硬链入库源管理：

<img src="docs/assets/preview-library-detail.jpg" alt="Cinema Hub 片库详情与分集状态矩阵" width="100%" />

### 3. 馒头卡市行情与盘口查价

复用 M-Team API Key 免额外配置 · 按稀有度查价 · 一键按地板价批量卖卡与盘口买入：

<img src="docs/assets/preview-cards.jpg" alt="Cinema Hub 馒头卡市行情与盘口查价" width="100%" />

---

## ⚡ 为什么选择 Cinema Hub？

| 维度         | Cinema Hub（影视助手）                                     | 传统多工具拼接方案                       |
|:---------- |:---------------------------------------------------- |:------------------------------- |
| **部署与上手**  | **3 容器 / 2 容器开箱即用**，5 步网页向导自动检测 qB 端口与路径             | 需手写多套配置、逐个打通索引器/下载器/媒体库路径映射     |
| **入库与保种**  | 同盘秒级硬链 + `.seed_vault` 护种，**改名不掉种、0 双倍占用**           | 经常因改名断链红种，或复制入库导致磁盘翻倍爆满         |
| **观影体验**   | 内置**边下边播** + 手机一键唤起 Infuse / Fileball / VidHub / VLC | 必须等整部电影下完刮削后才能看，移动端外链配置繁琐       |
| **PT 自动化** | 原生融合**刷上传 + 刷时魔 + 每日上传上限 + 账号自动保活**                  | 需额外维护 Vertex / 定时脚本 / 保活脚本，彼此割裂 |
| **家宽稳定性**  | **代理出口防风控** + 用户下载优先避让 + qB 参数一键体检                   | 误开代理白刷不计流量、刷流抢占家宽导致看片卡顿         |
| **更新与维护**  | 网页内**多源测速一键更新**（支持中途取消与自动回滚）                         | 需手动 SSH 拉镜像、重建容器，国内拉取常超时卡死      |
| **隐私与数据**  | **100% 本地自托管**，零遥测、零广告、所有凭据与媒体留存本机                   | —                               |

---

## 🏗️ 自动化工作链路

```mermaid
flowchart LR
    A["TMDB 热榜 / M-Team PT"] --> B["Cinema Hub 影视助手"]
    B -->|"智能挑种 / 自动追剧 / 刷流"| C["qBittorrent"]
    C -->|"下载中实时分片"| D["Streamer 边下边播"]
    C -->|"下载完成"| E[".seed_vault 硬链入库"]
    E -->|"0 空间双份 · 改名不掉种"| F["Jellyfin / Emby 媒体库"]
    D & F --> G["网页 / PWA / Infuse / VidHub / mpvKt / VLC / 纯血鸿蒙直链"]
```

---

## 🚀 新手 5 分钟部署指南

开始前只需准备好两样东西：**Docker**（Windows/macOS 装 [Docker Desktop](https://www.docker.com/products/docker-desktop/)，NAS 用自带 Docker）和 **qBittorrent**。

---

### 第 1 步：安装并配置 qBittorrent（约 1 分钟）

推荐直接在电脑或 NAS 宿主机安装原生 qBittorrent（下载速度最稳、不耗代理流量）：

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

如果你习惯直接用 `docker compose` 命令，按是否已有 Jellyfin / Emby 选择一种：

**模式一：完整 3 容器（`finder` + `streamer` + `jellyfin`）** — 适合还没装媒体服务器的用户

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
- 然后打开 Cinema Hub（影视助手）：`http://<你的IP>:8899`。

**模式二：轻量 2 容器（`finder` + `streamer`）** — 适合已有 **Jellyfin** 或 **Emby** 的用户

```bash
mkdir cinema-hub && cd cinema-hub
curl -fsSLO https://raw.githubusercontent.com/THEysh/cinema-hub/main/docker-compose.lite.yml

# 接入已有 Jellyfin 或 Emby（默认自动识别，也可加 MEDIA_SERVER_TYPE=emby / EMBY_URL=...）：
# Linux / NAS（把 /volume1/media 换成你的大容量硬盘目录）：
D1_ROOT=/volume1/media docker compose -f docker-compose.lite.yml up -d

# Windows PowerShell：
$env:D1_ROOT="D:/media"; docker compose -f docker-compose.lite.yml up -d
```

- 启动后打开 Cinema Hub（影视助手）：`http://<你的IP>:44881`（向导或「管理中心 → 系统设置」中点击 **「自动检测」** 即可自动识别宿主机/局域网的 Jellyfin 或 Emby 服务）。

---

### 第 3 步：完成网页开机向导（约 2 分钟）

首次打开 Cinema Hub 网页会自动弹出 **5 步配置向导**，跟着点完即可直接使用：

1. **部署与安全**：选择刚才启动的模式（3 容器或 2 容器）；如果只在家里局域网用，管理员密码可留空。
2. **连接 qBittorrent**：
   - 点击右上角 **「自动检测端口」**，系统会自动找到你的 qB 地址并填入；
   - 填好第 1 步设置的用户名和密码 → 点 **「测试连接」**；
   - 如果下方提示 qB 保存路径不一致，直接点 **「一键对齐保存路径」** 即可（宿主机原生 qB 会自动完成路径映射，无需手动折腾）。
3. **连接媒体服务器（Jellyfin / Emby）**：
   - 模式一地址保持默认 `http://jellyfin:8096`，模式二可点 **「自动检测端口」** 或直接填写现有 Jellyfin / Emby 的局域网地址（服务类型默认 **「自动识别」**，也可手动切换 `Jellyfin` / `Emby`）；
   - 粘贴控制台生成的 API Key → 点 **「测试连接」** 通过。
4. **片源与刮削**：
   - **TMDB**：已内置公共体验 Key，直接就能显示海报和热榜（有空建议去 [themoviedb.org/settings/api](https://www.themoviedb.org/settings/api) 免费申请一把自己的 Key）；
   - **M-Team（馒头 PT）**（向导与系统设置内均内置 **「📖 图文教程」** 弹窗）：
     - **获取 API 令牌**：登录馒头网页 → **控制台 → 實驗室 → 存取令牌** → 生成并复制 `x-api-key`，填入后点 **「测试 API」**；
     - **防 40 天不登录删号保活（推荐，在「系统设置 → M-Team 馒头 PT」填写）**：进入馒头网页 **控制台 → 安全設定** → 开启 **「啟用密碼+動態驗證碼二級驗證」**，先用手机验证器（如 2FAS / Google Authenticator）扫码完成绑定，同时把页面显示的 **Base32 字母数字密钥**（不是每 30 秒变的 6 位临时数字）连同登录用户名、密码一起填入系统设置保存，系统每天凌晨 03:00 自动真登录保活。
5. **存储硬盘**：确认目录无误后点击 **「保存并立即生效」**，无需重启容器，立刻开始用！

---

## 🔄 日常升级与数据安全

### 如何升级新版本

- **网页一键更新（推荐）**：进入 **管理中心 → 系统设置 → Cinema Hub 版本与更新**，点击 **「检查更新 → 立即更新」**。引擎会自动对直连与国内加速源并发测速择优拉取，实时展示下载速度与进度条，支持随时 **「取消更新」**，失败自动回滚。
- **宿主机脚本更新（备用）**：Windows 双击 `update-finder.bat`；Linux / macOS / NAS 运行 `bash update-finder.sh`。

### 升级或重装会丢电影和配置吗？

**绝对不会。** 所有媒体文件、做种数据与系统配置全部持久化在宿主机硬盘上：

| 数据内容                      | 宿主机存储位置                          | 说明            |
|:------------------------- |:-------------------------------- |:------------- |
| 下载文件、电影/剧集库、`.seed_vault` | 你指定的 `D1_ROOT` 数据盘               | 同盘秒级硬链，不占双倍空间 |
| 系统设置、订阅、入库账本、刷流状态         | `./state`（轻量版为 `finder-state` 卷） | 升级或重建容器配置完整保留 |
| Jellyfin 刮削海报与媒体库数据库      | `./jellyfin/config`（完整版）         | 随宿主机持久化       |

---

## 🛠️ 技术栈与进阶叠加层

- **后端**：Python 3（纯标准库高性能 HTTP 服务 + 独立 `streamer` 边下边播引擎 + FFmpeg 硬解/转码与字幕抽取）
- **前端**：React 19 + TypeScript + Vite + Tailwind CSS + TanStack Query + Radix UI
- **部署**：Docker Multi-Arch（`linux/amd64` + `linux/arm64`），GHCR 自动构建发布

<details>
<summary>进阶：按需叠加 NVIDIA 显卡硬解 / 代理 / Docker 版 qBittorrent</summary>

启动时用 `-f` 直接叠加对应文件即可（全程无需手动编辑配置文件）：

- `compose/docker-compose.gpu.yml`：为 Jellyfin 开启 NVIDIA 显卡硬件转码
- `compose/docker-compose.proxy.yml`：外网字幕/刮削显式走宿主机代理
- `compose/docker-compose.qb.yml`：在 Docker 容器内运行 qBittorrent

```bash
# 示例：开启 NVIDIA 显卡硬解
docker compose -f docker-compose.yml -f compose/docker-compose.gpu.yml up -d
```

</details>

---

## ❓ 新手常见问题（FAQ）

1. **填 `http://localhost:8080` 测试连接失败，但浏览器明明能打开？**
   - 容器里的 `localhost` 指的是容器自己，不是你的电脑。请直接点 **「自动检测端口」**，或改成 `http://host.docker.internal:8080` / 电脑局域网 IP（如 `http://192.168.1.10:8080`）。
2. **下载完成后没自动入库，或者占了双倍硬盘空间？**
   - 请确保 qB 的默认保存路径与 `D1_ROOT` 在**同一块物理硬盘**下的 `downloads` 目录；在开机向导或系统设置里点一下 **「测试连接」**，按提示点 **「一键对齐保存路径」** 即可。
3. **手机（iPhone / Android / 鸿蒙）怎么用最方便？**
   - iPhone 用 Safari 打开 Cinema Hub 地址 → 点底部「分享」→ **「添加到主屏幕」** 即可像独立 App 一样全屏使用；
   - 在影片详情页点击播放器切换按钮，iOS 可一键唤起 **Infuse / VidHub / Fileball / VLC / SenPlayer / Outplayer / nPlayer**，Android 可唤起 **mpvKt / Next Player / Nova / Just Player / Reex / VLC / VidHub / nPlayer / MX Player**，纯血鸿蒙（HarmonyOS NEXT）支持自动识别并提供 **VidHub / VLC / 复制原画直链**。
4. **网页点「立即更新」拉镜像报错或很慢，或者开了 v2rayN 怕刷流扣机场流量？**
   - 网页一键更新内置**多源并发测速自动选源**（直连 GHCR + 国内加速源）；如本机开了 v2rayN 代理，请在 **Docker Desktop → Settings → Resources → Proxies** 中将上方 `Docker Desktop proxy` 设为 `Manual`（HTTP 与 HTTPS 均填 `http://127.0.0.1:10808`，Bypass 填 `localhost,127.0.0.1,.local`），下方 `Containers proxy` 保持 **`No proxy`**。
   - 在 **管理中心 → 刷流中心** 点击 **「v2rayN TUN 分流指南」**，可直接一键复制 4 条直连规则并实时验证出口。

---

## 📄 免责声明与开源许可

- 本项目仅作为个人自托管家庭媒体管理与播放工具，不提供、不索引、不托管任何受版权保护的媒体内容，请遵守当地法律法规与相关站点规则。
- 基于 [MIT License](LICENSE) 开源。如果 Cinema Hub 帮到了你，欢迎点一颗 ⭐ Star 支持！
