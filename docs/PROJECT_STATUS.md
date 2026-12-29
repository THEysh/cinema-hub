# Cinema Hub 项目当前状态汇总

> 更新时间：2026-12-29  
> 当前版本：**`v2.10.10`**（GitHub：`THEysh/cinema-hub`，分支 `main`）

---

## 1. 项目定位与架构总览

**Cinema Hub（影视助手）** 是一套面向家庭宽带 / NAS 用户的轻量级私有影院与 M-Team（馒头）PT 自动化中枢，采用「**极简容器 + 宿主机 qBittorrent**」架构：

| 部署模式 | Compose 文件 | 包含容器 | 适用场景 |
| --- | --- | --- | --- |
| **标准全家桶（推荐）** | `docker-compose.yml` | `finder` + `jellyfin` + `streamer`（3 容器） | 新手一键部署，自带 Jellyfin 与内置转码流媒体服务 |
| **轻量接入模式** | `docker-compose.lite.yml` | `finder` + `streamer`（2 容器） | 已有现成 **Jellyfin** 或 **Emby** 的 NAS / 老用户 |

- **媒体服务器双支持**：通过统一适配层 `tools/media_server.py` 原生兼容 **Jellyfin** 与 **Emby**（自动探测识别或手动指定，前后端文案与 API 路径动态适配）。
- **下载器接入**：推荐宿主机安装 qBittorrent（Windows / Linux / NAS），通过 `host.docker.internal` 或局域网 IP 接入，支持自动端口探测、默认保存路径一键对齐与 qB 存量种子无痛导入（`tools/qb_importer.py`）。
- **后端模块化路由层（`tools/routes/`）**：11 个独立领域路由模块（`adult` / `brush` / `cards` / `catalog` / `library` / `notify` / `ops` / `search` / `stream` / `system` / `tier`）+ 独立底层客户端（`qb_client.py`、`mteam_api.py`、`tmdb_client.py`、`atomic_io.py`、`media_server.py`），并由 `test_routes_dispatch.py` 自动守护全量符号引用。
- **前端模块化架构（`web/src/`）**：React 19 + TypeScript + Vite + Tailwind CSS + TanStack Query + Radix UI；全路由与管理中心 5 大子 Tab 启用 `React.lazy` 按需拆包 + `ErrorBoundary` 陈旧 Chunk 自愈；数据层按领域拆分为 11 个 `web/src/lib/api/*.ts` 模块，全站剪贴板统一收敛至 `web/src/lib/clipboard.ts`。
- **Web 一键更新**：默认挂载 `/var/run/docker.sock`，支持多镜像源并发测速自动选源（`ghcr.io` / `ghcr.nju.edu.cn` / `ghcr.m.daocloud.io`）、实时速度进度条、随时取消更新与失败自动回滚。

---

## 2. 核心子系统现状

### 2.1 片源搜索、可扩展站点适配层与馒头分类库（`tools/pt_sites/`、`tools/mteam_catalog.py`）

- **全站搜索**：`pt_sites/`（`base.py` / `registry.py` / `http_client.py` / `mteam.py` / `nexusphp_base.py`）支持 M-Team 三入口自动容错与全局令牌桶限流；搜片页（`SearchPage.tsx` + `SearchFilterBar` / `SearchResultCard` / `SearchShowGroupCard`）支持 4K/1080P/HDR/DV/REMUX/60fps/免费/中字/只看未下筛选、剧集归组选集、4 态集号覆盖网格与一键凑齐目标集数。
- **馒头分类库（`MteamCatalogView.tsx` + SQLite 缓存）**：动态同步馒头官网两级分类树与「⭐ 我的收藏」，本地 SQLite 分页缓存 + 被动合流（刷流/追剧/搜索结果 5ms 本地首屏秒开）+ 视口懒识别（TMDB / JAV）+ 独立「↗ 馒头」外链按钮。

### 2.2 媒体入库、账本、保种锚点与三向删除（`tools/organizer.py`、`tools/file_vault.py`、`tools/resource_ledger.py`）

- **零空间硬链入库**：同盘秒级硬链接整理进 Jellyfin / Emby 媒体库，后台维护隐藏保种仓库 `.seed_vault` 改名永不掉种；支持用户在文件夹与 qBittorrent 内自由移动（`vault_user_moved` 尊重用户自定义路径不再强行拉回）。
- **片库与多端播放**：支持单集绿点进度矩阵、外挂字幕搜索下载（`subtitle_fetch.py`）、成人区影片墙与目录浏览（`jav_meta.py`）、三向联动删除；全平台外部播放器唤起（iOS / Android / 纯血鸿蒙 OpenHarmony 识别）+ **一键复制局域网原画直链**（自动替换 `localhost` 为局域网 IP、支持剧集点集复制与 iOS Safari / Radix Dialog 同步复制）。

