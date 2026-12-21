# Cinema Hub 项目当前状态汇总

> 更新时间：2026-12-21  
> 当前版本：**`v2.7.0`**（GitHub：`THEysh/cinema-hub`，分支 `main`）

---

## 1. 项目定位与架构总览

**Cinema Hub** 是一套面向家庭宽带 / NAS 用户的轻量级私有影院与 M-Team（馒头）PT 自动化中枢，采用「**极简容器 + 宿主机 qBittorrent**」架构：

| 部署模式          | Compose 文件                | 包含容器                                     | 适用场景                          |
| ------------- | ------------------------- | ---------------------------------------- | ----------------------------- |
| **标准全家桶（推荐）** | `docker-compose.yml`      | `finder` + `jellyfin` + `streamer`（3 容器） | 新手一键部署，自带 Jellyfin 与内置转码流媒体服务 |
| **轻量接入模式**    | `docker-compose.lite.yml` | `finder` + `streamer`（2 容器）              | 已有现成 Jellyfin 的 NAS / 老用户     |

- **已废弃并移除**：Prowlarr、FlareSolverr（消除冗余容器与维护负担，改为可插拔直连 PT 站点适配层）。
- **下载器接入**：推荐宿主机安装 qBittorrent（Windows / Linux / NAS），通过 `host.docker.internal` 或局域网 IP 接入，支持自动端口探测与默认保存路径自动对齐。
- **Web 一键更新**：默认挂载 `/var/run/docker.sock`，支持网页端检测 GitHub Release、实时显示拉取进度条，并在官方 `ghcr.io` 遇到 `EOF`/断流时自动回落至国内加速源（`ghcr.nju.edu.cn` / `ghcr.m.daocloud.io`）并自动 retag。

---

## 2. 核心子系统现状

### 2.1 片源搜索与可扩展站点适配层（`tools/pt_sites/`）

- **架构**：`base.py`（抽象基类）+ `registry.py`（注册表）+ `http_client.py`（修复 OpenSSL 3.x `SSLEOFError`）+ `mteam.py`（M-Team 官方 API 适配器）+ `nexusphp_base.py`（预留 NexusPHP 站点扩展基类）。
- **能力**：M-Team 三入口（`api2.m-team.cc` / `api.m-team.io` / `api.m-team.cc`）自动容错切换，支持全局令牌桶限流保护。

### 2.2 自动追剧订阅系统（`tools/subscribe.py`）

- **能力**：支持电影 / 剧集（单季与全季模式）自动追更、分辨率/中字/Free 过滤、多版本按做种数择优、本地片库与 qB 三重去重、磁盘余量保护。
- **稳定性加固（`v2.4.1`）**：
  - 引入 `_aired_ep_ceiling()` 按 `air_dates` / `aired_episodes` 计算真实已播集上限；
  - 无明确集号的 `S01` 整季包在已播集已全部收齐时自动跳过，防止重复抓取旧包；
  - 整季包集数标记严格不超过已播集上限，绝不误标未来未播集导致后续漏抓。

### 2.3 媒体入库、账本与三向删除（`tools/organizer.py`、`tools/resource_ledger.py`）

- **能力**：同盘硬链接零拷贝入库（保留原种继续做种）、TMDB 元数据与海报本地 LRU 缓存、成人区独立库与番号识别（`jav_meta.py`）、自动补字幕（`subtitle_fetch.py`）、片库/下载/qB 三向联动删除（非阻塞后台任务 + 右下角卡片式 Toast 反馈）。
- **自愈加固（`v2.4.1`）**：`scan_once()` 自动清理「源路径已不存在、且 0 文件入库」的纯冲突失败记录，避免片库残留无海报幽灵异常卡片。

### 2.4 智能刷流引擎（`tools/brush.py`）

- **双模式切换（`v2.3.5` / `v2.3.6`）**：
  - **循环刷流模式（默认）**：落盘 `{盘根}/brush`，做种到期 / 低产换血 / 超配额自动删种删文件腾空间；
  - **刷流并入库模式**：下载完成后立即按分区默认分类（电影→`movies`、剧集→`tv`、成人→`adult/...`、其他→`other`）同盘零拷贝转正入库并继续做种，盘满前自动暂停拉新、绝不删已入库资源。
- **上传稳态四大优化（`v2.4.0`）**：
  1. **新种 90 秒安全补汇报（Reannounce）**：每颗种终身最多 1 次，抢首发 Peer；
  2. **保上传下行自适应让路**：总上传 ≥ 65% 时温和抑制刷流新种下载，防机械盘 I/O 卡顿与上行 ACK 拥塞（与用户影片下载优先避让互斥协调）；
  3. **选种防盒子红海 + 快速换血**：真蓝海首发加权、盒子扎堆红海惩罚；循环模式下无 Peer 持续 10 分钟提前换血、下载期变红海持续 15 分钟提前止损；
  4. **qB 家宽刷流参数体检与一键优化**：可视化检查并一键写入 7 项核心参数（`FastestUpload`、`FixedSlots`、上传槽位、连接数、异步 I/O 线程）。
- **免费期防计费止损护栏（`v2.5.3`）**：
  - 统一提取 `discountEndTime`、`promotionRule.endDate` 与魔力商城单种免费 `mallSingleFree.endDate`，强制按东八区（`UTC+8`）解析精确时间戳；
  - 无论循环模式还是刷流并入库模式，只要未手动标记「保留入库」且距离免费结束不足 **5 分钟**仍未下完，立即执行「**先 `pause` 止血 → 趁免费期 `reannounce` 结清流量 → 删除种子和文件**」；冻结态同样强制 `pause` 兜底；
  - 手动输入 `tid` 加种不在候选池时，自动调用 `/api/torrent/detail` 实查免费状态与精确截止时间，非免费或临期（<5 分钟）直接拦截。
- **其他护栏**：代理出口直连合规检测（防 TUN/代理白刷）、Windows 网卡失效自动自愈、用户普通影片下载优先避让。

### 2.5 M-Team 馒头卡市（`tools/mteam_cards.py`、`web/src/components/admin/MteamCardsSection.tsx`）

- **零额外配置（`v2.5.0` ~ `v2.5.5`）**：直接复用现有 `MTEAM_API_KEY`（`x-api-key`）调用馒头官方 `/api/pt-card/*` 接口，挂载在「管理中心 → 馒头卡市」。
- **核心功能**：
  - **背包一键卖卡与批量卖卡**：默认按**同类别（N/R/SR/SSR/UR）当前市场在售最低价（地板价）**挂卖，支持行内或批量自定义净价覆盖、一键「全选多余卡（每种留 1 张）」；
  - **市场实时行情与盘口**：按稀有度查全市场卖一/买一/24h 成交量，支持单卡实时盘口弹窗快捷买入/挂卖与我的挂单撤单；
  - **防限流架构（`v2.5.4` / `v2.5.5`）**：全局单通道匀速请求节流（`1.1s` 间隔 + 限流 8s 冷却）、按单稀有度独立缓存 120s、仅拉取地板价（砍掉多余历史成交请求）、批量挂卖 `3.5s` 稳态串行 + 偶发限流自动退避重试（10s / 20s 最多 2 次）+ 连续限流自动熔断保护；
  - **移动端适配（`v2.5.2`）**：响应式卡片布局，手机端与桌面端均清晰无挤压。

### 2.6 馒头账号防删号保活（`tools/mteam_login.py`）

- **能力**：每日凌晨 03:00 自动执行网页协议真实登录（multipart/form-data + HMAC-SHA1 `_sgin` 签名 + `did` 设备号复用 + 2FA/TOTP 自动算码 + 邮箱验证码兜底），维护 `lastLogin` 防 40 天删号，并持久化最新 JWT。
- **连通性测试（`v2.3.7`）**：系统设置与开机配置向导均支持「测试 API」与「测试登录」分开实测，含本地 Base32 密钥格式预检。

### 2.7 新手向导、配置管理与自更新（`tools/settings_store.py`、`tools/updater.py`）

- **零门槛配置**：UI 修改写入 `state/settings.json` 热生效（优先级高于 `.env`）；支持部署模式自动识别、qB 端口自动检测与路径同步、Jellyfin 端口自动检测 + 直达 API 密钥页、本机代理（v2rayN/Clash）自动检测。
- **自更新与容错（`v2.3.8` / `v2.3.9`）**：GHCR 瞬时 `EOF` 自动重试 + 自动回落至 `ghcr.nju.edu.cn` / `ghcr.m.daocloud.io` 并 retag。

### 2.8 前端界面（`web/`）

- React 19 + TypeScript + Vite + Tailwind + TanStack Query，编译产物直接输出至 `tools/web-dist/` 由后端托管，零额外前端容器。

---

## 3. 近期版本演进里程碑