### 2.3 原生边下边播（`StreamPage.tsx`、`tools/streamerlib/`、`tools/routes/stream_routes.py`）

- **与片库各司其职**：专注展示「正在下载」与「刷流临时已下完」两类未入库实时资源，并提供一键直达「片库」入口；
- **观影体验**：封面五态可播提示、一键开启/关闭 qB 顺序下载预热、内置 FFmpeg 实时 H.264 转码与内嵌字幕抽取、前后端全链路 L1/L2 内容分级隔离（`/stream/` 自动 302 跳转至 `/#/stream`）。

### 2.4 智能刷流引擎 & 刷时魔（`tools/brush.py`、`web/src/components/admin/Brush*.tsx`）

- **单层双模式**：**刷上传（追新热种）** vs **刷时魔（`50~500` 人免费老种甜蜜区，满盘自动停手养老不删种，对接站方真实每小时时魔）**。
- **全链路家宽与账号护栏**：
  - 免费期提前 5 分钟止损（`pause → reannounce → delete`，含魔力商城免费与 UTC+8 时区解析）；
  - 每日全机上传上限（无外框单行常驻条，24h 00:00 重置，达标压至 `1 KB/s` 保做种不掉时魔）；
  - 低分享率防封号保护线（默认 `0.30`，拦收费种、免费/刷流永久放行）；
  - 代理出口防风控保护（含可视化 `v2rayN` TUN 分流指南）、用户看片下行避让、qB 家宽参数一键体检优化；
  - M-Team 每日 `03:00` 自动网页登录保活（`tools/mteam_login.py`，支持 2FA/TOTP 与邮箱验证码兜底）。

### 2.5 馒头卡市（`tools/mteam_cards.py`、`MteamCardsSection.tsx`）

- 复用 `MTEAM_API_KEY` 免额外配置，支持按稀有度实时查价、盘口买卖、撤单、**一键卖卡 / 批量卖卡 / 挂单中一键降价**（支持「比同类别最低价少 X 魔力」并自动扣除站方 5% 手续费反推净价 `ask_to_net_price()`），配合 SWR 缓存与全局匀速节流防限流。

### 2.6 自动追剧、两级内容分级锁与消息通知推送

- **自动追剧（`tools/subscribe.py`）**：支持电影/剧集单季与全季自动追更、已播集上限防误抓、本地片库与 qB 三重去重。
- **6 位 PIN 码两级内容分级（`tools/tier_guard.py`、`TierProvider.tsx`）**：L1 纯净模式 ↔ L2 完整模式全链路硬隔离（API + 边下边播 + 分类库），支持系统设置内切换、`Alt+Shift+L` / 连点图标 5 次解锁，以及命令行/环境变量双渠道忘记 PIN 重置。
- **消息通知推送（`tools/notifier.py`、`NotifyGuideModal.tsx`）**：精简为 **Bark（iOS）** + **MeoW（鸿蒙 / 安卓）** 双通道，自动携带 Cinema Hub 应用图标，内置分步图文配置教程。

---

## 3. 版本演进里程碑

| 版本 | 核心变更 |
| --- | --- |
| `v2.2.x` ~ `v2.4.x` | 移除 Prowlarr/FlareSolverr；新增 `pt_sites/` 适配层与 Web 一键更新；上线馒头防删号保活、刷流上传稳态四大优化与订阅已播集上限加固 |
| `v2.5.x` | 上线「馒头卡市」（背包查价、一键/批量卖卡、盘口买卖、撤单与防限流节流）；刷流免费期提前 5 分钟防计费止损全面加固 |
| `v2.6.x` | 全面稳定性加固与暗色弹窗体系（`ConfirmDialog` / `ModalShell`）；CI 接入 `ruff`；Dockerfile 分层提速 + 更新多源并发测速与「取消更新」；刷流策略极简化与龟速占槽止损 |
| `v2.7.0` ~ `v2.7.19` | 刷流升级为「刷上传 / 刷时魔」单层双模式 + 站方真实时魔 + 每日上传上限 + 低分享率保号（`0.30`）；全仓统一品牌为「Cinema Hub · 影视助手」；新增「从 qB 导入存量资源」向导与可视化 M-Team / v2rayN 教程卡片 |
| `v2.7.20` ~ `v2.7.24` | 搜片页对齐规格标签筛选与指定集数一键凑齐；馒头卡市支持「比最低价少 X 魔力」一键卖卡与一键降价（含 5% 手续费精准反推）；全链路 SWR 秒开与前端 `React.lazy` 按需拆包 |
| `v2.8.0` ~ `v2.8.8` | 首轮核心解耦（`qb_client` / `mteam_api` / `tmdb_client` / `atomic_io` / `routes/`）；上线 **6 位 PIN 码两级内容分级锁（L1 ↔ L2）**；上线 **Bark (iOS) + MeoW (鸿蒙/安卓)** 双通道通知推送与图文教程；支持 qB 与文件夹双向自由移动（`vault_user_moved`） |
| `v2.9.0` ~ `v2.9.5` | 上线 **馒头分类库**（官网两级分类树 + 我的收藏 + SQLite 本地缓存 + 视口懒识别 TMDB/JAV + 被动合流 5ms 首屏）；边下边播升级为原生 React 页面并接入全链路 L1/L2 隔离与 `/stream/` 重定向；新增 6 位 PIN 码双渠道重置 |
| `v2.9.6` ~ `v2.9.11` | 边下边播聚焦未入库实时资源（五态可播徽标 + 一键顺序下载 + TMDB ±2 年防错配）；刷流顶部新增无外框单行每日上传上限条；全站手机（375px）与平板（768px）响应式深度适配；新增 Android 主流播放器与纯血鸿蒙 OpenHarmony 识别；馒头分类库独立「↗ 馒头」外链按钮 |
| `v2.10.0` ~ `v2.10.4` | 完整支持 **Emby + Jellyfin 双媒体服务器**（`tools/media_server.py` 自动识别 + 动态 UI）；新增 `ErrorBoundary` + `lazyWithRetry` 根治版本升级/久置切页白屏；新增片库与剧集 **一键复制局域网原画直链**（自动替换 `localhost` 为局域网 IP，修复 Radix Dialog 与 iOS Safari 同步复制） |
| `v2.10.5` ~ `v2.10.6` | 全链路 E2E 测试（16/16 PASS）并修复 JWT 过期隐藏每日上限条与 `tmdb_net` `KeyError`；**渐进式架构重构**：全站剪贴板收敛至 `lib/clipboard.ts`，`tools/server.py` 抽离 `library` / `search` / `adult` / `system` / `ops` 5 大路由模块（净瘦身 3,140 行，`do_GET` 降至 502 行）并新增 `srv.*` AST 守护单测；`web/src/lib/api.ts` 领域化拆分为 11 个模块（1,802 → 109 行）；拆解 `BrushSection.tsx` 与 `SearchPage.tsx` 两大超大前端页面 |

---

## 4. 质量保障与 CI/CD

- **自动化单测（147 项）**：`py -3.10 -m unittest discover -s tools/tests -p "test_*.py"` 全量通过，覆盖 `test_routes_dispatch.py`（含全部 11 个路由模块 `srv.*` AST 守护）、`test_media_server.py`、`test_mteam_catalog.py`、`test_tier_guard.py`、`test_notifier.py`、`test_http_smoke.py`、`test_subscribe.py`、`test_brush_engine.py`、`test_brush_free_guard.py`、`test_mteam_cards.py`、`test_settings_store.py`、`test_updater.py`、`test_pt_sites.py`、`test_disk_manager.py`、`test_resource_sync.py`、`test_file_vault.py`、`test_jav_meta.py`、`test_seedguard.py`、`test_tmdb_net.py`、`test_stream_split.py`。
- **CI 流水线（`.github/workflows/ci-release.yml`）**：每次 push `main` 或打 `v*` tag 自动执行 `ruff` 静态门禁、`py_compile`、全量单元测试、前端 `tsc -b && vite build` 以及多架构 Docker 镜像构建发布至 `ghcr.io/theysh/cinema-hub`。

---

## 5. 可选演进方向（Backlog）

1. **更多 PT 站点接入**：基于 `tools/pt_sites/nexusphp_base.py` 按需扩展其他主流 NexusPHP 站点适配器。
2. **后端核心模块进一步解耦（按需）**：后续有新需求触及对应区域时，可逐步将 `tools/server.py` 内的成人媒体辅助函数抽至 `tools/adult_media.py`，或按锁边界拆分 `tools/organizer.py` 的 TMDB / 媒体服务器同步子模块。