| 版本                  | 核心变更                                                                      |
| ------------------- | ------------------------------------------------------------------------- |
| `v2.2.x`            | 移除 Prowlarr/FlareSolverr；新增 `pt_sites/` 适配层与 SSL 修复；上线 Web 一键更新与流式进度条     |
| `v2.3.0` ~ `v2.3.4` | 新手部署精简与 README 重写；馒头防删号保活（含 2FA/TOTP）；片库后台删除 + Toast；Jellyfin/代理/部署模式自动检测 |
| `v2.3.5` ~ `v2.3.9` | 刷流「并入库模式」切换；保活登录测试；GHCR 瞬时 `EOF` 重试与国内镜像源自动回落 + retag                     |
| `v2.4.0` ~ `v2.4.1` | 刷流上传稳态四大优化；修复订阅无集号 `S01` 包误抓与未播集误标；自动清理片库幽灵异常记录                           |
| `v2.5.0` ~ `v2.5.2` | 上线「馒头卡市」（背包查价、一键卖卡、批量卖卡、盘口买卖、撤单）；修复移动端排版重叠与新增同类别地板价定价                     |
| `v2.5.3`            | 刷流免费期防计费止损全面加固（提前 5 分钟暂停→汇报→删除、补齐魔力商城免费与 UTC+8 时区解析、手动加种详情校验）             |
| `v2.5.4` ~ `v2.5.5` | 馒头卡市全局请求节流、按稀有度 120s 独立缓存与限流自动退避重试；精简卖卡策略仅保留「同类别当前最低价（地板价）」，再降 50% 请求量    |
| `v2.6.0`            | 全面稳定性与体验加固：修复 5 处必炸/静默失效 Bug（删除护栏/网卡自愈/退役盘账本/Streamer 路径映射/重排）；硬链原子替换与 `rmtree` 护栏；刷流免费期 Fail-Closed；流媒体 `ffmpeg` 管道防死锁与 HLS 拖动路由；配置测试防密钥泄露；自更新启动稳定性校验回滚；前端设置防丢草稿、卡市防呆停轮询、搜片/片库性能优化；CI 接入 `ruff` 静态门禁 |
| `v2.6.1`            | 统一全站暗色弹窗体系：替换馒头卡市全部 6 处浏览器原生 `window.confirm` 为暗色 `ConfirmDialog`，单卡实时盘口弹窗统一迁移至 `ModalShell` |
| `v2.6.2`            | 镜像更新提速：修复 `Dockerfile` `APP_VERSION` 位置避免破坏 `ffmpeg`/`pip` 层缓存（日常更新从 62MB 降至 ~1~2MB）；`updater.py` 新增并发网络测速自动选源、龟速（<150 KB/s）自动熔断切源与实时速度显示 |
| `v2.6.3`            | Web 一键更新新增「取消更新」能力（`POST /api/system/update/cancel`）：拉取阶段可秒级中断并释放锁直接切换新版，容器切换阶段防误取消；修复刷新页面后更新按钮未禁用的体验缺陷 |
| `v2.6.4`            | 刷流策略极简化（5 项底层技术开关与限速收拢进默认折叠的「高级参数与智能护栏」）；新增下载期龟速占槽止损（<500 KB/s 持续 15 分钟自动腾槽）、低速安全补汇报、qB 体检新增 TCP+uTP 与 UPnP 一键修复；修复开启管理员密码时 `Dockerfile` 健康检查误报 `unhealthy` |
| `v2.7.0`            | 循环刷流升级为「上传 + 时魔」统一引擎：内置 3 档收益目标（`抢上传` / `均衡双修` / `专刷时魔`），支持按 `SEEDERS ASC` 拉取冷门免费老种、A 值与单 GB 时魔效率打分、高时魔豁免与满盘低时魔优胜劣汰、顶部时魔总 A 值实时展示 |

---

## 4. 质量保障与 CI/CD

- **CI 流水线（`.github/workflows/ci-release.yml`）**：每次 push `main` 或打 `v*` tag 自动执行：
  - Python 语法检查（`py_compile`）
  - 全部核心回归测试套件（`test_subscribe.py`、`test_brush_engine.py`、`test_brush_free_guard.py`、`test_mteam_cards.py`、`test_settings_store.py`、`test_updater.py`、`test_pt_sites.py`、`test_disk_manager.py`、`test_resource_sync.py`、`test_file_vault.py`、`test_jav_meta.py`、`test_stream_split.py` 等）
  - 前端类型检查与生产构建（`tsc -b && vite build`）
  - 多架构 Docker 镜像自动构建并推送至 `ghcr.io/theysh/cinema-hub`

---

## 5. 待演进方向（Backlog）

1. **更多 PT 站点接入**：基于 `tools/pt_sites/nexusphp_base.py` 按需扩展其他主流 NexusPHP 站点适配器。
2. **成人区目录浏览增强**：评估是否增加目录浏览模式下的受控删除与二次确认能力。
