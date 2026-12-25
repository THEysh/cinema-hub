"""馒头刷流引擎（只服务 M-Team，不碰影视入库）。

## 刷流的原理（决定了这里的每一条规则）

免费种只解决「下载量不计」，上传量来自**发布后涌入的下载者**。所以刷流的
本质是「抢首发窗口的做种位」：发布 1 小时内、做种个位数、等种上百人的种，
进去就是独家供给；晚 3 小时进场，做种数已经几十上百，只能分汤。

实测（2026-11-04，馒头免费种按发布时间倒序）：
    发布 1.3h / 1 个做种 / 455 人等 / 31.4GB   ← 最优
    发布 0.5h / 3 个做种 / 363 人等 / 42.9GB
    发布 1.6h / 216 个做种 / 313 人等          ← 已经饱和，进去等于白下
所以打分是 `新鲜度 × √(等种/做种) × 体积系数`，而不是「挑热门」。

## 三条硬边界（本文件存在的意义）

1. **落点 `{盘根}/brush`**，与 `media` / `downloads` / `temp_dl` **平级**。
   organizer 只扫 `downloads/<分类>` 和 `media/<kind>`，所以刷流种永远不会被
   当成待入库资源，也永远不会进 `_state["organized"]` —— 这样它既不占媒体库，
   也不会被「三向删除」当成用户删掉的条目去删种子。
   ★ 绝不能放 `downloads/brush`：downloads 根目录下任何未注册的子目录都会被
     `scan_once()` 当「无分类条目」逐条 `organize_entry()`，几十个刷流种会
     批量链进 media/other。

2. **只打 tag `brush`，不建 qB 分类**。qB 的分类树被 finder 当「下载目录映射」
   用（`cat_of_path` 反推 cat_key），塞一个 `brush` 进去会污染任务列表的分类判定。

3. **删除连带文件一起清，判据只认路径**：`save_path` / `content_path` 落在 brush
   根下就是刷流资源，`tag` 只当辅助。这个目录是刷流专用区，organizer 不扫、媒体库里
   也没有它的硬链接，「删种子留着文件」没有意义。真正保护影视资源的那道闸是
   「路径不在 brush 根下」。
   ★ `_on_brush_root()` 必须认「等于根」：qB 报的 `save_path` 就是 brush 根本身，
     只判 `startswith(root + "/")` 会永远不匹配（2026-11-04 九条孤儿种子的根因）。

## 免费期的账

家用 IP 在免费期内下载不计流量；免费期一结束，还在下的部分开始全额计。
所以「免费剩余 < 预计下完时间」的种，加了就是纯亏。这里用
`min_free_left_h` + 「到期仍未下完立即删」两道闸挡住。
"""
import json
import math
import os
import re
import shutil
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone

import organizer            # 只读用：DISKS / STATE_DIR

BRUSH_DIRNAME = "brush"
STATE_FILE = os.path.join(organizer.STATE_DIR, "brush.json")

# 馒头站方时间统一按东八区（UTC+8）解析，避免容器未配 TZ 时产生 8 小时偏差
_CN_TZ = timezone(timedelta(hours=8))
# 免费期提前止损缓冲（秒）：距免费结束不足 5 分钟仍未下完即立刻暂停止血 + 汇报结算 + 删除，
# 避开 60s 轮询滞后、时钟偏差与 Tracker 汇报窗口，确保刷流期间 0 计费下载量
FREE_STOP_BUFFER_SEC = 300.0

# 默认策略。改值走前端 POST /api/brush/config，落 brush.json，重启不丢。
DEFAULTS = {
    "enabled": False,          # 全自动开关，默认关：第一次部署不该自己动磁盘
    # ★ 刷流模式：
    #   "recycle" = 循环刷流模式（默认：上传 + 时魔统一引擎，按 recycle_goal 决定抢上传/均衡双修/专刷时魔）
    #   "archive" = 刷流并入库模式（下完自动按分区同盘零拷贝转正入库，qB 继续做种，绝不删已入库资源）
    "brush_mode": "recycle",
    # ★ 循环刷流收益目标（v2.7.0）：
    #   "upload"   = 抢上传（追首发新热种，24h/低上传换血）
    #   "balanced" = 均衡双修（上传 + 时魔，保留高时魔冷门种，淘汰双低种）
    #   "bonus"    = 专刷时魔（专捞高速免费老种，0 上传也长期保种，满盘后自动停手养老不删种）
    "recycle_goal": "balanced",
    "bonus_min_seeders": 50,   # 刷时魔目标：最小做种人数下限（避开慢速孤种，保证高速跑满宽带转做种）
    "bonus_max_seeders": 500,  # 刷时魔目标：最大做种人数上限（做种 >=15 人后单 GB 时魔几乎无衰减，50~500 人兼具高时魔与满速下载）
    "bonus_min_age_days": 7,   # 刷时魔目标：最小存活天数（老种时魔系数更高）
    "modes": ["normal", "adult"],   # 综合 + 成人（成人区免费种体积大、上限高）
    "size_min_gb": 5,          # 刷上传 & 刷时魔统一默认 5~100 GB（兼顾填满边角配额与下载效率）
    "size_max_gb": 100,
    # 成人区几乎全是合集，单种常在 100GB~1.3TB，用综合区的上限会把这一区全挡掉。
    # 单独放宽，实际能不能加还得过磁盘配额那一关。
    "size_max_adult_gb": 400,
    "max_active": 2,           # 同时下载并发数；家宽 2 并发稳速不抢磁盘 I/O，下完转做种不占名额
    # 自动加种的分数门槛：宁可让槽位空着，也不为了填满去加低分种。
    # 实测候选池里 0.2~0.6 分的那批（做种 60~280）加了基本刷不出东西，
    # 却要占 70~90GB 磁盘好几天。手动点「加入」不受这个门槛限制。
    "min_score": 1.0,
    "quota_ratio": 0.75,       # 每盘默认占「剩余空间」的 75%
    "quota_cap_gb": 0,         # 0 = 不额外封顶
    "min_free_after_gb": 25,   # 加种后盘里至少还要剩这么多，别把盘塞死
    # ★ 新下载默认存到哪块盘：auto = 按配额自动挑（老行为）；d1/d2... = 固定那块。
    #   2026-11-26 H: 盘坏了之后，用户要求「存储做到 I: 盘」，把这里设成 d2 即可，
    #   自动刷流和手动加种都会落到 /data/d2，不再往坏盘上写。
    "default_disk": "auto",
    "keep_hours": 24,          # 做种多久后删（家用 IP 没有盒子那套 3×体积限制）
    "min_leech": 20,           # 等种人数下限：没人要的种挂了也不产上传
    "max_seeders": 300,        # 做种人数上限：超过就是红海，抢不到
    "min_free_left_h": 3.0,    # 免费期至少还剩这么久才考虑
    "max_age_h": 12,           # 太老的免费种（别人早刷完了）不看
    "api_gap_sec": 180,        # 两次搜馒头的最小间隔：避开「請求過於頻繁」
    # ★ 死种判据（2026-11-06）：progress 一直 0、0 速、无可用分片的种是「断种」，
    #   不是「独家供给」。加入超过 dead_after_h 仍 0% 就判死删除；dead_grace_h
    #   是保护性宽限（刚发布的新种可能还没出源），宽限期内绝不判死。
    "dead_after_h": 6,         # 加入后 progress 仍 0 超过这个小时数 → 死种
    "dead_grace_h": 3,         # 加入后这个小时内绝不判死（避免误删刚发布新种）
    # 估下载速度用的兜底值（MB/s）；0 = 用实测。意义见 `_est_speed_mbps()`。
    "assume_dl_mbps": 0,
    "loop_sec": 60,            # 清理轮询
    "dl_limit_mbps": 0,        # 0 = 不限速
    # ★ 每日上传总量上限（GB，自然日 00:00 重置，0 = 不限）：
    #   按本机 qB 全机当日上传增量统计；达到后自动将 qB 全局上传限速压至 1 KB/s
    #   （保持全部种子正常做种不掉时魔），次日 00:00 或调高/清零上限后自动恢复原限速。
    "daily_upload_limit_gb": 0,
    # ★ 馒头低分享率防封号保护线（默认 0.30，0 = 关闭）：
    #   站内真实分享率低于该值时，禁止下载 M-Team 收费（非 Free）资源（含手动下载与订阅自动追更），
    #   免费种与刷流引擎永久放行（用于涨上传/时魔救号）。
    "min_share_ratio": 0.3,
    # ★ 代理出口保护：探测 tracker.m-team.cc/cdn-cgi/trace（纯 CF 边缘，0 消耗馒头额度）。
    #   若开着 v2rayN TUN 且未给馒头配直连分流，loc 会变成 JP/US 等代理地区 →
    #   自动暂停未下完刷流任务并拦截补种，防白刷不计上传/共享 IP 风控；恢复直连自动继续。
    "proxy_guard": True,
    "expect_loc": "CN",        # 期望直连国家码（海外原生用户可将 proxy_guard 设为 False）
    # ★ 刷流上传优先调度：队列置顶 + 上行高峰期自动让路（平时全员不限速，拥堵时保障刷流种吃满上行）
    "upload_prio_enabled": True,
    "upload_cap_mbps": 0,      # 家宽上行参考值（Mbps）；0 = 按历史实测峰值自动估算（下限 30 Mbps）
    # ★ 用户下载优先 · 刷流下行自动避让：检测到普通影片下载时，置顶用户任务 + 刷流下载限速 1 MB/s + 暂缓拉新
    "dl_yield_enabled": True,
    "dl_yield_mbps": 1.0,      # 避让期间刷流种下载软上限（MB/s，默认 1 MB/s，不断连且不影响已做种上传）
    # ★ 上传稳态优化三大开关（v2.4.0）：
    "auto_reannounce": True,   # 模块 A：新刷流种加入 90s 后若 Peer 过少，自动执行单次安全补汇报（每颗种最多 1 次）
    "up_protect_dl": True,     # 模块 B：保上传下行自适应让路（总上传高负载时抑制刷流下载防机械盘卡顿与 ACK 拥塞）
    "fast_evict_stale": True,  # 模块 C：循环模式下无 Peer 提前换血 + 下载中红海止损（并入库模式绝不触发）
}

_lock = threading.RLock()   # RLock：读侧也要加锁（见 _disk_state），
                            # 免得「锁内再取一次锁」把扫描线程锁死
_started = False
_cfg = dict(DEFAULTS)
_QB_DOWN_MSG = "qB 没响应，这一轮什么都没做（不动记录、不删文件）"

_HASH40 = re.compile(r"^[0-9a-f]{40}$")


def _num_or(v, dflt=0.0):
    """把任何东西变成**有限**数字（NaN/inf/字符串/None 都归 dflt）。

    ★ 2026-11-20（第二十二轮）：state 里的 items 可能是手写/旧版本/中断写入留下的
      畸形条目（`size: "很大"`、`added: "昨天"`），`status()` 原来直接 `int(...)`
      就 ValueError → `/api/brush/status` 500 → 刷流卡整块空白。
    """
    try:
        x = float(v)
    except (TypeError, ValueError):
        return dflt
    if x != x or x in (float("inf"), float("-inf")):
        return dflt
    return x


def _norm_item(key, it):
    """把一条刷流记录规整成「我们敢用」的形状；认不出就返回 None（丢弃）。

    必须丢弃的只有两种：不是对象、hash 认不出。其余字段一律就地夹正，
    因为把这些条目扔掉等于「忘了这颗种子在刷流」—— 脱管也不该悄悄发生。
    """
    if not isinstance(it, dict):
        return None
    h = it.get("hash")
    h = (h.strip().lower() if isinstance(h, str) else "") or str(key or "").strip().lower()
    if not _HASH40.match(h):
        return None
    out = dict(it)
    out["hash"] = h
    out["added"] = _num_or(it.get("added"), 0.0)
    out["size"] = int(_num_or(it.get("size"), 0))
    for k in ("name", "tag", "mode", "hold", "free_end", "cat_path", "cat_key"):
        if k in out and not isinstance(out.get(k), (str, int, float, type(None))):
            out[k] = ""
    return out

_DAILY_UL_CAP_BPS = 1024       # 达每日上传上限后将 qB 全局上传压至 1 KB/s（保活做种不掉时魔）
_DAILY_UL_SAVE_TS = 0.0
_BONUS_BAN_SEC = 7 * 86400     # 刷时魔下载期 0 速/断源淘汰后的冷却黑名单时长（7 天）

_state = {
    "items": {},        # hash -> {tid,name,size,save_path,added,free_end,mode}
    "log": [],          # 最近 60 条事件
    "last_api": 0.0,    # 上次搜馒头的时间
    "last_round": 0.0,
    "error": "",
    "stats": {"added": 0, "deleted": 0, "uploaded": 0},
    "daily_ul": {
        "day": "",
        "today_bytes": 0,
        "last_alltime_ul": -1,
        "capped": False,
        "prev_up_limit": 0,
        "capped_at": 0,
    },
    "bonus_ban": {},    # "tid:<id>" / "h:<hash>" -> expire_ts
}

# 由 server.configure() 注入，避免循环 import
_qb = None           # QB 客户端（需要 .call / .add_brush_file / .delete_hashes）
_search = None       # (mode, page, size) -> rows
_torrent = None      # (tid) -> {raw, info_hash, name}
_throttle = None     # () -> (剩余秒数, 连续命中档位)；馒头限速状态
_detail = None       # (tid) -> torrent detail dict（手动加种不在候选池时实查免费状态与截止时间）


def configure(qb, search, torrent, throttle=None, detail=None):
    """注入外部依赖。server.py 在 main() 里调一次。

    `throttle` 让刷流页能把「馒头在限流」和「真的出错」分开显示 ——
    限流是等一会儿就好的事，不该吓成红字错误。
    `detail` 用于手动加种不在候选池缓存时，实查馒头详情获取真实免费状态与截止时间。
    """
    global _qb, _search, _torrent, _throttle, _detail
    _qb, _search, _torrent, _throttle, _detail = qb, search, torrent, throttle, detail


# ---------------------------------------------------------------- 持久化
def _atomic_json(path, obj):
    import atomic_io
    try:
        atomic_io.atomic_write_json(path, obj, indent=1)
    except Exception as exc:      # noqa: BLE001
        print(f"[brush] 写状态失败：{type(exc).__name__}: {exc}", flush=True)


QUOTA_FLOOR = 0.05      # 低于这个比例，一颗常见的免费种都放不下（见 _load）


def _load():
    global _cfg, _state
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return
    # ★ 2026-11-20 实测：brush.json 里只要是一段「合法 JSON 但不是对象」的内容
    #   （`null` / `1.5` / `"hi"` / `[1,2]` / `true`），下面 `data.get(...)` 就抛
    #   AttributeError；而 `start()`（服务启动时会调）第一件事就是 `_load()`，于是
    #   **整个影视助手起不来**。一份写坏的状态文件不该让服务开不了机。
    if not isinstance(data, dict):
        print("[brush] 状态文件形状不对（%s），按「没配置过」处理"
              % type(data).__name__, flush=True)
        return
    cfg = data.get("config")
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            if k not in DEFAULTS:
                continue
            dv = DEFAULTS[k]
            # 只做形状校验，不做区间夹取：加载时不该悄悄改用户的策略再回写文件。
            # 类型对不上就整条丢掉（宁可用默认值，也不要让 `max_active="abc"` 进来，
            # 那会在主循环里 `>= "abc"` 抛 TypeError，把刷流整个卡死）。
            if isinstance(dv, bool):
                ok = isinstance(v, bool)
            elif isinstance(dv, int):
                ok = isinstance(v, int) and not isinstance(v, bool)
            elif isinstance(dv, float):
                ok = isinstance(v, (int, float)) and not isinstance(v, bool)
            elif isinstance(dv, list):
                # 分区名要过滤：写坏的 modes 里混进 'zzz' 会让每轮都去查一个不存在的
                # 分区（站方直接报错，候选池永远空着）。
                v = [str(x) for x in v if str(x) in ("normal", "adult")]
                ok = bool(v)
            else:
                ok = isinstance(v, str)
                if ok and k == "brush_mode":
                    ok = v in ("recycle", "archive")
            if ok:
                _cfg[k] = v
        # 兼容升级：旧配置没有 bonus_min_seeders 且 bonus_max_seeders 停留在老默认值 15 时，
        # 自动放宽到当前默认上限，避免与新下限冲突
        if "bonus_min_seeders" not in cfg and int(_cfg.get("bonus_max_seeders") or 0) <= 15:
            _cfg["bonus_max_seeders"] = DEFAULTS["bonus_max_seeders"]
        if int(_cfg.get("bonus_max_seeders") or 500) < int(_cfg.get("bonus_min_seeders") or 50):
            _cfg["bonus_max_seeders"] = int(_cfg.get("bonus_min_seeders") or 50)
    # ★ 配额比例的「历史默认值」太紧：0.02 在 2.5 TB 的盘上只有 ~46 GB，
    #   而馒头当天的免费种基本都在 50~76 GB —— 于是引擎每轮都跳过，界面上只有
    #   「活跃 0」。低于下界直接抬到本文件里的 DEFAULTS，并明确打印一次。
    try:
        qr = float(_cfg.get("quota_ratio") or 0)
        if 0 < qr < QUOTA_FLOOR:
            _cfg["quota_ratio"] = DEFAULTS["quota_ratio"]
            print("[brush] 配额占比 %.0f%% 太紧（一颗常见免费种都放不下），"
                  "已放宽到 %.0f%%；想更保守可以在页面上调回去"
                  % (qr * 100, DEFAULTS["quota_ratio"] * 100), flush=True)
            _save()
    except (TypeError, ValueError):
        _cfg["quota_ratio"] = DEFAULTS["quota_ratio"]
    items = data.get("items")
    if isinstance(items, dict):
        clean = {}
        for k2, v2 in items.items():
            norm = _norm_item(k2, v2)
            if norm:
                clean[norm["hash"]] = norm
        if len(clean) != len(items):
            print("[brush] 状态里有 %d 条记录形状不对，已规整/丢弃"
                  % (len(items) - len(clean)), flush=True)
        _state["items"] = clean
    st = data.get("stats")
    if isinstance(st, dict):
        _state["stats"].update({k3: v for k3, v in st.items()
                                if k3 in _state["stats"] and isinstance(v, int)})
    du = data.get("daily_ul")
    if isinstance(du, dict):
        cur_du = _state["daily_ul"]
        if isinstance(du.get("day"), str):
            cur_du["day"] = du["day"]
        if isinstance(du.get("today_bytes"), (int, float)) and not isinstance(du.get("today_bytes"), bool):
            cur_du["today_bytes"] = max(0, int(du["today_bytes"]))
        if isinstance(du.get("last_alltime_ul"), (int, float)) and not isinstance(du.get("last_alltime_ul"), bool):
            cur_du["last_alltime_ul"] = int(du["last_alltime_ul"])
        if isinstance(du.get("capped"), bool):
            cur_du["capped"] = du["capped"]
        if isinstance(du.get("prev_up_limit"), (int, float)) and not isinstance(du.get("prev_up_limit"), bool):
            cur_du["prev_up_limit"] = max(0, int(du["prev_up_limit"]))
        if isinstance(du.get("capped_at"), (int, float)) and not isinstance(du.get("capped_at"), bool):
            cur_du["capped_at"] = max(0, int(du["capped_at"]))
    bb = data.get("bonus_ban")
    if isinstance(bb, dict):
        now_t = time.time()
        clean_bb = {}
        for bk, bv in bb.items():
            if isinstance(bk, str) and isinstance(bv, (int, float)) and not isinstance(bv, bool) and float(bv) > now_t:
                clean_bb[bk] = float(bv)
        _state["bonus_ban"] = clean_bb


def _bonus_ban_slot():
    bb = _state.get("bonus_ban")
    if not isinstance(bb, dict):
        bb = {}
        _state["bonus_ban"] = bb
    return bb


def _ban_bonus_item(tid="", h="", now=None, ttl=_BONUS_BAN_SEC):
    """将刷时魔下载期 0 速/断源淘汰的种子记入冷却黑名单（默认 7 天），避免反复拉回。"""
    now_t = time.time() if now is None else float(now)
    exp = now_t + float(ttl)
    tid_s = str(tid or "").strip()
    h_s = str(h or "").strip().lower()
    with _lock:
        bb = _bonus_ban_slot()
        # 顺手清理过期项
        for k in [k for k, v in bb.items() if float(v or 0) <= now_t]:
            bb.pop(k, None)
        if tid_s:
            bb["tid:" + tid_s] = exp
        if h_s:
            bb["h:" + h_s] = exp
        if len(bb) > 500:
            # 保留最新过期的 500 条
            keep = sorted(bb.items(), key=lambda kv: -float(kv[1] or 0))[:500]
            bb.clear()
            bb.update(keep)


def _is_bonus_banned(tid="", h="", now=None):
    now_t = time.time() if now is None else float(now)
    tid_s = str(tid or "").strip()
    h_s = str(h or "").strip().lower()
    with _lock:
        bb = _bonus_ban_slot()
        if tid_s and float(bb.get("tid:" + tid_s) or 0) > now_t:
            return True
        if h_s and float(bb.get("h:" + h_s) or 0) > now_t:
            return True
    return False


def _daily_ul_slot():
    du = _state.get("daily_ul")
    if not isinstance(du, dict):
        du = {
            "day": "",
            "today_bytes": 0,
            "last_alltime_ul": -1,
            "capped": False,
            "prev_up_limit": 0,
            "capped_at": 0,
        }
        _state["daily_ul"] = du
    return du


def _save():
    with _lock:
        snap = {"config": dict(_cfg), "items": dict(_state["items"]),
                "stats": dict(_state["stats"]),
                "daily_ul": dict(_daily_ul_slot()),
                "bonus_ban": dict(_bonus_ban_slot())}
    _atomic_json(STATE_FILE, snap)


def _log(msg):
    line = "%s %s" % (time.strftime("%m-%d %H:%M:%S"), msg)
    _state["log"].append(line)
    if len(_state["log"]) > 60:
        del _state["log"][:len(_state["log"]) - 60]
    print("[brush] " + msg, flush=True)


# ---------------------------------------------------------------- 目录与配额
def disk_brush_root(disk):
    """刷流根：与 media / downloads / temp_dl 平级，永不进 organizer 的扫描范围。"""
    return os.path.join(disk["root"], BRUSH_DIRNAME)


def _free_bytes(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def _disk_state(progress=None):
    """每块盘的刷流配额与已占用。空盘/掉线盘自然算出 0 配额。

    `progress` 传 {hash: 0~1} 就复用调用方已经拿到的 qB 数据，不传则自己拉一次。

    ★ 已占用不能直接累加 `size`：qB 开了预分配，**一旦开始下载就占满整个文件**，
      但完全没开始（progress=0）的种一个字节都不占。实测 d2 配额显示 256G 里
      130.8G 是一个 0% 空壳，虚高的配额会让自动加种以为盘满了、直接停摆。
    """
    if progress is None:
        progress = {}
        alive, ok = _qb_brush_map()
        if ok:
            for h, r in alive.items():
                try:
                    progress[h] = float(r.get("progress") or 0)
                except (TypeError, ValueError):
                    progress[h] = 0.0
    out = []
    for d in organizer.DISKS:
        root = disk_brush_root(d)
        try:
            os.makedirs(root, exist_ok=True)
        except OSError:
            continue
        free = _free_bytes(root)
        if free <= 0:
            continue
        used = 0
        # ★ 加锁拍快照：/api/brush/status 每 5 秒从 HTTP 线程调到这里，而
        #   刷流线程同时在 add/clean 里增删 items —— 直接迭代实时 dict 会抛
        #   RuntimeError: dictionary changed size during iteration，
        #   上层一吞就变成「面板偶发 500 / 候选偶发 502」。
        with _lock:
            snap = list(_state["items"].items())
        for h, it in snap:
            if not isinstance(it, dict):        # 第二十二轮：畸形条目跳过
                continue
            sp = _norm_p(it.get("save_path"))
            dr = _norm_p(it.get("dir"))
            rn = _norm_p(root)
            if sp == rn or sp.startswith(rn + "/") or dr == rn or dr.startswith(rn + "/"):
                p = progress.get(h)
                # 没有 qB 信息（种子已不在）时按满额算，宁可少加也不要把盘塞死
                if p is None or p > 0:
                    used += int(it.get("size") or 0)
        # ★ 基准空间必须把刷流自身已占用的 used 加回（free + used），
        #   否则刷流越下越大、free 越小、quota 反而跟着缩水，刚下完就被立刻自删。
        quota = int((free + used) * float(_cfg["quota_ratio"]))
        cap = int(float(_cfg["quota_cap_gb"]) * 1024 ** 3)
        if cap > 0:
            quota = min(quota, cap)
        out.append({"id": d["id"], "root": d["root"], "dir": root,
                    "free": free, "quota": quota, "used": used})
    return out


def _room_bytes():
    """每块盘「还能放多久」的最大值（字节）；盘读不到返回 None。

    口径：`min(配额剩余, 实际剩余 - 保留量)`，两块盘取最大 —— 与 `_pick_disk` 一致。
    """
    try:
        keep = int(float(_cfg["min_free_after_gb"]) * 1024 ** 3)
        return max([min(ds["quota"] - ds["used"], ds["free"] - keep)
                    for ds in _disk_state()] or [0])
    except Exception:            # noqa: BLE001
        return None


def _gb(n):
    """字节 → 「12.3 GB」这种人话。"""
    try:
        x = float(n or 0)
    except (TypeError, ValueError):
        x = 0.0
    if x >= 1024 ** 4:
        return "%.2f TB" % (x / 1024 ** 4)
    if x >= 1024 ** 3:
        return "%.1f GB" % (x / 1024 ** 3)
    return "%.0f MB" % (x / 1024 ** 2)


def disk_choices():
    """「下载到哪块盘」的选项表：界面下拉框和 GET /api/disks 共用。

    比 `_disk_state()` 多三样：给人看的 label、四舍五入的 free_gb、
    以及「现在默认是哪块」。掉线的盘也会列出来（online=False），
    这样用户能看见「盘不在了」，而不是从下拉框里神秘消失。
    """
    try:
        states = {ds["id"]: ds for ds in _disk_state()}
    except Exception:            # noqa: BLE001
        states = {}
    dflt = str(_cfg.get("default_disk") or "auto")
    out = []
    for d in organizer.DISKS:
        ds = states.get(d["id"]) or {}
        free = int(ds.get("free") or 0)
        writable = organizer._is_disk_writable(d["id"]) if hasattr(organizer, "_is_disk_writable") else True
        out.append({
            "id": d["id"], "label": d.get("label") or d["id"], "root": d["root"],
            "dir": ds.get("dir") or disk_brush_root(d),
            "free": free, "free_gb": round(free / 1024 ** 3, 1),
            "quota": int(ds.get("quota") or 0), "used": int(ds.get("used") or 0),
            "online": free > 0, "is_default": dflt == d["id"],
            "writable": writable, "mode": "rw" if writable else "ro",
        })
    return {"disks": out, "default": dflt}


def _choose_target(size, disk=None):
    """这颗种下到哪块盘。返回 (ds, dir, err)。

    用户明确指定了盘 → 就按那块盘算配额（不满意就报错，别偷偷换盘 ——
    「我明明选了 I 盘，怎么落到 H 盘上了」是不可接受的）；
    没指定 / auto → 老行为：按配额自动挑富余最多的那块。
    """
    want = str(disk or _cfg.get("default_disk") or "auto").strip().lower()
    try:
        states = _disk_state()
    except Exception as exc:            # noqa: BLE001
        return None, "", "盘状态读不出来：%s: %s" % (type(exc).__name__, exc)
    if want in ("", "auto"):
        pick = _pick_disk(size)
        if not pick:
            room = _room_bytes()
            if room is not None and size:
                return None, "", (
                    "磁盘配额不足：这颗需要 %s，当前剩余刷流配额 %s"
                    "（可在策略里调大配额占比，或先放弃旧种）"
                    % (_gb(size), _gb(max(0, room)))
                )
            return None, "", ("磁盘配额不足（可调大占比或先删旧的；"
                              "也可以在「保存到」里指定盘）")
        return pick["ds"], pick["ds"]["dir"], ""
    if hasattr(organizer, "_is_disk_writable") and not organizer._is_disk_writable(want):
        return None, "", "%s 已设为只读（停止写入），请先恢复写入或选择其他盘" % want
    keep = int(float(_cfg["min_free_after_gb"]) * 1024 ** 3)
    for ds in states:
        if ds["id"] != want:
            continue
        left = ds["quota"] - ds["used"]
        if size and left < size:
            return None, "", ("%s 的刷流配额不够：这颗 %s，配额只剩 %s"
                              "（可调大配额占比，或先删几个旧种）"
                              % (want, _gb(size), _gb(max(left, 0))))
        if size and ds["free"] - size < keep:
            return None, "", ("%s 实际只剩 %s，下完这颗 %s 之后不到保留量 %s"
                              % (want, _gb(ds["free"]), _gb(size), _gb(keep)))
        return ds, ds["dir"], ""
    ids = ", ".join(x["id"] for x in states) or "无"
    return None, "", "指定的盘 %s 不可用（当前可用：%s）" % (want, ids)


def _pick_disk(size):
    """挑一块盘：可写、配额还有富余、且加完不至于挤爆。富余最多的优先。"""
    best = None
    for ds in _disk_state():
        if hasattr(organizer, "_is_disk_writable") and not organizer._is_disk_writable(ds["id"]):
            continue
        left = ds["quota"] - ds["used"]
        keep = int(float(_cfg["min_free_after_gb"]) * 1024 ** 3)
        if left < size or ds["free"] - size < keep:
            continue
        if not best or left > best["left"]:
            best = {"ds": ds, "left": left}
    return best


# ---------------------------------------------------------------- 候选与打分
def _now_cn():
    """当前东八区（UTC+8）时间，彻底隔离宿主机/容器 TZ 差异。"""
    return datetime.now(_CN_TZ)


def _parse_dt(s):
    """把馒头时间字符串（东八区）或 Unix 时间戳解析为带 UTC+8 时区的 datetime。"""
    if s is None or isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        ts = float(s)
        if ts > 1e12:
            ts /= 1000.0
        if ts > 0:
            try:
                return datetime.fromtimestamp(ts, tz=_CN_TZ)
            except (OSError, OverflowError, ValueError):
                return None
        return None
    s = str(s).replace("/", "-").strip()
    if not s:
        return None
    if s.isdigit():
        ts = float(s)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=_CN_TZ)
        except (OSError, OverflowError, ValueError):
            return None
    # 兼容 ISO 8601 带 Z / +08:00 / -05:00 后缀或小数秒
    try:
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        if "T" in iso or "+" in iso[10:] or "-" in iso[10:]:
            dt = datetime.fromisoformat(iso)
            return dt.astimezone(_CN_TZ) if dt.tzinfo else dt.replace(tzinfo=_CN_TZ)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=_CN_TZ)
        except ValueError:
            continue
    return None


def _extract_free_info(row, now_ts=None):
    """统一提取馒头种子的真实免费状态与精确截止时间戳（Unix 秒）。

    同时检查三个官方免费来源，避免漏读魔力商城单种免费（mallSingleFree）或
    促销规则（promotionRule）的截止时间导致 free_end=None 永不刹停：
      1. status.discount / status.discountEndTime
      2. status.promotionRule.discount / endDate / endTime
      3. status.mallSingleFree（status == ONGOING / endDate）
    """
    now_ts = time.time() if now_ts is None else float(now_ts)
    st = (row.get("status") if isinstance(row, dict) else None) or {}
    if not isinstance(st, dict):
        st = {}
    promo = st.get("promotionRule") if isinstance(st.get("promotionRule"), dict) else {}
    msf = st.get("mallSingleFree") if isinstance(st.get("mallSingleFree"), dict) else {}

    base_disc = str(st.get("discount") or "").strip().upper()
    promo_disc = str(promo.get("discount") or "").strip().upper()
    discount = promo_disc or base_disc

    end_candidates = []
    has_permanent_free = False

    def _collect(disc_str, raw_end):
        nonlocal has_permanent_free
        if "FREE" not in disc_str:
            return False
        has_raw = raw_end is not None and str(raw_end).strip() != ""
        dt = _parse_dt(raw_end)
        if dt is not None:
            ts = dt.timestamp()
            if ts > now_ts:
                end_candidates.append(ts)
                return True
            return False
        if has_raw:
            # Fail-Closed：有非空截止时间字段但解析失败，绝不能误判为永久免费
            return False
        # 明确无截止时间（全站永久/官方永久免费）
        has_permanent_free = True
        return True

    free_hit = False
    if _collect(base_disc, st.get("discountEndTime")):
        free_hit = True
    if promo_disc and _collect(promo_disc, promo.get("endDate") or promo.get("endTime")):
        free_hit = True

    if str(msf.get("status") or "").strip().upper() == "ONGOING":
        msf_dt = _parse_dt(msf.get("endDate") or msf.get("endTime"))
        if msf_dt is not None:
            msf_ts = msf_dt.timestamp()
            if msf_ts > now_ts:
                end_candidates.append(msf_ts)
                free_hit = True
                if "FREE" not in discount:
                    discount = "FREE"
        else:
            # 魔力商城标注 ONGOING 但无有效时间：保守给 1 小时兜底，绝不当永久免费
            end_candidates.append(now_ts + 3600.0)
            free_hit = True
            if "FREE" not in discount:
                discount = "FREE"

    if not free_hit:
        return {"is_free": False, "discount": discount or "NORMAL", "free_end": None}
    if has_permanent_free and not end_candidates:
        return {"is_free": True, "discount": discount or "FREE", "free_end": None}
    return {
        "is_free": True,
        "discount": discount or "FREE",
        "free_end": max(end_candidates) if end_candidates else None,
    }


def _est_speed_mbps():
    """估这颗种大概能跑多快（MB/s），用来判断「免费期内下得完吗」。

    ★ 这一条是实测逼出来的：2026-11-04 实测家宽下行对冷门新种只有 0.8MB/s，
      而候选池里一颗 43GB 的种免费只剩 5.4 小时 —— 按 0.8MB/s 要下 15 小时，
      加进去必然「免费期结束还没下完」，到点被删，白烧 43GB 下载量和磁盘。
      打分只看「等种/做种」会漏掉这一层，所以必须有速度维度。

    取值顺序：配置 assume_dl_mbps > 正在刷的种的实测速度 > 全局下载速度 > 5MB/s。
    实测值来自 qB 自己的 dlspeed，不需要额外探测。
    """
    if float(_cfg.get("assume_dl_mbps") or 0) > 0:
        return float(_cfg["assume_dl_mbps"])
    # 用**峰值**而不是瞬时值：瞬时速度随时在抖，某颗慢种不该把全站的估算拖死。
    # 再给一个 3MB/s 的保守下限：这一项只用来「粗筛」，真正兜底的是
    # 「免费期结束仍未下完 → 立刻删」。下限压到实测的 1MB/s 会让候选池直接归零
    # （实测发生过），等于把这个功能关掉；下限放到 5MB/s 又会放过明显下不完的种。
    best = 0.0
    with _lock:                     # 同 _disk_state：HTTP 线程会调到这里
        snap = list(_state["items"].values())
    for it in snap:
        try:
            best = max(best, float(it.get("dl_peak") or it.get("dl_mbps") or 0))
        except (TypeError, ValueError):
            continue
    return max(3.0, best)


_BRUSH_MT_CATS = {
    "401": ("movies", "电影", "movie"),
    "419": ("movies", "电影", "movie"),
    "420": ("movies", "电影", "movie"),
    "421": ("movies", "电影", "movie"),
    "439": ("movies", "电影", "movie"),
    "402": ("tv", "剧集", "tv"),
    "403": ("tv", "综艺", "tv"),
    "435": ("tv", "剧集", "tv"),
    "438": ("tv", "剧集", "tv"),
    "404": ("tv", "纪录片", "tv"),
    "405": ("tv", "动漫", "anime"),
    "406": ("music", "音乐", "music"),
    "434": ("music", "无损音乐", "music"),
    "410": ("books", "电子书", "other"),
}
_BRUSH_ADULT_SUBLABELS = {
    "410": "有码", "424": "有码", "431": "有码", "437": "有码",
    "429": "无码", "430": "无码", "432": "无码", "426": "无码",
    "436": "0Day", "425": "写真影集", "433": "写真图集",
    "411": "H-游戏", "412": "H-动漫", "413": "H-漫画", "440": "Gay",
}
_BRUSH_STD_RES = {"1": "1080p", "2": "1080p", "3": "720p", "5": "sd", "6": "2160p"}
_BRUSH_ZH_RE = re.compile(
    r"简繁|繁简|双语|雙語|中字|中文字幕|国语中字|中英字幕|简中|繁中|简体|繁体|簡體|繁體"
    r"|(?<![0-9A-Za-z])(?:CHS|CHT|GB|BIG5|SC|TC)(?![0-9A-Za-z])",
    re.I,
)
_BRUSH_2160_RE = re.compile(r"(?<![0-9A-Za-z])(?:2160p|4K|UHD)(?![0-9A-Za-z])", re.I)
_BRUSH_1080_RE = re.compile(r"(?<![0-9A-Za-z])(?:1080[pi]|FHD)(?![0-9A-Za-z])", re.I)
_BRUSH_720_RE = re.compile(r"(?<![0-9A-Za-z])720p(?![0-9A-Za-z])", re.I)


def _row_meta_tags(row):
    """从馒头原始行零成本提取分类、成人有码/无码、中字、官方标签与分辨率（供淘片展示）。"""
    mode = str(row.get("_mode") or "normal").lower()
    adult = (mode == "adult")
    cid = str(row.get("category") or "")
    name = str(row.get("name") or "").strip()
    small = str(row.get("smallDescr") or row.get("small_descr") or "").strip()
    if adult:
        cat_key, cat_label, kind = "adult", "成人", "adult"
        adult_tag = _BRUSH_ADULT_SUBLABELS.get(cid, "")
        try:
            leaf = organizer.classify_adult_leaf(name, adult_tag or cat_label)
            cat_path = f"adult/{leaf}" if leaf else "adult"
        except Exception:      # noqa: BLE001
            cat_path = "adult"
    else:
        cat_key, cat_label, kind = _BRUSH_MT_CATS.get(cid, ("other", "其他", "other"))
        adult_tag = ""
        cat_path = cat_key

    labs = [str(x).strip() for x in (row.get("labelsNew") or []) if str(x).strip()]
    sub_official = ("中字" in labs or "中文字幕" in labs or bool(row.get("hasChineseSubtitle")))
    sub_kw = bool(_BRUSH_ZH_RE.search(f"{name} {small}"))
    if sub_official:
        sub_zh, sub_label = "zh", "中字（站内标）"
    elif sub_kw:
        sub_zh, sub_label = "zh", "中字"
    else:
        sub_zh, sub_label = "", ""
    extra_labels = [lb for lb in labs if lb not in ("中字", "中文字幕")]

    std = str(row.get("standard") or "").strip()
    res = _BRUSH_STD_RES.get(std, "")
    if not res:
        comb = f"{name} {small}"
        if _BRUSH_2160_RE.search(comb):
            res = "2160p"
        elif _BRUSH_1080_RE.search(comb):
            res = "1080p"
        elif _BRUSH_720_RE.search(comb):
            res = "720p"

    return {
        "cat_key": cat_key,
        "cat_label": cat_label,
        "cat_path": cat_path,
        "kind": kind,
        "adult_tag": adult_tag,
        "sub_zh": sub_zh,
        "sub_label": sub_label,
        "labels": extra_labels,
        "res": res,
    }


def _recycle_goal():
    """返回循环刷流的收益目标：'upload' | 'balanced' | 'bonus'。并入库模式固定返回 'upload'。"""
    if _is_archive_mode():
        return "upload"
    g = str(_cfg.get("recycle_goal") or "balanced").strip().lower()
    return g if g in ("upload", "balanced", "bonus") else "balanced"


def _calc_bonus_metrics(size_gb, age_days, seeders):
    """按 M-Team / NexusPHP 经典 A 值公式估算单种时魔贡献与每 GB 时魔效率。
    返回 (bonus_a, bonus_per_gb)。
    """
    sg = max(0.1, float(size_gb or 0.0))
    ad = max(0.0, float(age_days or 0.0))
    ns = max(1, int(seeders or 1))
    # T0=49 天（7 周），N0=7 人：存活越久、做种越少，单 GB 时魔产出越高
    age_factor = 1.0 - math.pow(10.0, -ad / 49.0)
    # 刚发布 0 天给保底 0.05，避免全 0
    age_factor = max(0.05, age_factor)
    seeder_factor = 1.0 + math.sqrt(2.0) * math.pow(10.0, -(ns - 1) / 6.0)
    bonus_a = age_factor * sg * seeder_factor
    bonus_per_gb = bonus_a / max(0.5, sg)
    return round(bonus_a, 2), round(bonus_per_gb, 3)


def _est_hourly_bonus(total_a):
    """按 M-Team / NexusPHP 官方曲线将全机总 A 值换算为预计每小时魔力值。"""
    a = max(0.0, float(total_a or 0.0))
    if a <= 0:
        return 0.0
    # 经典 NexusPHP 公式 B = B0 * (2/pi) * arctan(A / L)，M-Team 常见口径 B0≈120, L≈300
    return round(120.0 * (2.0 / math.pi) * math.atan(a / 300.0), 1)


def _item_bonus_metrics(it, info, now):
    """估算当前在持种子的实时 (bonus_a, bonus_per_gb, age_days, seeders)。"""
    sz_b = int(_num_or((info or {}).get("size") or (it or {}).get("size"), 0))
    size_gb = sz_b / (1024.0 ** 3) if sz_b > 0 else 1.0
    created_ts = float((it or {}).get("created_ts") or 0)
    if created_ts > 0:
        age_days = max(0.0, (now - created_ts) / 86400.0)
    else:
        added = float((it or {}).get("added") or now)
        seeding_s = float((info or {}).get("seeding_time") or 0)
        age_days = max((now - added) / 86400.0, seeding_s / 86400.0)
    seeders = int((info or {}).get("num_complete") or (info or {}).get("num_seeds") or (it or {}).get("seeders") or 1)
    if seeders < 1:
        seeders = 1
    ba, bpg = _calc_bonus_metrics(size_gb, age_days, seeders)
    return ba, bpg, round(age_days, 1), seeders


def _score(row, now):
    """返回归一化后的候选字典；不合格返回 None。
    根据循环收益目标（upload / balanced / bonus）自动切换上传打分与时魔打分。
    """
    st = row.get("status") or {}
    try:
        size = int(row.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if not size:
        return None
    size_gb = size / 1024.0 ** 3
    lo = float(_cfg["size_min_gb"])
    hi = float(_cfg["size_max_adult_gb"] if row.get("_mode") == "adult"
               else _cfg["size_max_gb"])
    if size_gb < lo or size_gb > hi:
        return None
    seeders = int(st.get("seeders") or 0)
    leechers = int(st.get("leechers") or 0)
    if seeders <= 0:
        return None

    now_cn = now.astimezone(_CN_TZ) if getattr(now, "tzinfo", None) else now.replace(tzinfo=_CN_TZ)
    now_ts = now_cn.timestamp()
    created = _parse_dt(row.get("createdDate") or st.get("createdDate"))
    if not created:
        return None
    age_h = (now_cn - created).total_seconds() / 3600.0
    if age_h < 0:
        return None
    age_days = age_h / 24.0

    fi = _extract_free_info(row, now_ts=now_ts)
    if not fi["is_free"]:
        return None
    free_end_ts = fi["free_end"]
    left_h = (free_end_ts - now_ts) / 3600.0 if free_end_ts is not None else 999.0
    if left_h < float(_cfg["min_free_left_h"]):
        return None
    speed = _est_speed_mbps()
    est_h = size_gb * 1024.0 / max(0.2, speed) / 3600.0
    usable_left_h = max(0.0, left_h - FREE_STOP_BUFFER_SEC / 3600.0)
    if left_h < 900 and est_h * 1.6 > usable_left_h:
        return None

    discount = fi["discount"]
    bonus_a, bonus_per_gb = _calc_bonus_metrics(size_gb, age_days, seeders)
    goal = _recycle_goal()
    b_min_s = max(1, int(_cfg.get("bonus_min_seeders") or 50))
    b_max_s = max(b_min_s, int(_cfg.get("bonus_max_seeders") or 500))
    b_min_d = max(0.0, float(_cfg.get("bonus_min_age_days") or 7))

    # 1) 时魔资格与打分（做种 >=15 人后单 GB 时魔几乎无衰减，默认锁定 50~500 人高速老种区间）
    is_bonus_cand = (b_min_s <= seeders <= b_max_s and age_days >= b_min_d)
    sweet_hi = max(b_min_s + 150, 200)
    dl_factor = 1.20 if seeders <= sweet_hi else 1.0
    bonus_score = round(bonus_per_gb * dl_factor * (1.2 if "2X" in discount else 1.0) * 1.5, 2)

    # 2) 上传资格与打分（首发热门免费新种）
    is_upload_cand = (
        seeders <= int(_cfg["max_seeders"])
        and leechers >= int(_cfg["min_leech"])
        and age_h <= float(_cfg["max_age_h"])
    )
    fresh = math.exp(-max(0.0, age_h) / 12.0)
    supply = math.sqrt((leechers + 1.0) / (seeders + 1.0))
    vf = 1.0 if 15 <= size_gb <= 80 else (0.78 if size_gb < 15 else 0.85)
    multi = 1.5 if "2X" in discount else 1.0
    ratio_sl = (leechers + 1.0) / (seeders + 1.0)
    if seeders <= 15 and ratio_sl >= 2.5:
        crowd = 1.25
    elif age_h >= 1.5 and seeders > leechers:
        crowd = 0.35
    elif seeders >= 30 and ratio_sl < 1.5:
        crowd = 0.55
    else:
        crowd = 1.0
    upload_score = round(fresh * supply * vf * multi * crowd, 2)

    if goal == "bonus":
        if not is_bonus_cand:
            return None
        final_score = bonus_score
        why = "甜点高时魔" if seeders <= sweet_hi and age_days >= 14 else "高速时魔老种"
    elif goal == "balanced":
        if not is_upload_cand and not (is_bonus_cand and bonus_per_gb >= 0.7):
            return None
        if is_upload_cand and is_bonus_cand:
            final_score = round(max(upload_score, bonus_score) * 1.15, 2)
            why = "上传+时魔双优"
        elif is_bonus_cand and not is_upload_cand:
            final_score = round(bonus_score * 0.95, 2)
            why = "高时魔老种"
        else:
            final_score = upload_score
            why = ("真蓝海首发" if seeders <= 15 and ratio_sl >= 2.5 and age_h < 2 else
                   "首发窗口" if age_h < 2 and seeders < 10 else
                   "供需失衡" if supply > 1.5 else "常规")
    else:
        if not is_upload_cand:
            return None
        final_score = upload_score
        why = ("真蓝海首发" if seeders <= 15 and ratio_sl >= 2.5 and age_h < 2 else
               "首发窗口" if age_h < 2 and seeders < 10 else
               "供需失衡" if supply > 1.5 else "常规")

    return {
        "tid": str(row.get("id") or ""),
        "name": (row.get("name") or "").strip(),
        "small_descr": str(row.get("smallDescr") or row.get("small_descr") or "").strip(),
        "size": size,
        "size_gb": round(size_gb, 1),
        "seeders": seeders,
        "leechers": leechers,
        "age_h": round(age_h, 1),
        "age_days": round(age_days, 1),
        "created_ts": created.timestamp(),
        "bonus_a": bonus_a,
        "bonus_per_gb": bonus_per_gb,
        "free_left_h": round(left_h, 1) if left_h < 900 else None,
        "free_end": free_end_ts,
        "discount": discount,
        "mode": row.get("_mode") or "normal",
        "score": final_score,
        "strict": True,
        "why": why,
        **_row_meta_tags(row),
    }


def _score_relaxed(row, now):
    """宽松评分：把站方返回的免费种（即便体积小/发布较久/等种少）都保留给用户挑片观看。

    不改变自动刷流引擎 `_auto_fill()` 的严格门槛（`_score`），只用于候选池「全部免费种」浏览模式，
    且直接复用 `_MODE_CACHE`，零额外站方请求。
    """
    st = row.get("status") or {}
    try:
        size = int(row.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size < 200 * 1024 * 1024:
        return None
    size_gb = size / 1024.0 ** 3
    seeders = int(st.get("seeders") or 0)
    leechers = int(st.get("leechers") or 0)
    if seeders <= 0:
        return None
    now_cn = now.astimezone(_CN_TZ) if getattr(now, "tzinfo", None) else now.replace(tzinfo=_CN_TZ)
    now_ts = now_cn.timestamp()
    created = _parse_dt(row.get("createdDate") or st.get("createdDate"))
    age_h = max(0.0, (now_cn - created).total_seconds() / 3600.0) if created else 0.0
    fi = _extract_free_info(row, now_ts=now_ts)
    if not fi["is_free"]:
        return None
    free_end_ts = fi["free_end"]
    left_h = (free_end_ts - now_ts) / 3600.0 if free_end_ts is not None else 999.0
    if left_h < 0.5:
        return None
    discount = fi["discount"]
    bonus_a, bonus_per_gb = _calc_bonus_metrics(size_gb, age_h / 24.0, seeders)
    fresh = math.exp(-age_h / 24.0)
    supply = math.sqrt((leechers + 1.0) / (seeders + 1.0))
    multi = 1.5 if "2X" in discount else 1.0
    return {
        "tid": str(row.get("id") or ""),
        "name": (row.get("name") or "").strip(),
        "small_descr": str(row.get("smallDescr") or row.get("small_descr") or "").strip(),
        "size": size,
        "size_gb": round(size_gb, 1),
        "seeders": seeders,
        "leechers": leechers,
        "age_h": round(age_h, 1),
        "age_days": round(age_h / 24.0, 1),
        "created_ts": created.timestamp() if created else 0.0,
        "bonus_a": bonus_a,
        "bonus_per_gb": bonus_per_gb,
        "free_left_h": round(left_h, 1) if left_h < 900 else None,
        "free_end": free_end_ts,
        "discount": discount,
        "mode": row.get("_mode") or "normal",
        "score": round(fresh * supply * multi, 2),
        "strict": False,
        "why": ("2×免费" if "2X" in discount else "免费影视"),
        **_row_meta_tags(row),
    }


_LAST_CAND = {"ts": 0.0, "rows": []}
_LAST_CAND_ALL = {"ts": 0.0, "rows": []}
# 按模式缓存：馒头对同一 IP 有频率限制（实测触发后本地要静默 120 秒，
# 而且会连带影响「搜索」页），所以**每个模式的一次真实请求必须按 api_gap_sec
# 摊开**。前端 60~90 秒轮一次页面、每次都会打这个函数，如果每次都转成
# 2 个站方请求，几分钟就被限速 —— 必须在这里挡住，而不是靠前端自觉。
_MODE_CACHE = {}
# ★ 每个模式的错误单独记，最后再合成一条：曾经在这里被「后一个模式成功就把
#   error 清空」坑过 —— 综合区被限速、成人区正常，页面显示「没有符合条件的
#   免费种」，看起来像策略太严，实际是根本没查成。
#   mode -> {"text": 文案, "ts": 时间}
#
# ★ 为什么必须带时间戳（2026-11-10 现场）：用户在刷流正常运行时仍然看到
#   「馒头限流，暂时取不到新种」，而后端日志里一条限流记录都没有、档位全程 0。
#   原因是提示**粘住**了：① _fetch_mode 命中缓存时直接 return、不清错误；
#   ② 分区交替后每个分区隔一轮才真查，清错机会减半；③ 槽位满时 _auto_fill
#   直接 return，根本不调 candidates()，连刷新都没有。一次几秒的瞬时限流
#   可以在页面上挂几个小时。现在靠 ERR_TTL 让它自己过期。
_MODE_ERR = {}
ERR_TTL = float(os.environ.get("BRUSH_ERR_TTL", "300"))   # 错误提示的保鲜期
# 这次该真查哪个分区。站方按**请求数**限速（1 req/s、突发 3），两个分区连着查
# 就是翻倍请求；候选池本来 90 秒才刷新一次，交替查的代价只是「另一个分区晚一轮
# 更新」，换来的是不再撞限流。
_MODE_TURN = {"i": -1}


def _mode_err_texts(now=None):
    """当前还在保鲜期内的分模式错误文案（顺带把过期的清掉）。"""
    now = time.time() if now is None else now
    out = []
    for mode in list(_MODE_ERR):
        rec = _MODE_ERR.get(mode)
        if not isinstance(rec, dict):
            _MODE_ERR.pop(mode, None)      # 旧格式/脏数据，直接丢
            continue
        if now - float(rec.get("ts") or 0) > ERR_TTL:
            _MODE_ERR.pop(mode, None)      # 过期：这次限流早就过去了
            continue
        out.append(rec.get("text") or "")
    return [t for t in out if t]


def _mode_list():
    return list(_cfg.get("modes") or ["normal"])


def _next_mode(modes):
    if not modes:
        return ""
    if len(modes) == 1:
        return modes[0]
    _MODE_TURN["i"] = (_MODE_TURN["i"] + 1) % len(modes)
    return modes[_MODE_TURN["i"]]


def _cached_mode(mode):
    """只看缓存，不发请求（轮空的那个分区用它）。"""
    key = f"{mode}:bonus" if _recycle_goal() == "bonus" else mode
    return (_MODE_CACHE.get(key) or _MODE_CACHE.get(mode) or {}).get("rows") or []


def _throttle_state():
    """(剩余秒数, 连续命中档位)。没注入就当没被限速。"""
    try:
        left, level = _throttle() if _throttle else (0.0, 0)
        return float(left or 0), int(level or 0)
    except Exception:      # noqa: BLE001
        return 0.0, 0


def _err_text(mode, exc):
    """把异常翻译成一句人话。

    ★ 绝不能直接把 `type(exc).__name__` 甩给用户：`MteamThrottled: 請求過於頻繁`
    或 `RuntimeError: HTTP 502` 这种既有内部类名又有晦涩状态码，用户只会以为软件坏了。
    """
    lbl = "成人" if mode == "adult" else "综合"
    name = type(exc).__name__
    msg = str(exc)
    if name == "MteamThrottled" or "频繁" in msg or "頻繁" in msg:
        # 不带剩余秒数：那会让这条文案每轮都变，前端跟着闪。
        # 精确的「还剩多久」由前面对着 throttle.left 倒计时显示。
        return "%s区：馒头限流，暂时取不到新种" % lbl
    m_code = re.search(r"\bHTTP\s*(\d{3})\b", msg)
    if m_code:
        code = int(m_code.group(1))
        if code == 502:
            return "%s区：馒头站方网关异常（HTTP 502，源站维护或临时波动），稍后自动恢复" % lbl
        if code == 503:
            return "%s区：馒头站方服务不可用（HTTP 503，站方维护或过载），稍后自动恢复" % lbl
        if code == 504:
            return "%s区：馒头站方网关超时（HTTP 504，源站响应过慢），稍后自动恢复" % lbl
        if 520 <= code <= 526:
            return "%s区：馒头站方 Cloudflare 回源异常（HTTP %d），稍后自动恢复" % (lbl, code)
    return "%s区拉取失败：%s" % (lbl, exc)


def _call_search(mode, page, size, sort_field="CREATED_DATE", sort_dir="DESC"):
    """兼容调用 _search：支持带排序参数的新版 mteam_brush_search 与旧版 3 参单测 mock。"""
    try:
        return _search(mode, page, size, sort_field=sort_field, sort_dir=sort_dir) or []
    except TypeError:
        return _search(mode, page, size) or []


def _fetch_mode(mode, ttl):
    """取某个模式的免费种（带 TTL 缓存）。命中缓存时**不发任何请求**。
    - upload 模式：按 CREATED_DATE DESC 拉最新热种
    - bonus 模式：按 SEEDERS ASC 拉冷门免费老种
    - balanced 模式：交替/合并拉取最新热种 + 冷门免费老种
    """
    now = time.time()
    goal = _recycle_goal()
    cache_key = f"{mode}:bonus" if goal == "bonus" else mode
    hit = _MODE_CACHE.get(cache_key)
    if hit and now - hit["ts"] < ttl:
        _MODE_ERR.pop(mode, None)
        return hit["rows"]
    try:
        b_min_s = max(1, int(_cfg.get("bonus_min_seeders") or 50))
        b_max_s = max(b_min_s, int(_cfg.get("bonus_max_seeders") or 500))
        if goal == "bonus":
            # 下限 >= 30（如默认 50~500）时按 SEEDERS DESC 拉高做种免费老种，避免 SEEDERS ASC 前几页全是 0~10 人孤种；
            # 下限 < 30（用户主动追求极冷门孤种）时保持 SEEDERS ASC
            sf, sd = ("SEEDERS", "DESC") if b_min_s >= 30 else ("SEEDERS", "ASC")
        else:
            sf, sd = ("CREATED_DATE", "DESC")
        try:
            rows = _call_search(mode, 1, 200, sort_field=sf, sort_dir=sd)
        except Exception as exc_sz:
            if any(h in str(exc_sz) for h in ("參數", "参数", "param")):
                rows = _call_search(mode, 1, 100, sort_field=sf, sort_dir=sd)
            else:
                raise
        # bonus 模式拉第 1 页时，若前段大多落在目标人数区间外导致合格数 < 10，
        # 自动补拉第 2 页合并，确保目标做种人数区间候选池充足
        if goal == "bonus" and len(rows) >= 50:
            qual_cnt = 0
            for _r in rows:
                if not isinstance(_r, dict):
                    continue
                _st = _r.get("status") if isinstance(_r.get("status"), dict) else {}
                try:
                    _sd = int(_st.get("seeders") or _r.get("seeders") or 0)
                except (TypeError, ValueError):
                    _sd = 0
                if b_min_s <= _sd <= b_max_s:
                    qual_cnt += 1
            if qual_cnt < 10:
                try:
                    more2 = _call_search(mode, 2, 200, sort_field=sf, sort_dir=sd)
                except Exception:  # noqa: BLE001
                    more2 = []
                if more2:
                    seen_ids = {str(r.get("id") or "") for r in rows if isinstance(r, dict)}
                    merged = list(rows)
                    for mr in more2:
                        if isinstance(mr, dict) and str(mr.get("id") or "") not in seen_ids:
                            seen_ids.add(str(mr.get("id") or ""))
                            merged.append(mr)
                    rows = merged
        # balanced 模式顺手补拉一页冷门免费老种（复用独立长 TTL=360s 缓存，不放大限流压力）
        if goal == "balanced":
            bkey = f"{mode}:bonus"
            bhit = _MODE_CACHE.get(bkey)
            if not bhit or now - bhit["ts"] >= max(ttl, 360.0):
                try:
                    brows = _call_search(mode, 1, 100, sort_field="SEEDERS", sort_dir="ASC")
                    _MODE_CACHE[bkey] = {"ts": now, "rows": brows, "pages": 1}
                except Exception:  # noqa: BLE001
                    brows = (bhit or {}).get("rows") or []
            else:
                brows = bhit["rows"]
            if brows:
                seen_ids = {str(r.get("id") or "") for r in rows if isinstance(r, dict)}
                merged = list(rows)
                for br in brows:
                    if isinstance(br, dict) and str(br.get("id") or "") not in seen_ids:
                        seen_ids.add(str(br.get("id") or ""))
                        merged.append(br)
                rows = merged
    except Exception as exc:      # noqa: BLE001
        text = _err_text(mode, exc)
        cur = _MODE_ERR.get(mode)
        if not isinstance(cur, dict) or cur.get("text") != text:
            _MODE_ERR[mode] = {"text": text, "ts": now}
        else:
            cur["ts"] = now
        return (hit or {}).get("rows") or []
    _MODE_CACHE[cache_key] = {"ts": now, "rows": rows, "pages": 1}
    _MODE_ERR.pop(mode, None)
    return rows


def pages_loaded():
    """各分区当前已加载的页数，供前端显示「已加载 N 页 / 加载更早一页」。"""
    return {
        m: int((_MODE_CACHE.get(m) or {}).get("pages") or (1 if _MODE_CACHE.get(m) else 0))
        for m in ("normal", "adult")
    }


def candidates_more(mode="normal"):
    """按需向站方多拉一页更早的免费种（仅用户手动点击「加载更早一页」时触发）。"""
    if not _search:
        return {"ok": False, "error": "未配置馒头搜索接口"}
    m = "adult" if str(mode).lower() == "adult" else "normal"
    if m not in (_cfg.get("modes") or ["normal"]):
        lbl = "成人" if m == "adult" else "综合"
        return {"ok": False, "error": f"当前刷流策略未启用「{lbl}区」，请先在策略中开启后再翻页"}
    hit = _MODE_CACHE.get(m) or {"ts": 0.0, "rows": [], "pages": 0}
    cur_pages = int(hit.get("pages") or (1 if hit.get("rows") else 0))
    next_page = cur_pages + 1
    if next_page > 10:
        return {"ok": False, "error": "最多支持翻看前 10 页免费种，避免触发站方限流"}
    try:
        try:
            more = _search(m, next_page, 200) or []
        except Exception as exc_sz:
            if any(h in str(exc_sz) for h in ("參數", "参数", "param")):
                more = _search(m, next_page, 100) or []
            else:
                raise
    except Exception as exc:      # noqa: BLE001
        return {"ok": False, "error": _err_text(m, exc)}

    existing = list(hit.get("rows") or [])
    seen = {str(r.get("id") or "") for r in existing if isinstance(r, dict)}
    added = 0
    for r in more:
        if not isinstance(r, dict):
            continue
        tid = str(r.get("id") or "")
        if tid and tid not in seen:
            seen.add(tid)
            existing.append(r)
            added += 1
    _MODE_CACHE[m] = {"ts": time.time(), "rows": existing, "pages": next_page}
    _MODE_ERR.pop(m, None)
    # 失效聚合打分缓存并重算
    _LAST_CAND["ts"] = 0.0
    _LAST_CAND_ALL["ts"] = 0.0
    rows = candidates(force=True, include_all=True)
    return {
        "ok": True,
        "mode": m,
        "page": next_page,
        "added": added,
        "pages": pages_loaded(),
        "rows": rows,
        "count": len(rows),
        "strict_count": sum(1 for r in rows if r.get("strict", True)),
    }


def _decorate_candidates(rows):
    """实时标注每条候选的 in_brush / fit / quota_left_gb（纯本地计算，不碰站方）。"""
    with _lock:
        active_tids = {
            str(it.get("tid") or "").strip()
            for it in _state["items"].values()
            if isinstance(it, dict) and it.get("tid")
        }
    room = _room_bytes()
    out = []
    for row in rows:
        r = dict(row)
        size = int(r.get("size") or 0) or 40 * 1024 ** 3
        r["in_brush"] = str(r.get("tid") or "").strip() in active_tids
        r["fit"] = True if room is None else bool(room >= size)
        r["quota_left_gb"] = None if room is None else round(max(0, room) / 1024 ** 3, 1)
        out.append(r)
    return out


_CAND_SWR_LOCK = threading.Lock()
_CAND_SWR_BUSY = False


def candidates(force=False, include_all=False):
    """拉最新免费种并打分排序（综合/成人两个分区**轮流**真查）。

    force 只绕过「打分结果」的 60 秒缓存，**不绕过按模式的请求缓存** ——
    手动刷新按钮连点几下不该把站方限速打出来。

    include_all=False（默认）：仅返回通过严格刷流策略的高收益种（供 `_auto_fill` 使用）。
    include_all=True：额外保留同一批缓存里的全部活跃免费种（`strict=False`），方便用户挑免费好片观看，
    零额外站方请求。
    """
    global _CAND_SWR_BUSY
    now = time.time()
    cache_slot = _LAST_CAND_ALL if include_all else _LAST_CAND
    if not force and cache_slot["rows"]:
        if now - cache_slot["ts"] < 60:
            return _decorate_candidates(cache_slot["rows"])
        # Stale-While-Revalidate：有旧候选池时立即秒回，后台单飞刷新避免切进刷流中心卡顿 5 秒
        with _CAND_SWR_LOCK:
            if not _CAND_SWR_BUSY:
                _CAND_SWR_BUSY = True

                def _bg_cand():
                    global _CAND_SWR_BUSY
                    try:
                        candidates(force=True, include_all=include_all)
                    except Exception:      # noqa: BLE001
                        pass
                    finally:
                        with _CAND_SWR_LOCK:
                            _CAND_SWR_BUSY = False

                threading.Thread(target=_bg_cand, name="brush-cand-swr", daemon=True).start()
        return _decorate_candidates(cache_slot["rows"])
    if not _search:
        return []
    ttl = max(60, int(_cfg["api_gap_sec"]))
    modes = _mode_list()
    pick = _next_mode(modes)      # 这一轮只真查它，其余分区读缓存
    rows = []
    for mode in modes:
        # ★ 一次只查一个分区：站方按请求数限速，两个分区连着查在站方那边就是
        #   两份请求；候选池 90 秒才刷新一次，交替查只是让另一个分区晚一轮更新。
        #   首次遇到某个分区（缓存还是空的）时补查一次，否则那一栏会一直空着。
        if mode == pick or not _MODE_CACHE.get(mode):
            part = _fetch_mode(mode, ttl)
        else:
            part = _cached_mode(mode)
        for r in part:
            if isinstance(r, dict):
                r = dict(r)
                r["_mode"] = mode
                rows.append(r)
    ts = _now_cn()
    goal_cur = _recycle_goal()
    seen_strict, strict_out = set(), []
    seen_all, all_out = set(), []
    for r in rows:
        s = _score(r, ts)
        if s and s["tid"] and s["name"]:
            # 刷时魔模式自动跳过 7 天内因 0 速/断源被淘汰的黑名单种子
            if goal_cur == "bonus" and _is_bonus_banned(tid=s["tid"], now=now):
                continue
            if s["tid"] not in seen_strict:
                seen_strict.add(s["tid"])
                strict_out.append(s)
            if s["tid"] not in seen_all:
                seen_all.add(s["tid"])
                all_out.append(s)
        elif include_all or True:
            sr = _score_relaxed(r, ts)
            if sr and sr["tid"] and sr["name"] and sr["tid"] not in seen_all:
                seen_all.add(sr["tid"])
                all_out.append(sr)

    strict_out = _decorate_candidates(strict_out)
    strict_out.sort(key=lambda x: -x["score"])
    all_out = _decorate_candidates(all_out)
    all_out.sort(key=lambda x: (not x.get("strict"), -x["score"], -x.get("seeders", 0)))

    # ★ 别把「qB 没响应」这种跨轮的错抹掉：以前这里无条件写分模式错误文本，
    #   而它通常是空串 —— 于是 clean() 刚写上的「qB 没响应」被同一轮的
    #   候选刷新抹成 ""，页面上又只剩「活跃 0」，看不出是 qB 挂了。
    #   分模式错误由 status() 自己按 mode_err 展示，这里只在没有 qB 故障时落盘。
    if (_state.get("error") or "") != _QB_DOWN_MSG:
        _state["error"] = "；".join(_mode_err_texts())
    _LAST_CAND.update({"ts": now, "rows": strict_out})
    _LAST_CAND_ALL.update({"ts": now, "rows": all_out})
    return all_out if include_all else strict_out


# ---------------------------------------------------------------- 加种
def add(tid, by="manual", disk=None, subdir=""):
    """把某个 tid 加进刷流。返回 (ok, msg)。"""
    tid = str(tid or "").strip()
    if not tid:
        return False, "缺少 tid"
    # 馒头种子号一定是数字。以前传 `abc` / `-5` 会把 mteam 那边的原始异常原样
    # 吐给用户（「Method parameter 'id': Failed to convert」「種子未找到」），
    # 看着像程序坏了；这里先挡一道，给一句能照着做的话。
    if not tid.isdigit():
        return False, "种子号必须是数字（在馒头种子页的地址里，形如 1293945）"
    if _proxy_blocked():
        nv = _net_view()
        return False, (
            f"检测到馒头 Tracker 正在走代理出口（{nv['ip']} · {nv['loc']}），"
            "已触发防白刷保护拦截。请关闭 v2rayN TUN 或配好直连分流后点「立即重测」，"
            "或在策略中关闭「代理出口保护」"
        )
    for it in _state["items"].values():
        if str(it.get("tid")) == tid:
            return False, "已经在刷了"
    if not _torrent:
        # 没配 MTEAM_API_KEY 时 _torrent 还没接上，直接调会炸出
        # 「取种失败：TypeError: 'NoneType' object is not callable」——用户看到这句
        # 只会以为程序坏了。这里给它一句能动手的话。
        return False, "馒头接口没配置（.env 里的 MTEAM_API_KEY），取不到种子"
    meta = None
    for c in (_LAST_CAND["rows"] or []) + (_LAST_CAND_ALL["rows"] or []):
        if c["tid"] == tid:
            meta = c
            break
    if not meta:
        # 不在候选池里（手动指定/刚发布）→ 现查一次馒头详情，核实免费状态与精确截止时间，
        # 绝不盲目放行非免费种或漏记 free_end 导致刷流偷跑计费下载量
        meta = {"tid": tid, "name": tid, "size": 0, "size_gb": 0,
                "free_left_h": None, "free_end": None, "mode": "normal", "score": 0}
        if _detail:
            try:
                det = _detail(tid)
            except Exception as exc:      # noqa: BLE001
                det = None
                _log(f"手动加种详情校验失败（tid={tid}）：{type(exc).__name__}: {exc}")
            if not isinstance(det, dict):
                return False, "无法核实该种子的免费状态（馒头详情查询失败），已拦截（防止刷流计入下载量）"
            fi = _extract_free_info(det)
            if not fi["is_free"]:
                return False, "该种子当前不是免费种，已拦截（防止刷流计入下载量；如需下载请走正常搜片）"
            if fi["free_end"] is not None and fi["free_end"] - time.time() <= FREE_STOP_BUFFER_SEC:
                return False, "该种子免费期已不足 5 分钟，已拦截（防止刷流计入下载量）"
            try:
                det_size = int(det.get("size") or 0)
            except (TypeError, ValueError):
                det_size = 0
            meta.update({
                "name": str(det.get("name") or tid).strip() or tid,
                "size": det_size,
                "size_gb": round(det_size / 1024.0 ** 3, 1) if det_size else 0,
                "free_end": fi["free_end"],
                "discount": fi["discount"],
            })
    # 无论来自候选池缓存还是详情实查，加种前再核一遍精确免费截止时间
    end = None
    if meta.get("free_end") is not None:
        try:
            end = float(meta["free_end"])
        except (TypeError, ValueError):
            end = None
    elif meta.get("free_left_h"):
        end = time.time() + float(meta["free_left_h"]) * 3600
    if end is not None and end - time.time() <= FREE_STOP_BUFFER_SEC:
        return False, "该种子免费期已不足 5 分钟，已拦截（防止刷流计入下载量）"
    size = int(meta.get("size") or 0)
    # 体积未知时先按 40GB 估：真实值等 qB 报回来再修正（clean() 每轮同步）
    ds, target_dir, err = _choose_target(size or 40 * 1024 ** 3, disk)
    if err:
        return False, err
    if subdir:
        # 子目录只是「在这块盘的刷流区里分个类」，别让它跑出盘外（兼容 Windows 反斜杠）。
        sub = str(subdir).replace("\\", "/").strip().strip("/")
        if sub and (".." in sub.split("/") or ":" in sub or sub.startswith("~")):
            return False, "子目录不合法：%s" % subdir
        if sub:
            target_dir = os.path.join(target_dir, sub)
    try:
        os.makedirs(target_dir, exist_ok=True)
        t = _torrent(tid)
    except Exception as exc:      # noqa: BLE001
        ename = type(exc).__name__
        es = str(exc)
        if ename == "MteamThrottled" or "频繁" in es or "頻繁" in es:
            left, _lv = _throttle_state()
            hint = f"，约 {max(1, int(round(left)))} 秒后再试" if left > 0 else "，请稍等几秒再试"
            return False, f"馒头接口触发限流（连续添加过快{hint}）"
        return False, f"取种失败：{es or ename}"
    if not t or not t.get("raw"):
        return False, "取种失败：返回为空"
    info_hash = (t.get("info_hash") or "").strip().lower()
    if info_hash and info_hash in _state["items"]:
        return False, "已经在刷了"
    try:
        ok = _qb.add_brush_file(t["raw"], (t.get("name") or tid) + ".torrent",
                                target_dir, info_hash=info_hash,
                                dl_limit=int(float(_cfg["dl_limit_mbps"]) * 1024 ** 2))
    except Exception as exc:      # noqa: BLE001
        return False, f"qB 加种失败：{type(exc).__name__}: {exc}"
    if not ok:
        return False, "qB 拒绝了这个种子"
    with _lock:
        _state["items"][info_hash] = {
            "tid": tid, "name": t.get("name") or meta["name"],
            "size": int(meta.get("size") or 0),
            "save_path": os.path.join(target_dir, t.get("name") or tid),
            "dir": target_dir, "disk": ds["id"] if ds else "",
            "added": time.time(), "free_end": end,
            "created_ts": float(meta.get("created_ts") or 0.0),
            "seeders": int(meta.get("seeders") or 0),
            "mode": meta.get("mode") or "normal", "by": by,
            "cat_path": str(meta.get("cat_path") or "").strip(),
            "cat_key": str(meta.get("cat_key") or "").strip(),
        }
        _state["stats"]["added"] += 1
    _save()
    _log(f"加入刷流：{t.get('name') or tid}（{meta.get('size_gb')}GB，"
         f"做种 {meta.get('seeders')}／等种 {meta.get('leechers')}）")
    if not _cfg.get("enabled"):
        # 开关是关的：这个种进来就得停住，否则「停止刷流」等于没停。
        # 不能默默 pause —— 前端据此提示「已加入，但刷流关着，已暂停」，
        # 否则用户会以为加种失败（进度一动不动）。
        if _qb.pause(info_hash):
            _qb_add_tags(info_hash, HOLD_TAG)
            return True, "已加入（刷流已关闭，已暂停）"
    return True, "已加入"


# ---------------------------------------------------------------- 清理
def _qb_info(h):
    try:
        rows = json.loads(_qb.call(f"/api/v2/torrents/info?hashes={h}") or "[]")
    except Exception:            # noqa: BLE001
        return None
    return rows[0] if rows else None


def _on_brush_root(path):
    """路径是否落在某块盘的 brush 根下（**含根目录本身**）。

    ★ 必须包含「等于根」这一种：qB 报的 `save_path` 就是 brush 根本身，
      不带尾部斜杠。早期只判 `startswith(root + "/")` → 永远不匹配 →
      每次 `_drop()` 都走「移出记录、不删文件」分支，9 个种子的记录被清空，
      种子和几百 GB 文件全成孤儿（`stats.deleted` 一直是 0，就是这件事的信号）。
    """
    p = (path or "").replace("\\", "/").rstrip("/")
    if not p:
        return False
    # 规范化：种子名理论上可以带 `..`，`/data/brush/../media/x` 只要 startswith
    # 就能过检查 —— 必须先算成真实路径再比。
    p = os.path.normpath(p).replace("\\", "/")
    for d in organizer.DISKS:
        root = disk_brush_root(d).replace("\\", "/").rstrip("/")
        if p == root or p.startswith(root + "/"):
            return True
    return False


def _top_entry(save, content):
    """种子的「顶层条目名」：相对 save_path 的第一段。

    qB 的 `content_path` 指向**第一个文件**（多文件种也是），所以不能直接拿它
    删 —— 要退回到 save_path 下的第一段，才是整个种子目录。
    """
    s = (save or "").replace("\\", "/").rstrip("/")
    c = (content or "").replace("\\", "/")
    if not s or not c.startswith(s + "/"):
        return ""
    return c[len(s) + 1:].split("/")[0]


def _rm_path(path):
    """删一个文件或目录，返回释放的字节数。只允许在 brush 根下动手。"""
    p = (path or "").replace("\\", "/").rstrip("/")
    if not p:
        return 0
    p = os.path.normpath(p).replace("\\", "/")
    if not _on_brush_root(p):
        return 0
    # 根目录本身永远不删
    for d in organizer.DISKS:
        if p == disk_brush_root(d).replace("\\", "/").rstrip("/"):
            return 0
    freed = 0
    try:
        if os.path.isdir(p) and not os.path.islink(p):
            for dirpath, _dirs, files in os.walk(p):
                for f in files:
                    try:
                        freed += os.path.getsize(os.path.join(dirpath, f))
                    except OSError:
                        pass
            shutil.rmtree(p, ignore_errors=True)
        elif os.path.exists(p):
            try:
                freed = os.path.getsize(p)
            except OSError:
                freed = 0
            os.remove(p)
    except OSError as exc:        # noqa: BLE001
        _log(f"删文件失败：{type(exc).__name__}: {exc}")
        return 0
    return freed


def _prune_dirs(path):
    """从 path 逐级上删空目录，**停在 brush 根**（根本身不删）。"""
    roots = set(disk_brush_root(d).replace("\\", "/").rstrip("/") for d in organizer.DISKS)
    cur = (path or "").replace("\\", "/").rstrip("/")
    while cur and cur not in roots and _on_brush_root(cur):
        try:
            if not os.path.isdir(cur) or os.listdir(cur):
                break
            os.rmdir(cur)
        except OSError:
            break
        cur = os.path.dirname(cur)


_DROP_WAIT_TIMEOUT = 3.0
_DROP_WAIT_STEP = 0.25
_DROP_GRACE_SEC = 0.25


def _wait_qb_gone(h):
    """等待 qB 异步移除指定 hash 并释放磁盘文件句柄，避免兜底 _rm_path 抢跑触发 qB I/O 错误弹窗。"""
    if not _qb or not h:
        return True
    deadline = time.time() + max(0.0, float(_DROP_WAIT_TIMEOUT))
    step = max(0.0, float(_DROP_WAIT_STEP))
    while True:
        res = _qb_infos([h])
        if res is not None and h not in res:
            return True
        if time.time() >= deadline:
            return False
        if step > 0:
            time.sleep(min(step, max(0.0, deadline - time.time())))
        else:
            return False


def _drop(h, reason, delete_files=True, already_paused=False):
    """删一个刷流种：**种子 + 文件 + 记录 + 空目录** 一起清掉。

    判据只认路径：落点在 brush 根下就是刷流资源，`tag` 只当辅助。brush 目录
    是刷流专用区，organizer 不扫、媒体库里也没有它的硬链接，所以这里的文件
    除了刷流没有任何用途 —— 用户明确要求「删的时候全删干净」。
    真正要保护影视资源的那道闸是「路径不在 brush 根下」，不是 tag。
    """
    it = _state["items"].get(h) or {}
    info = _qb_info(h)
    if info is None:
        # qB 短暂不可达或查无实时路径时，绝不能盲信旧 save_path 去 delete_files=True（防误删已移出/已保留资源）
        if delete_files:
            _state["error"] = "无法确认 qB 实时路径，跳过删除以防误删"
            return False
        info = {}
    save = (info.get("save_path") or it.get("save_path") or "").replace("\\", "/")
    content = (info.get("content_path") or "").replace("\\", "/")
    name = it.get("name") or info.get("name") or h
    # 记录里的 save_path 是「条目全路径」，qB 的 save_path 是根：两头都认
    on_root = _on_brush_root(save) or _on_brush_root(content)
    if not on_root:
        with _lock:
            _state["items"].pop(h, None)
        _save()
        _log(f"移出记录（不在 brush 目录，未删文件）：{name[:40]}")
        return False

    top = _top_entry(save, content) or os.path.basename(save.rstrip("/"))
    root_dir = save
    if it.get("dir"):
        root_dir = it["dir"]
    target = os.path.join(root_dir, top) if top else ""

    # 先停掉活跃读写再发 delete，降低 qB 异步移除期间触发 file_open I/O 错误的概率
    if (delete_files and not already_paused
            and str(info.get("state") or "") not in _PAUSED_STATES
            and hasattr(_qb, "pause")):
        try:
            _qb.pause([h])
        except Exception:      # noqa: BLE001
            pass

    try:
        _qb.delete_hashes([h], delete_files=bool(delete_files))
    except Exception as exc:      # noqa: BLE001
        _state["error"] = f"删种失败：{type(exc).__name__}: {exc}"
        return False

    with _lock:
        _state["items"].pop(h, None)
        _state["stats"]["deleted"] += 1
    _save()
    _log(f"删除（{reason}）：{name[:44]}")

    # ★ 兜底：qB 的 delete_files 不保证删干净（种子在暂停/校验、文件被占用、
    #   外置盘权限）→ 必须先确认该 hash 已从 qB 彻底消失，再按顶层条目兜底清理，
    #   防止 qB 异步删种尚未完成时目录被抢先删空、触发 qB「file_open 系统找不到指定的路径」I/O 错误。
    if delete_files and target:
        if _wait_qb_gone(h):
            if _DROP_GRACE_SEC > 0:
                time.sleep(_DROP_GRACE_SEC)
            if os.path.exists(target):
                freed = _rm_path(target)
                if freed:
                    _log(f"  兜底清理残留 {freed / 1024 ** 3:.1f}GB")
                _prune_dirs(os.path.dirname(target))
        else:
            _log(f"  qB 仍在异步卸载该任务，跳过即时兜底删目录防 I/O 报错（可稍后由对账清残留）")
    return True


def drop(h, reason="手动删除"):
    """手动删一个刷流种（前端「停止并删除」按钮）。

    ★ 标了「保留」的也照删 —— 手动删除的优先级最高，但同时把保留标记一起清掉，
    否则名单里会留一条永远等不到的「保留中」。
    """
    if not h:
        return False, "缺少 hash"
    if h not in _state["items"]:
        return False, "这条不在刷流记录里"
    ok = _drop(h, reason)
    if ok and h in _keeps:
        keep_unmark(h)
    return (True, "已删除") if ok else (False, "删除失败，见错误栏")


# ---------------------------------------------------------------- qB 全量概览
_OV_CACHE = {"ts": 0.0, "data": None}


def set_limits(limits):
    """qB 全局限速刚被改过：把缓存就地更新，页面下一轮立刻看到新值。

    `limits` 是 {dl, up}（字节/秒）。不主动去读 qB —— 调用方刚设完就已经拿到
    实际值了；把 ts 归零是为了让下一轮 _qb_allstats 再校准一次。
    """
    data = _OV_CACHE.get("data")
    if isinstance(data, dict):
        data["dl_limit"] = int(limits.get("dl") or 0)
        data["up_limit"] = int(limits.get("up") or 0)
    _OV_CACHE["ts"] = 0.0

# 带宽曲线（页面「实时带宽」那块的小折线）。只在**真打了一次 qB** 时记一个点，
# 命中缓存不记 —— 否则 5 秒轮询配 4 秒缓存，同一次读数会被记成两个台阶。
# 元素：[ts, 下载 B/s, 上传 B/s]。120 个点 ≈ 10 分钟（页面 5 秒一次）。
_SPEED_HIST = []
_SPEED_MAX = 120
_SPEED_GAP = 60.0        # 上一段曲线停在 60 秒前就重开：中间没人看页面，不能拉一条假直线连过去


def _qb_allstats(max_age=4.0):
    """qB 全量概览：生涯累计 + 全部种子的实时带宽 / 做种情况。

    ★ 为什么用 `server_state.alltime_ul` 而不是累加 `torrents/info` 的
      `uploaded`：后者只是「当前存活种子」之和，`_drop()` 删掉几个几十 GB 的
      刷流种，这个和会凭空掉几百 GB —— 累计值必须单调递增才有意义。qB 的
      alltime 计数器删种不清零，这才是「本机总共给站方贡献了多少」。

    ★ 为什么页面主指标必须算全部种子：用户自己下的影视资源也在持续做种上传，
      只统计 `tag=brush` 会把本机贡献系统性低估。实测账号 10.7TB、刷流种
      514MB，两个数字放一起会让人误判刷流没用。

    ★ 速度用 `server_state.dl_info_speed / up_info_speed` 做**头条**，不用逐种
      相加：两个字段都来自同一次 `sync/maindata`，但 qB 里 `torrent.upspeed` 是
      一段窗口的平滑值、`server_state` 是 qB 自己的瞬时总量（qB 网页页脚那个数）。
      实测同一刻两者差 30%（1 839 325 vs 1 284 734 B/s），拿平滑值当「qB 总速度」
      会和用户在 qB 界面上看到的不一致。刷流 / 其他 的拆分只能逐种算，所以
      「其他」= 头条值 − 刷流值（钳到 0），保证三数能对上。

    缓存 4 秒：页面 5 秒轮询一次，留 1 秒余量保证每次都是新读数（速度是即时值，
    缓 10 秒会让曲线每隔一个点重复一次）。`sync/maindata` 不带 rid 是全量返回，
    几十个种几百 KB，5 秒一次对局域网 qB 可以忽略。
    """
    now = time.time()
    cached = _OV_CACHE["data"]
    if cached is not None and now - _OV_CACHE["ts"] < max_age:
        return cached
    if not _qb:
        return None
    out = {"ok": False}
    try:
        md = json.loads(_qb.call("/api/v2/sync/maindata") or "{}")
    except Exception:              # noqa: BLE001
        _OV_CACHE.update({"ts": now, "data": out})
        return out
    # ★ 2026-11-20（第十七轮）：qB 回来的**不是对象**时（代理页/登录页/版本差异
    #   都会给一段 JSON 数组或裸字符串），下面 `md.get(...)` 直接 AttributeError，
    #   而 status() → /api/brush/status → 500，整张刷流卡空白。
    #   这里只认对象，认不出就当「这轮没读到」，返回 ok=False。
    if not isinstance(md, dict):
        _OV_CACHE.update({"ts": now, "data": out})
        return out
    ss = md.get("server_state") or {}
    torrents = md.get("torrents") or {}
    if not isinstance(ss, dict) or not isinstance(torrents, dict):
        _OV_CACHE.update({"ts": now, "data": out})
        return out
    sum_up = sum_dl = 0
    brush_up = brush_dl = 0
    seeding = seeding_brush = 0
    downloading = downloading_brush = 0
    paused = 0
    all_bonus_a = 0.0
    all_cold_seeding = 0
    b_max_s = max(1, int(_cfg.get("bonus_max_seeders") or 15))
    for t in torrents.values():
        try:
            up = int(t.get("upspeed") or 0)
            dl = int(t.get("dlspeed") or 0)
        except (TypeError, ValueError):
            up = dl = 0
        sum_up += up
        sum_dl += dl
        state = t.get("state") or ""
        is_brush = "brush" in [x.strip() for x in (t.get("tags") or "").split(",")]
        if is_brush:
            brush_up += up
            brush_dl += dl
        if state in _SEEDING_STATES:
            seeding += 1
            if is_brush:
                seeding_brush += 1
            try:
                sz_gb = max(0.1, float(t.get("size") or 0) / (1024.0 ** 3))
                sd_s = float(t.get("seeding_time") or 0)
                add_on = float(t.get("added_on") or 0)
                age_d = max(sd_s / 86400.0, (now - add_on) / 86400.0 if add_on > 0 else 0.0)
                ns = max(1, int(t.get("num_complete") or t.get("num_seeds") or 1))
                ba, _ = _calc_bonus_metrics(sz_gb, age_d, ns)
                all_bonus_a += ba
                if ns <= b_max_s:
                    all_cold_seeding += 1
            except (TypeError, ValueError):
                pass
        elif state in _DOWNLOADING_STATES:
            downloading += 1
            if is_brush:
                downloading_brush += 1
        elif state in _PAUSED_STATES:
            paused += 1

    def _num(v, fallback):
        """server_state 缺字段（老版本 qB / 精简响应）时退回逐种相加。"""
        try:
            return int(v)
        except (TypeError, ValueError):
            return fallback

    up_speed = _num(ss.get("up_info_speed"), sum_up)
    dl_speed = _num(ss.get("dl_info_speed"), sum_dl)
    # 刷流部分按逐种算，剩下归「其他」（用户自己下的影视做种），钳到 0
    brush_up = min(brush_up, up_speed)
    brush_dl = min(brush_dl, dl_speed)
    all_hourly = _est_hourly_bonus(all_bonus_a)
    out = {
        "ok": True,
        "alltime_ul": int(ss.get("alltime_ul") or 0),
        "alltime_dl": int(ss.get("alltime_dl") or 0),
        "session_ul": int(ss.get("up_info_data") or 0),
        "bonus_a": round(all_bonus_a, 1),
        "bonus_per_h": all_hourly,
        "bonus_per_day": int(round(all_hourly * 24.0)),
        "cold_seeding": all_cold_seeding,
        "session_dl": int(ss.get("dl_info_data") or 0),
        "seeding": seeding,
        "seeding_brush": seeding_brush,
        "downloading": downloading,
        "downloading_brush": downloading_brush,
        "paused": paused,
        "up_speed": up_speed,
        "dl_speed": dl_speed,
        "brush_up_speed": brush_up,
        "brush_dl_speed": brush_dl,
        "other_up_speed": max(0, up_speed - brush_up),
        "other_dl_speed": max(0, dl_speed - brush_dl),
        # qB 自己的全局限速（B/s，0 = 不限）。刷流另有一条**单种**限速
        # （dl_limit_mbps），这里显示的是 qB 全局那条，两者不是一回事。
        "up_limit": int(ss.get("up_rate_limit") or 0),
        "dl_limit": int(ss.get("dl_rate_limit") or 0),
        "conns": int(ss.get("total_peer_connections") or 0),
        "conn_status": str(ss.get("connection_status") or ""),
        "total": len(torrents),
        "ts": int(now),
    }
    if _SPEED_HIST and now - _SPEED_HIST[-1][0] > _SPEED_GAP:
        del _SPEED_HIST[:]
    _SPEED_HIST.append([int(now), dl_speed, up_speed])
    del _SPEED_HIST[:-_SPEED_MAX]
    _OV_CACHE.update({"ts": now, "data": out})
    return out


# qB 里算「在做种」的状态（不含 pausedUP：暂停的不产生上传，计进去会虚高）
_SEEDING_STATES = ("uploading", "stalledUP", "queuedUP", "forcedUP")

# 「在下载」的状态。checkingDL / allocating 也算：它们马上就会开始传数据，
# 排除掉会让「下载中 2」在刚加种那一刻显示成 0，看起来像没加上。
_DOWNLOADING_STATES = ("downloading", "stalledDL", "metaDL", "queuedDL",
                       "forcedDL", "forcedMetaDL", "allocating", "checkingDL")

# 暂停态。qB 5.x 把 paused* 改名成了 stopped*，两个都得认（同一份代码要能
# 跑在两个大版本上，dev 和用户机器不一定同步升级）。
_PAUSED_STATES = ("pausedDL", "pausedUP", "stoppedDL", "stoppedUP")

# 引擎暂停过的种打这个 tag。qB 是唯一真相：brush.json 丢了、进程重启、
# 用户在 qB 里翻过，都能凭 tag 认出「这个种是我停的」，不会误伤用户手动暂停的。
HOLD_TAG = "brushpaused"
_hold_tag_ok = None      # None=还没试过；True/False = qB 这套接口能不能用


# ---------------------------------------------------------------- 对账
def _qb_brush_map():
    """qB 里 tag=brush 的全部种子 → (hash -> info, ok)。

    ok=False 表示**查询失败**，这一轮必须整轮放弃：把「qB 暂时不可达」当成
    「种子已被删」去清记录，就是 2026-11-04 那 9 条孤儿种子的成因之一。
    """
    if not _qb:
        return {}, False
    try:
        rows = json.loads(_qb.call("/api/v2/torrents/info?tag=brush") or "[]")
    except Exception:             # noqa: BLE001
        return {}, False
    if not isinstance(rows, list):
        return {}, False
    return {r["hash"]: r for r in rows if r.get("hash")}, True


def _hashes_arg(hashes):
    """qB 的 hashes 参数要的是 `h1|h2` 字符串。

    ★ 2026-11-29 踩坑：`_keep_claim` 传的是 `[h]` 列表，form-urlencode 之后变成
      `hashes=['abcd…']`，qB 认不出、**不报错也不生效**，于是 brush 标签永远摘不掉。
      标签没摘 → 种子仍在 `tag=brush` 里 → `_sync_records` 又把它当「失控种子」补回
      刷流列表 → 页面上「消失一下又冒出来」，而且「保留入库」按钮还挂着。
      统一在这里归一，调用方传列表 / 字符串都安全。
    """
    if isinstance(hashes, (list, tuple, set)):
        return "|".join(str(x) for x in hashes if x)
    return str(hashes or "")


def _qb_add_tags(hashes, tags):
    """追加 tag（不覆盖已有 tag）。qB 不认这套接口时返回 False，不影响主流程。"""
    hs = _hashes_arg(hashes)
    if not hs:
        return False
    try:
        _qb.call("/api/v2/torrents/addTags", {"hashes": hs, "tags": tags})
        return True
    except Exception:                 # noqa: BLE001
        return False


def _qb_remove_tags(hashes, tags):
    hs = _hashes_arg(hashes)
    if not hs:
        return False
    try:
        _qb.call("/api/v2/torrents/removeTags", {"hashes": hs, "tags": tags})
        return True
    except Exception:                 # noqa: BLE001
        return False


# ---------------------------------------------------------------- 保留（立刻转正 → 等入库）
# 用户 2026-11-24 的需求：刷流页看到想收的片，标一下「保留」，下完自动进影片库。
#
# 流程（用户 m24735 定稿，比最初那版多一步，也更贴近直觉）：
#
#   保留 ──► 立刻从刷流区挪走（变成普通下载）──► 等下完 ──► 入库中 ──► 已入库
#             （失败可重试）                    （失败可重试）
#
# 为什么「立刻挪」比「下完再挪」好：
#   * 用户的动作当场有结果：这条片立刻从「正在刷流」列表里消失，出现在保留卡片的
#     「已移出·下载中」，不用盯着进度猜它会不会被删；
#   * 挪走之后它当场不再占刷流配额、不再被免费期/配额/死种规则碰；
#   * 挪动是**同盘 rename**（qB 下载中也能做，只搬已有分片），秒级、不复制；
#   * 入库形态与「手动下载的片」完全一致：记录落在 downloads/<分类> 下，
#     移动 / 删除 / 集管理 / 对账 / Jellyfin 同步全都天然可用。
#
# 只允许同盘：跨盘 setLocation 是真正的复制（馒头免费种常在 50~76GB），既慢又翻倍
# 占空间。刷流在哪块盘，转正就落在那块盘的 downloads 下。
#
# 为什么不「原地入库」：organizer 的 `_is_entry_path()` 只认 downloads 之内的路径，
# 记录落在 brush 根下之后就再也无法移动/删除/集管理（F-20 那类 bug）。
KEEP_FILE = os.path.join(organizer.STATE_DIR, "brush_keep.json")
# claiming 还没挪走（会重试）→ downloading 已是普通下载 → ingesting 等扫描器入库
# → done 已入库；failed 重试多次仍失败（等用户点重试）；gone 种子被删
KEEP_STATES = ("claiming", "downloading", "ingesting", "done", "failed", "gone")
KEEP_MAX_TRIES = 5                      # 挪动连续失败这么多次就停下等用户重试
KEEP_MOVE_WAIT = float(os.environ.get("KEEP_MOVE_WAIT") or 20)   # 等 qB 改落点的上限（秒）
_keeps = {}      # hash -> {hash,cat,at,state,error,name,size,dest,at_state,tries}


def _keep_load():
    """读保留名单。坏形状一律自愈（一条坏记录不该让整个刷流起不来）。"""
    global _keeps
    try:
        with open(KEEP_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        print("[brush] 保留名单形状不对（%s），按空处理" % type(data).__name__,
              flush=True)
        return
    out = {}
    for k, v in data.items():
        if not isinstance(v, dict):
            continue
        h = str(v.get("hash") or k or "").strip().lower()
        cat = str(v.get("cat") or "").strip().strip("/")
        if not _HASH40.match(h) or not cat:
            continue
        st = str(v.get("state") or "claiming")
        # 老版本（2026-11-24 上午）用过 waiting/moving/moved，改个名继续用
        st = {"waiting": "claiming", "moving": "claiming", "moved": "ingesting"}.get(st, st)
        out[h] = {
            "hash": h,
            "cat": cat,
            "at": _num_or(v.get("at"), 0.0),
            "state": st if st in KEEP_STATES else "claiming",
            "error": str(v.get("error") or ""),
            "name": str(v.get("name") or ""),
            "size": int(_num_or(v.get("size"), 0)),
            "dest": str(v.get("dest") or ""),
            "at_state": _num_or(v.get("at_state"), 0.0),
            "tries": int(_num_or(v.get("tries"), 0)),
        }
    _keeps = out


def _keep_save():
    with _lock:
        snap = {h: dict(v) for h, v in _keeps.items()}
    _atomic_json(KEEP_FILE, snap)


def _keep_get(h):
    with _lock:
        return dict(_keeps.get(h) or {})


def keep_entries():
    """保留名单（给 status 用；进度/体积由 status 从 qB 补）。"""
    with _lock:
        return [dict(v) for v in _keeps.values()]


def _norm_p(p):
    """路径归一成「正斜杠、无尾斜杠」再比。

    ★ 为什么不用裸 `os.path.join`：宿主是 Windows、容器是 Linux，`os.path.join`
      在 Windows 上会给出 `\\`，而 qB 要的是容器内 POSIX 路径。比较两边必须用
      同一个归一函数，否则「明明一样的两条路径」永远判不等。
    """
    s = str(p or "").replace("\\", "/")
    s = os.path.normpath(s).replace("\\", "/") if s else ""
    return s.rstrip("/")


def _keep_disk_of(h, it, info):
    """这条刷流种落在哪块盘上（决定转正后去哪块盘的 downloads）。"""
    cands = [(info or {}).get("save_path"), (info or {}).get("content_path"),
             (it or {}).get("save_path"), (it or {}).get("dir")]
    for d in organizer.DISKS:
        root = _norm_p(disk_brush_root(d))
        for p in cands:
            q = _norm_p(p)
            if not q:
                continue
            if q == root or q.startswith(root + "/"):
                return d
    return None


def _qb_infos(hashes):
    """一次问 qB 要多个种子的状态（保留的种已经不在 tag=brush 里，得单独问）。
    qB 通信异常时返回 None（与「确实不在 qB 的空 dict {}」严格区分）。
    """
    hs = [h for h in hashes if h]
    if not hs:
        return {}
    try:
        rows = json.loads(_qb.call(
            "/api/v2/torrents/info?hashes=" + "|".join(hs)) or "[]")
    except Exception:            # noqa: BLE001
        return None
    if not isinstance(rows, list):
        return None
    return {r["hash"]: r for r in rows if isinstance(r, dict) and r.get("hash")}


def _keep_claim(h, it, info):
    """把一条刷流种**立刻**转正到「同一块盘」的 downloads/<cat>。

    顺序：建分类 → setCategory → setLocation → 等 qB 落点真的变了 → 摘 brush 标签
    → 从刷流记录里摘掉（它已经是普通下载了）。返回 (ok, error)。
    任何一步失败都**不动文件**、不摘标签（摘了会脱管），只记原因等下一轮重试。
    """
    kp = _keep_get(h)
    cat = kp.get("cat") or ""
    disk = _keep_disk_of(h, it, info)
    if not cat:
        return False, "保留名单里没有落点分类"
    if not disk:
        return False, "找不到这条种落在哪块盘上（可能已被移出 brush 目录）"
    dest = _norm_p(organizer.disk_dl_root(disk["id"]) + "/" + cat)
    # 落点目录先建出来：qB 的 setLocation 只是告诉它「搬到哪」，目录不存在时
    # 不同版本行为不一样（有的自己建、有的直接失败）。finder 挂的就是同一块盘，
    # 这里建一下最省事，也省得把「目录不存在」误报成「qB 拒绝移动」。
    try:
        os.makedirs(dest, exist_ok=True)
    except OSError as exc:
        return False, "建不了落点目录 %s（%s）" % (dest, exc)
    try:
        _qb.ensure_category(cat, disk["id"])
    except Exception:            # noqa: BLE001
        pass                     # 分类建不出来不阻塞：setLocation 才是关键
    try:
        _qb.call("/api/v2/torrents/setCategory", {"hashes": h, "category": cat})
        _qb.call("/api/v2/torrents/setLocation", {"hashes": h, "location": dest})
    except Exception as exc:     # noqa: BLE001
        return False, "qB 拒绝移动：%s: %s" % (type(exc).__name__, exc)
    # 等 qB 真的把落点改过来（同盘 rename 一般 1~2 秒，下载中的种只搬已有分片）
    info2 = info or {}
    save2 = ""
    tries = max(1, int(KEEP_MOVE_WAIT))
    for i in range(tries):
        info2 = _qb_info(h) or info2
        save2 = _norm_p(info2.get("save_path"))
        if save2 == dest:
            break
        if i + 1 < tries:
            time.sleep(1)
    if save2 != dest:
        return False, "落点没变过来（qB 仍指向 %s）" % (save2 or "未知位置")
    # 交出去：刷流从此不管它。★ 摘完必须回读确认 —— qB 对「认不出的 hashes」不报错，
    # 标签没摘掉就 pop 记录，下一轮 _sync_records 会把它当失控种子又补回来。
    tag_gone = False
    for i in range(3):
        _qb_remove_tags(h, "brush")
        info3 = _qb_info(h) or {}
        tags3 = [t.strip() for t in str(info3.get("tags") or "").split(",")]
        if "brush" not in tags3:
            tag_gone = True
            break
        time.sleep(0.5)
    if not tag_gone:
        return False, "qB 没摘掉 brush 标签（下一轮自动重试）"
    done_now = False
    try:
        done_now = float(info2.get("progress") or (info or {}).get("progress") or 0) >= 0.999
    except (TypeError, ValueError):
        done_now = False
    with _lock:
        cur = _keeps.get(h)
        if cur:
            cur.update(state="ingesting" if done_now else "downloading",
                       dest=dest, error="", tries=0, at_state=time.time())
            cur["name"] = cur.get("name") or info2.get("name") or it.get("name") or ""
            cur["size"] = int(_num_or(info2.get("size"), cur.get("size") or 0))
        _state["items"].pop(h, None)   # 不再是刷流种：不占配额、不进刷流列表
    _keep_save()
    _save()
    _log("保留：已从刷流移出，%s → %s（同盘移动，不复制）"
         % ("已下完等待自动入库" if done_now else "转为普通下载", cat))
    return True, ""


_ARCHIVE_TV_RE = re.compile(
    r"(?:S\d{1,2}(?:E\d{1,3})?|Season\s*\d+|第\s*[0-9一二三四五六七八九十]+\s*季|全\s*\d+\s*集|Complete\.?Series)",
    re.I,
)
_ARCHIVE_VIDEO_RE = re.compile(
    r"(?:2160p|1080p|720p|4K|UHD|BluRay|Blu-Ray|REMUX|WEB-DL|WEBRip|x264|x265|HEVC|H\.?264|H\.?265|HDR)",
    re.I,
)


def _is_archive_mode():
    return str(_cfg.get("brush_mode") or "recycle").strip().lower() == "archive"


def _resolve_archive_cat(it, info=None):
    """为「刷流并入库」模式推导默认入库分类（保证命中 organizer 已注册分类）。"""
    try:
        reg = organizer.cats() or []
    except Exception:            # noqa: BLE001
        reg = []
    if not reg:
        reg = ["movies", "tv", "adult", "other"]
    reg_set = set(reg)

    name = str((it or {}).get("name") or (info or {}).get("name") or "").strip()
    mode = str((it or {}).get("mode") or "normal").strip().lower()
    cat_path = str((it or {}).get("cat_path") or "").strip().strip("/")
    cat_key = str((it or {}).get("cat_key") or "").strip().strip("/")

    cands = []
    if cat_path:
        cands.append(cat_path)
    if cat_key:
        cands.append(cat_key)

    if mode == "adult" or cat_key == "adult" or cat_path.startswith("adult/"):
        try:
            leaf = organizer.classify_adult_leaf(name, "")
            if leaf:
                cands.append(f"adult/{leaf}")
        except Exception:        # noqa: BLE001
            pass
        dsub = str(getattr(organizer, "ADULT_DEFAULT_SUB", "") or "").strip("/")
        if dsub:
            cands.append(f"adult/{dsub}")
        cands.append("adult")
    else:
        if _ARCHIVE_TV_RE.search(name):
            cands.append("tv")
        elif _ARCHIVE_VIDEO_RE.search(name):
            cands.append("movies")
        cands.append("other")

    for c in cands:
        if c in reg_set:
            return c
    if "other" in reg_set:
        return "other"
    return reg[0]


def keep_mark(h, cat, auto_archive=False):
    """标记「保留」：**立刻**从刷流区挪进「同一块盘」的 downloads/<cat>。

    返回 (code, payload)。可以在一加进刷流就标（用户：一下载就能标）。
    """
    h = (h or "").strip().lower()
    if not _HASH40.match(h):
        return 400, {"ok": False, "error": "种子哈希格式不对"}
    cat = (cat or "").strip().strip("/")
    if not cat:
        return 400, {"ok": False, "error": "先选一个落点分类"}
    try:
        reg = organizer.cats()
    except Exception:            # noqa: BLE001
        reg = []
    if cat not in reg:
        return 400, {"ok": False,
                     "error": "没有这个分类：%s（先在下拉里新建一个）" % cat}
    it = _state["items"].get(h) or {}
    info = _qb_info(h) or {}
    if not it and not info:
        return 404, {"ok": False, "error": "这条不在刷流记录里（可能已经被删了）"}
    disk = _keep_disk_of(h, it, info)
    if not disk:
        return 409, {"ok": False,
                     "error": "找不到这条种落在哪块盘的 brush 目录，先让它出现在列表里再标"}
    prev = _keep_get(h)
    if auto_archive and prev and prev.get("state") in ("claiming", "downloading", "ingesting", "done"):
        # 并发幂等保护：已在转正队列中，不重复触发 _keep_claim
        return 200, {"ok": True, "keep": prev}
    with _lock:
        _keeps[h] = {
            "hash": h,
            "cat": cat,
            "at": prev.get("at") or time.time(),
            "state": "claiming",
            "error": "",
            "name": it.get("name") or info.get("name") or "",
            "size": int(_num_or(info.get("size") or it.get("size"), 0)),
            "dest": _norm_p(organizer.disk_dl_root(disk["id"]) + "/" + cat),
            "at_state": time.time(),
            "tries": 0,
            "auto_archive": bool(auto_archive or prev.get("auto_archive")),
        }
    _keep_save()
    ok, err = _keep_claim(h, it, info)
    if not ok:
        with _lock:
            cur = _keeps.get(h)
            if cur:
                cur.update(state="claiming", error=err, tries=1, at_state=time.time())
        _keep_save()
        _log("保留：还没挪走（%s），下一轮重试" % err)
        return 200, {"ok": True, "keep": _keep_get(h), "note": err}
    return 200, {"ok": True, "keep": _keep_get(h)}


def _auto_archive_item(h, it, info):
    """「刷流并入库」模式：下载完成后自动按默认分类转正入库（同盘零拷贝，qB 继续做种）。"""
    cat = _resolve_archive_cat(it, info)
    code, payload = keep_mark(h, cat, auto_archive=True)
    if code == 200:
        _log("自动入库：%s → %s（同盘零拷贝转正，继续做种）"
             % (str((it or {}).get("name") or (info or {}).get("name") or h)[:40], cat))
        return 1
    _log("自动入库跳过：%s（%s）"
         % (str((it or {}).get("name") or h)[:36], (payload or {}).get("error") or code))
    return 0


def keep_unmark(h):
    h = (h or "").strip().lower()
    with _lock:
        cur = _keeps.pop(h, None)
    if not cur:
        return 404, {"ok": False, "error": "这条没有标记保留"}
    _keep_save()
    _log("取消保留：%s" % (cur.get("name") or h)[:40])
    return 200, {"ok": True}


def _reconcile_keeps(alive):
    """自愈：已转正（downloading/ingesting/done）的保留种不许再留在刷流区。

    历史上标签没摘掉（见 `_hashes_arg`）会留下「既在保留队列、又在刷流列表」的脏数据：
    这里每轮对账时把它们从刷流记录里摘掉，并补摘 qB 上残留的 brush 标签。
    """
    if not _keeps:
        return 0
    fixed = 0
    for h, kp in list(_keeps.items()):
        if kp.get("state") not in ("downloading", "ingesting", "done"):
            continue
        dirty = False
        with _lock:
            if h in _state["items"]:
                _state["items"].pop(h, None)
                dirty = True
        if h in (alive or {}):
            _qb_remove_tags(h, "brush")
            dirty = True
        if dirty:
            fixed += 1
    if fixed:
        _save()
        _log("对账：%d 条已转正的保留种从刷流区摘出" % fixed)
    return fixed


def _keep_tick(alive=None):
    """一轮保留处理：没挪走的重试挪 → 等下载 → 等扫描器入库。返回动作条数。

    ★ 与 clean() 分开跑：刷流开关关掉时 clean() 冻结，但**保留的种要照常走完**
      （用户明确「永远等，除非我手动删」）。
    """
    if not _qb or not _keeps:
        return 0
    now = time.time()
    with _lock:
        pending = [h for h, kp in list(_keeps.items())
                   if kp.get("state") in ("claiming", "downloading", "ingesting")]
    if not pending:
        return 0
    infos = _qb_infos(pending)
    if infos is None:
        # qB 通信短暂失败：绝不误判为 gone，静默等下一轮
        return 0
    acted = 0
    for h in pending:
        kp = _keep_get(h)
        state = str(kp.get("state") or "claiming")
        info = infos.get(h) or {}
        if not info:
            # qB 里没有这个种：被删了（用户手动删 / 种子坏了）→ 不再无限等
            with _lock:
                cur = _keeps.get(h)
                if cur:
                    cur.update(state="gone", at_state=now,
                               error="种子已不在 qB（被删了？）")
            _keep_save()
            continue
        try:
            prog = float(info.get("progress") or 0)
        except (TypeError, ValueError):
            prog = 0.0
        if state == "claiming":
            it = _state["items"].get(h) or {}
            ok, err = _keep_claim(h, it, info)
            acted += 1
            if not ok:
                t = int(kp.get("tries") or 0) + 1
                with _lock:
                    cur = _keeps.get(h)
                    if cur:
                        cur.update(state="failed" if t >= KEEP_MAX_TRIES else "claiming",
                                   error=err, tries=t, at_state=now)
                _keep_save()
                _log("保留：转正失败（第 %d 次）：%s" % (t, err))
            continue
        if state == "downloading":
            with _lock:                    # 顺手刷新展示字段
                cur = _keeps.get(h)
                if cur:
                    cur["size"] = int(_num_or(info.get("size"), cur.get("size") or 0))
                    cur["name"] = cur.get("name") or info.get("name") or ""
            if prog >= 0.999:
                with _lock:
                    cur = _keeps.get(h)
                    if cur:
                        cur.update(state="ingesting", at_state=now)
                _keep_save()
                _log("保留：已下完，等扫描器入库：%s" % str(kp.get("name") or h)[:40])
            continue
        if state == "ingesting":
            try:
                hit = organizer.find_keys_by_hash([h])
            except Exception:              # noqa: BLE001
                hit = []
            if hit:
                with _lock:
                    cur = _keeps.get(h)
                    if cur:
                        cur.update(state="done", error="", at_state=now)
                _keep_save()
                _log("保留完成，已入库：%s" % str(kp.get("name") or h)[:40])
            continue
    return acted


# ---------------------------------------------------------------- Tracker 出口合规检测（防 TUN/代理白刷）
_NET_TTL = float(os.environ.get("BRUSH_NETCHECK_TTL", "180"))
_NET_LOCK = threading.RLock()
_NET_BUSY = False
_NET_CACHE = {
    "ok": False,
    "checked_at": 0.0,
    "ip": "",
    "loc": "",
    "colo": "",
    "target": "",
    "error": "",
}


def _tracker_edge_ips():
    """读取本机钉死的馒头 Tracker 边缘 IP 列表（来自 TRACKER_EDGE_IPS / MTEAM_TRACKER_IP*）。"""
    raw = (os.environ.get("TRACKER_EDGE_IPS") or "").strip()
    ips = []
    for part in raw.replace(";", ",").split(","):
        p = part.strip()
        if p and p not in ips:
            ips.append(p)
    for k in ("MTEAM_TRACKER_IP1", "MTEAM_TRACKER_IP2"):
        v = (os.environ.get(k) or "").strip()
        if v and v not in ips:
            ips.append(v)
    return ips


def _probe_cf_trace(host_or_ip, sni="tracker.m-team.cc", timeout=5.0):
    """直连目标 IP/域名请求 Cloudflare /cdn-cgi/trace，返回解析后的键值 dict。

    纯 CF 边缘应答，不碰 M-Team 后端，不耗任何 API 额度。
    """
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    raw_sock = None
    sock = None
    try:
        raw_sock = socket.create_connection((host_or_ip, 443), timeout=timeout)
        raw_sock.settimeout(timeout)
        sock = ctx.wrap_socket(raw_sock, server_hostname=sni)
        req = (
            f"GET /cdn-cgi/trace HTTP/1.1\r\n"
            f"Host: {sni}\r\n"
            f"User-Agent: CinemaHub-NetCheck/1.0\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        sock.sendall(req)
        chunks = []
        total = 0
        while total < 16384:
            buf = sock.recv(4096)
            if not buf:
                break
            chunks.append(buf)
            total += len(buf)
        text = b"".join(chunks).decode("utf-8", "replace")
    finally:
        for s in (sock, raw_sock):
            if s is not None:
                try:
                    s.close()
                except Exception:      # noqa: BLE001
                    pass
    body = text.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in text else text
    out = {}
    for line in body.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    if not out.get("ip") or not out.get("loc"):
        raise RuntimeError("trace 响应缺少 ip/loc")
    return out


def _net_view(qb_conn=""):
    """基于当前缓存拼出给前端/守护用的视图（不触发网络请求）。"""
    edge_ips = _tracker_edge_ips()
    expect = str(_cfg.get("expect_loc") or "CN").strip().upper()
    with _NET_LOCK:
        c = dict(_NET_CACHE)
    loc = str(c.get("loc") or "").strip().upper()
    ok = bool(c.get("ok"))
    suspect = bool(ok and expect and loc and loc != expect)
    guard_on = bool(_cfg.get("proxy_guard", True))
    return {
        "ok": ok,
        "checked_at": int(c.get("checked_at") or 0),
        "ip": str(c.get("ip") or ""),
        "loc": loc,
        "colo": str(c.get("colo") or ""),
        "target": str(c.get("target") or ""),
        "edge_ips": edge_ips,
        "expect_loc": expect,
        "proxy_guard": guard_on,
        "proxy_suspect": suspect,
        "guard_active": bool(suspect and guard_on),
        "qb_conn": str(qb_conn or ""),
        "error": str(c.get("error") or ""),
    }


def _proxy_blocked():
    """是否正处于「检测到代理出口且开启了代理保护」的拦截态。"""
    return bool(_net_view().get("guard_active"))


def netcheck(force=False):
    """检测馒头 Tracker 实际看到的出口 IP / 国家地区。默认带 180 秒缓存。"""
    now = time.time()
    with _NET_LOCK:
        cached_ok = bool(
            not force and _NET_CACHE["checked_at"] and now - _NET_CACHE["checked_at"] < _NET_TTL
        )
    if cached_ok:
        return _net_view()
    targets = _tracker_edge_ips() + ["tracker.m-team.cc"]
    last_err = ""
    hit = None
    hit_target = ""
    for tgt in targets:
        try:
            hit = _probe_cf_trace(tgt)
            hit_target = tgt
            break
        except Exception as exc:      # noqa: BLE001
            last_err = f"{tgt}: {type(exc).__name__}: {exc}"
    prev_guard = _proxy_blocked()
    with _NET_LOCK:
        if hit:
            _NET_CACHE.update({
                "ok": True,
                "checked_at": time.time(),
                "ip": hit.get("ip", ""),
                "loc": str(hit.get("loc") or "").upper(),
                "colo": hit.get("colo", ""),
                "target": hit_target,
                "error": "",
            })
        else:
            _NET_CACHE.update({
                "ok": False,
                "checked_at": time.time(),
                "error": last_err or "探测失败",
            })
    view = _net_view()
    cur_guard = bool(view.get("guard_active"))
    if cur_guard != prev_guard:
        if cur_guard:
            _log(f"代理出口警告：馒头 Tracker 出口变为 {view['loc']} ({view['ip']})，已触发自动保护")
        elif view["ok"]:
            _log(f"出口恢复直连：馒头 Tracker 出口已恢复为 {view['loc']} ({view['ip']})")
        try:
            _apply_engine_switch()
        except Exception:      # noqa: BLE001
            pass
    return view


def _netcheck_bg():
    """非阻塞后台刷新（避免 /api/brush/status 卡在网络探测上）。"""
    global _NET_BUSY
    now = time.time()
    with _NET_LOCK:
        if _NET_BUSY:
            return
        if _NET_CACHE["checked_at"] and now - _NET_CACHE["checked_at"] < _NET_TTL:
            return
        _NET_BUSY = True

    def _run():
        global _NET_BUSY
        try:
            netcheck(force=True)
        except Exception:      # noqa: BLE001
            pass
        finally:
            with _NET_LOCK:
                _NET_BUSY = False

    threading.Thread(target=_run, name="brush-netcheck", daemon=True).start()


def _apply_engine_switch(alive=None):
    """把 qB 里刷流种的「跑 / 停」收敛到当前开关状态。

    ★ 开关语义是**一关全停**，不是「别再招新种」：

        开 → 恢复引擎暂停过的种，clean() 与 _auto_fill() 正常跑
        关 → 没下完的全部 pause；**已完成的一个都不动，继续做种上传**

    这正是用户要的「停止刷流 = 暂停所有下载，已下载好的内容上传不受影响」。
    旧版只挡住 `_auto_fill()`，qB 里跑到一半的种照样全速下载，`clean()` 还
    照常到期删种删文件 —— 两条都和这个语义相反。

    收敛式而不是事件式：进程重启、手改 brush.json、在 qB 里手动动过，下一轮
    都会纠回来，不依赖「上次是谁按的开关」。
    """
    global _hold_tag_ok
    if not _qb:
        return {"paused": 0, "resumed": 0, "held": 0}
    if alive is None:
        alive, ok = _qb_brush_map()
        if not ok:
            return {"paused": 0, "resumed": 0, "held": 0}
    proxy_blk = _proxy_blocked()
    on = bool(_cfg.get("enabled")) and not proxy_blk
    now = time.time()
    can_pause, can_resume, held = [], [], []
    for h, info in alive.items():
        try:
            prog = float(info.get("progress") or 0)
        except (TypeError, ValueError):
            prog = 0.0
        st = str(info.get("state") or "")
        is_paused = st in _PAUSED_STATES
        mine = HOLD_TAG in [t.strip() for t in str(info.get("tags") or "").split(",")]
        if on:
            # 开机：只恢复「引擎自己停的」。有 tag 机制时，用户手动暂停的刷流种
            # 一律不碰（他会以为机器把他暂停的种偷偷放开了）。
            if not is_paused:
                continue
            if _hold_tag_ok and not mine:
                continue
            it = _state["items"].get(h) or {}
            fe = it.get("free_end")
            if prog < 0.999 and fe and now >= float(fe) - FREE_STOP_BUFFER_SEC:
                # 免费期已过或不足 5 分钟：恢复下载就是全额计费。保持暂停，
                # 让用户自己决定（页面上标「免费已过」，可删可去 qB 手动放开）。
                held.append(h)
                continue
            can_resume.append(h)
        else:
            # 关机：没下完的全停。已完成的（progress≥99.9%）绝不动 —— 它们
            # 正在做种上传，暂停就等于掐掉用户要保留的那部分。
            # ★ 标了「保留」的种也不停：用户要的是「这部片我要」，关刷流不等于
            #   放弃它（他的原话是「永远等，除非我手动删」）。
            if is_paused or prog >= 0.999 or h in _keeps:
                continue
            can_pause.append(h)

    out = {"paused": 0, "resumed": 0, "held": len(held)}
    if can_pause:
        hs = "|".join(can_pause)
        if _qb.pause(hs):
            if _hold_tag_ok is None:
                _hold_tag_ok = _qb_add_tags(hs, HOLD_TAG)
            elif _hold_tag_ok:
                _qb_add_tags(hs, HOLD_TAG)
            out["paused"] = len(can_pause)
            _log(f"停止刷流：暂停 {len(can_pause)} 个未下完的种"
                 f"（已完成的不动，继续做种）")
    if can_resume:
        hs = "|".join(can_resume)
        if _qb.resume(hs):
            _qb_remove_tags(hs, HOLD_TAG)
            out["resumed"] = len(can_resume)
            _log(f"恢复刷流：继续下载 {len(can_resume)} 个种")
    dirty = False
    for h in held:
        it = _state["items"].get(h)
        if it is not None and it.get("hold") != "free_over":
            it["hold"] = "free_over"
            dirty = True
    for h in can_resume:
        it = _state["items"].get(h)
        if it is not None and it.pop("hold", None) is not None:
            dirty = True
    if held:
        _log(f"恢复刷流：{len(held)} 个种免费期已过，保持暂停（再下要全额计费）")
    if dirty:
        _save()
    return out


def _sync_records(alive, dry=False):
    """把「qB 里有 tag=brush、记录里却没有」的种子补回记录。返回补回的种子名列表。

    只要记录被移出过一次（历史 bug / 手动改 json / 状态文件丢了），`add()`
    就再也管不到它：不占配额统计、不会到期清理、页面上也看不到。所以每轮
    清理前先对一次账，比事后人工收拾便宜得多。
    `dry=True` 只统计不写入（对账预览用）。
    """
    if not alive:
        return []
    names = []
    for h, r in alive.items():
        if h in _state["items"]:
            continue
        if h in _keeps:
            # ★ 已标「保留」的种已经转正成普通下载：qB 下载中的分片还躺在 brush 目录
            #   （content_path 仍指向 brush 根），不能再当「失控种子」补回刷流列表。
            continue
        save = (r.get("save_path") or "").replace("\\", "/")
        content = (r.get("content_path") or "").replace("\\", "/")
        if not _on_brush_root(save) and not _on_brush_root(content):
            continue
        top = _top_entry(save, content)
        try:
            size = int(r.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        names.append(r.get("name") or h)
        if dry:
            continue
        try:
            prog_sync = float(r.get("progress") or 0.0)
        except (TypeError, ValueError):
            prog_sync = 0.0
        with _lock:
            _state["items"][h] = {
                "tid": "", "name": r.get("name") or h, "size": size,
                "save_path": os.path.join(save, top) if top else content,
                "dir": save, "added": float(r.get("added_on") or time.time()),
                # Fail-Closed：对账补回的未完成种子无法确认免费截止时间，立置当前时间触发免费止损，
                # 防止丢失记录后偷跑计费下载量；已完成在做种的种子保持 None 不误删
                "free_end": None if prog_sync >= 0.999 else time.time(),
                "mode": "normal", "by": "sync",
            }
    if names and not dry:
        _save()
        _log(f"对账补回 {len(names)} 个失控种子（qB 有、记录没有）")
    return names


def _is_dead(it, info, now):
    """死种判定（2026-11-06）：加入超过「宽限期」且「判死阈值」、progress 仍 0%、
    当前 0 速、无可用分片 → 判死删除。

    宽限期保护「刚发布还没出源」的正常种不被误删。死种的定义是「没人做种的
    断种」——seeders=0 的种 availability=0（一个分片都拿不到），加入后只会 0 速
    白占槽位 + 磁盘。判死阈值 `dead_after_h` 恒大于宽限 `dead_grace_h`。
    """
    added = float(it.get("added") or 0)
    age_h = (now - added) / 3600.0 if added > 0 else 0.0
    # ★ 暂停中的种绝不判死：`_apply_engine_switch` 一停就把未下完的 pause，
    #   它们的 dlspeed 必然是 0、availability 也会跟着掉 —— 不排除的话，
    #   停止刷流满 dead_after_h 小时，这批种会被「死种清理」删种删文件，
    #   等于把「暂停」做成了「缓刑 6 小时」。
    if str(info.get("state") or "") in _PAUSED_STATES:
        return False
    try:
        progress = float(info.get("progress") or 0)
        dlspeed = float(info.get("dlspeed") or 0)
        avail = float(info.get("availability") or 0)
    except (TypeError, ValueError):
        return False
    return (age_h > float(_cfg["dead_grace_h"])
            and age_h > float(_cfg["dead_after_h"])
            and progress < 0.001
            and dlspeed <= 0
            and avail <= 0.05)


def _is_bonus_dl_stall(it, info, now):
    """刷时魔专属下载期 0 速/断源快筛（严格仅作用于未下完种子，下完转做种后绝不触发）。

    - 冷启动无源（15 分钟）：加入 >= 15 分钟、进度 < 1% 且下载速度 < 10 KB/s → 立刻放弃腾槽；
    - 半路断源（30 分钟）：进度 < 95% 时连续 30 分钟下载速度 < 20 KB/s → 放弃腾槽换下一颗。
    """
    if str(info.get("state") or "") in _PAUSED_STATES:
        return False, ""
    try:
        progress = float(info.get("progress") or 0)
        dlspeed = float(info.get("dlspeed") or 0)
    except (TypeError, ValueError):
        return False, ""
    if progress >= 0.999:
        it.pop("bonus_stall_since", None)
        return False, ""
    added = float(it.get("added") or 0)
    age_s = (now - added) if added > 0 else 0.0
    # 1. 冷启动 15 分钟仍 <1% 且 <10 KB/s
    if age_s >= 15 * 60 and progress < 0.01 and dlspeed < 10 * 1024:
        return True, "刷时魔冷启动无源（15分钟<1%且0速，已拉黑7天）"
    # 2. 半路断源：进度 < 95% 且连续 30 分钟 < 20 KB/s
    if progress < 0.95 and dlspeed < 20 * 1024:
        since = float(it.get("bonus_stall_since") or 0)
        if since <= 0:
            it["bonus_stall_since"] = now
        elif (now - since) >= 30 * 60:
            return True, "刷时魔下载断源（30分钟<20KB/s，已拉黑7天）"
    else:
        it.pop("bonus_stall_since", None)
    return False, ""


# 高产保护阈值（>= 200 KB/s 的刷流种受保护，不因到期或抢占被提前踢掉）
_HIGH_UP_PROTECT_BPS = 200 * 1024
# 低产淘汰阈值（< 50 KB/s 视为低产）
_LOW_UP_STALE_BPS = 50 * 1024


def _is_low_yield_stale(it, info, now):
    """循环刷流「低产换血」判定（已下完做种 + 开启 fast_evict_stale 时的无 Peer 快速换血与下载期红海止损）。

    - 正在高速上传（>= 50 KB/s）的种立即清零低速计时，坚决留住；
    - 已做种 >= 2 小时且连续 30 分钟上传 < 50 KB/s → 低产淘汰；
    - 开启 fast_evict_stale 时：
        · 已做种 >= 45 分钟、几乎无人下载（num_incomplete <= 1）且上传 < 15 KB/s 持续 10 分钟 → 提前换血；
        · 下载中（5% ~ 85%）、已加入 >= 45 分钟、已彻底沦为红海（做种 >= 25 且做种 > 下载 × 2）且上传 < 30 KB/s 持续 15 分钟 → 提前止损让槽；
    - 兜底（重启后首轮）：已做种 >= 6 小时且上传 < 20 KB/s，或做种 >= 4 小时且红海比 >= 15 且上传 < 20 KB/s → 立刻换血。
    """
    if str(info.get("state") or "") in _PAUSED_STATES:
        return False
    try:
        progress = float(info.get("progress") or 0)
        seeding = float(info.get("seeding_time") or 0)
        dlspeed = float(info.get("dlspeed") or 0)
        upspeed = float(info.get("upspeed") or 0)
        seeds = int(info.get("num_complete") or 0)
        leech = int(info.get("num_incomplete") or 0)
    except (TypeError, ValueError):
        return False
    fast = bool(_cfg.get("fast_evict_stale", True))
    if progress < 0.999:
        it.pop("low_up_since", None)
        it.pop("no_peer_since", None)
        # 下载期红海/龟速占槽止损（仅 fast_evict_stale 开启且非并入库模式，且进度在 5%~85% 之间）
        if fast and 0.05 <= progress < 0.85:
            added = float(it.get("added") or 0)
            age_s = (now - added) if added > 0 else 0.0
            is_red_sea = (age_s >= 45 * 60 and seeds >= 25 and seeds > max(1, leech) * 2 and upspeed < 30 * 1024)
            # 龟速占槽止损：加入 >= 30 分钟、进度 < 80%、下载 < 500 KB/s 且上传 < 50 KB/s 持续 15 分钟 → 腾槽拉新热种
            is_slow_stall = (age_s >= 30 * 60 and progress < 0.80 and dlspeed < 500 * 1024 and upspeed < 50 * 1024)
            if is_red_sea or is_slow_stall:
                since = float(it.get("dl_red_since") or 0)
                if since <= 0:
                    it["dl_red_since"] = now
                elif (now - since) >= 900:
                    return True
            else:
                it.pop("dl_red_since", None)
        else:
            it.pop("dl_red_since", None)
        return False

    it.pop("dl_red_since", None)
    if upspeed >= _LOW_UP_STALE_BPS:
        it["low_up_since"] = 0.0
        it.pop("no_peer_since", None)
        return False
    # 无 Peer 快速换血：已做种 >= 45 分钟、几乎无下载者且上传 < 15 KB/s 持续 10 分钟
    if fast and seeding >= 45 * 60 and leech <= 1 and upspeed < 15 * 1024:
        np_since = float(it.get("no_peer_since") or 0)
        if np_since <= 0:
            it["no_peer_since"] = now
        elif (now - np_since) >= 600:
            return True
    else:
        it.pop("no_peer_since", None)

    low_since = float(it.get("low_up_since") or 0)
    if low_since <= 0:
        it["low_up_since"] = now
        low_since = now
    if seeding < 2 * 3600:
        return False
    if (now - low_since) >= 1800:
        return True
    if seeding >= 6 * 3600 and upspeed < 20 * 1024:
        return True
    if seeding >= 4 * 3600 and upspeed < 20 * 1024 and seeds >= 30 and (seeds / float(max(1, leech))) >= 15.0:
        return True
    return False


def _reannounce_tick(alive, now=None):
    """模块 A：新刷流种加入 90s 后首发补汇报 + 下载期持续低速安全补汇报（每 20 分钟最多 1 次，单种额外上限 2 次）。"""
    if not _cfg.get("auto_reannounce", True) or not _qb or not alive:
        return 0
    now = time.time() if now is None else now
    fired = 0
    dirty = False
    with _lock:
        snap = list(_state["items"].items())
    for h, it in snap:
        if not isinstance(it, dict):
            continue
        info = alive.get(h)
        if not info or str(info.get("state") or "") in _PAUSED_STATES:
            continue
        try:
            prog = float(info.get("progress") or 0)
            n_seeds = int(info.get("num_seeds") or 0)
            n_leechs = int(info.get("num_leechs") or 0)
            dl_spd = int(info.get("dlspeed") or 0)
            up_spd = int(info.get("upspeed") or 0)
        except (TypeError, ValueError):
            continue
        if prog >= 0.999:
            if not it.get("reannounced"):
                it["reannounced"] = True
                dirty = True
            continue

        added = float(it.get("added") or 0)
        age_s = (now - added) if added > 0 else 0.0
        peers_conn = n_seeds + n_leechs

        # 1) 首发 90s 安全补汇报
        if not it.get("reannounced"):
            if added <= 0 or age_s > 600:
                it["reannounced"] = True
                dirty = True
            elif age_s >= 90:
                if peers_conn <= 2 or (dl_spd < 200 * 1024 and up_spd < 100 * 1024):
                    try:
                        _qb.call("/api/v2/torrents/reannounce", {"hashes": h})
                        fired += 1
                        it["last_reannounce_at"] = now
                        _log("首发补汇报：%s（加入 %ds，当前连入 %d Peer）"
                             % (str(it.get("name") or h)[:36], int(age_s), peers_conn))
                    except Exception:      # noqa: BLE001
                        pass
                it["reannounced"] = True
                dirty = True
            continue

        # 2) 下载期低速自动补汇报（每 20 分钟最多 1 次，单种额外最多 2 次，帮 NAT/firewalled 刷新可连 Peer）
        slow_cnt = int(it.get("slow_reannounce_cnt") or 0)
        last_ra = float(it.get("last_reannounce_at") or added or 0)
        if slow_cnt < 2 and age_s >= 1200 and (now - last_ra) >= 1200 and dl_spd < 500 * 1024:
            try:
                _qb.call("/api/v2/torrents/reannounce", {"hashes": h})
                fired += 1
                it["slow_reannounce_cnt"] = slow_cnt + 1
                it["last_reannounce_at"] = now
                dirty = True
                _log("低速下载补汇报（%d/2）：%s（当前 %.2f MB/s，连入 %d Peer）"
                     % (slow_cnt + 1, str(it.get("name") or h)[:34], dl_spd / 1048576.0, peers_conn))
            except Exception:      # noqa: BLE001
                pass
    if dirty:
        _save()
    return fired


def _stop_free_expired(h, it, reason, drop_item=True):
    """免费期不足 5 分钟仍未下完时的三段式防计费止损：
      1. 趁仍在活动态先触发一次 reannounce 把已下免费流量结清给 Tracker（暂停后 libtorrent 不会汇报）；
      2. 立即 pause 止血（哪怕后续删种因 qB 瞬时超时失败，也不会多下 1 字节）；
      3. drop_item=True 时执行删种删文件；若删种失败或冻结模式仅暂停，则标记 hold='free_over'。
    """
    global _hold_tag_ok
    paused_ok = False
    if _qb:
        try:
            _qb.call("/api/v2/torrents/reannounce", {"hashes": h})
        except Exception:      # noqa: BLE001
            pass
        try:
            _qb.pause(h)
            paused_ok = True
        except Exception as exc:      # noqa: BLE001
            _log(f"免费止损暂停失败（{str((it or {}).get('name') or h)[:32]}）：{type(exc).__name__}: {exc}")
    if drop_item:
        try:
            dropped = _drop(h, reason, already_paused=paused_ok)
        except TypeError:
            dropped = _drop(h, reason)
        if dropped:
            return 1
        if paused_ok:
            if _hold_tag_ok is None:
                _hold_tag_ok = _qb_add_tags(h, HOLD_TAG)
            elif _hold_tag_ok:
                _qb_add_tags(h, HOLD_TAG)
            if isinstance(it, dict) and it.get("hold") != "free_over":
                it["hold"] = "free_over"
                _save()
            _log(f"免费止损已先暂停止血（删种将在下轮重试）：{str((it or {}).get('name') or h)[:40]}")
            return 1
        return 0
    if paused_ok:
        if _hold_tag_ok is None:
            _hold_tag_ok = _qb_add_tags(h, HOLD_TAG)
        elif _hold_tag_ok:
            _qb_add_tags(h, HOLD_TAG)
        if isinstance(it, dict) and it.get("hold") != "free_over":
            it["hold"] = "free_over"
            _save()
        _log(f"免费止损强制暂停（{reason}）：{str((it or {}).get('name') or h)[:40]}")
        return 1
    return 0


def clean():
    """一轮清理。返回动作条数。

    ★ 开关关着时**只对账、不删任何东西**（`frozen`）。旧版关着也照跑全部删除
      规则，于是「停止刷流」之后做种满 keep_hours 的种仍会被删种删文件 ——
      和用户要的「已下载好的内容、上传部分不受影响」正好相反。
      脱管记录（qB 里已经没有的种）照样清掉：那是记录同步，不碰磁盘。
    """
    if not _qb:
        return 0
    # ★ 一次批量拉取，不再逐个 hash 查：单次查询抖动会被当成「种子已被删」，
    #   从而把记录清掉（9 条孤儿种子的一半成因）。查询失败就整轮放弃。
    alive, ok = _qb_brush_map()
    if not ok:
        # ★ 只写日志不够：status 上的 error 才是用户能看见的那一格。
        #   2026-11-20 排查「刷流没启动」时，qB 断连和「候选池空」在页面上长得一样。
        _state["error"] = _QB_DOWN_MSG
        _log("qB 不可达，本轮跳过（不动记录、不删文件）")
        return 0
    if (_state.get("error") or "") == _QB_DOWN_MSG:
        _state["error"] = ""            # qB 回来了，把上一轮的原因清掉
    _reconcile_keeps(alive)
    _sync_records(alive)
    now = time.time()
    frozen = (not _cfg.get("enabled")) or _proxy_blocked()
    archive_mode = _is_archive_mode()
    if not frozen:
        _reannounce_tick(alive, now=now)
    keep_sec = float(_cfg["keep_hours"]) * 3600
    acted = 0
    for h, it in list(_state["items"].items()):
        if not isinstance(it, dict):
            with _lock:
                _state["items"].pop(h, None)
            continue
        info = alive.get(h)
        if not info:
            with _lock:
                _state["items"].pop(h, None)
            _save()
            _log(f"记录里的种已不在 qB：{(it.get('name') or h)[:40]}")
            continue
        # 顺手同步真实体积（加种时可能只是估算）
        try:
            real = int(info.get("size") or 0)
            if real and abs(real - int(it.get("size") or 0)) > 1024 ** 2:
                it["size"] = real
        except (TypeError, ValueError):
            pass
        try:
            cur = round(float(info.get("dlspeed") or 0) / 1048576.0, 2)
            it["dl_mbps"] = cur
            it["dl_peak"] = max(float(it.get("dl_peak") or 0), cur)
        except (TypeError, ValueError):
            pass
        progress = float(info.get("progress") or 0)
        seeding = float(info.get("seeding_time") or 0)
        free_end = it.get("free_end")
        # ★ 标了「保留」的种一条删除规则都不适用：免费期过了也要继续下、
        #   做种到期也不删（用户要求「永远做种，直到我手动删」）。
        #   转正成功时会摘掉 brush 标签并移出记录，之后这里根本不认识它。
        if h in _keeps:
            continue
        try:
            free_end_f = float(free_end) if free_end is not None else None
        except (TypeError, ValueError):
            free_end_f = None
        if frozen:
            # 停机/代理冻结期间不删文件；但若未保留且距免费结束不足 5 分钟仍在下载，
            # 必须立即强制 pause 止血，杜绝任何情况下偷跑计费下载量！
            st_cur = str(info.get("state") or "")
            if (progress < 0.999 and free_end_f is not None and now >= free_end_f - FREE_STOP_BUFFER_SEC
                    and st_cur not in _PAUSED_STATES):
                acted += _stop_free_expired(h, it, "免费期不足5分钟（冻结保护强停）", drop_item=False)
            continue
        if progress >= 0.999 and archive_mode:
            # ★ 刷流并入库模式：下载完成后立即自动按分区同盘转正入库，绝不按保种到期/低产换血删除
            acted += _auto_archive_item(h, it, info)
            continue
        if progress < 0.999 and free_end_f is not None and now >= free_end_f - FREE_STOP_BUFFER_SEC:
            # 距免费结束不足 5 分钟仍未下完（循环模式 & 刷流并入库模式通用）→
            # 先立刻 pause 止血 + 趁仍在免费期触发一次 reannounce 结清流量 → 再删除种子和文件
            acted += _stop_free_expired(h, it, "免费期不足5分钟仍未下完（防计费止损）", drop_item=True)
            continue
        goal = _recycle_goal()
        b_max_s = max(1, int(_cfg.get("bonus_max_seeders") or 15))
        if progress >= 0.999 and goal != "bonus" and seeding >= keep_sec:
            # 高产保护：满 keep_hours 时如果仍在高速飙上传（>= 200 KB/s），自动延期继续赚上传
            # 均衡双修高时魔豁免：冷门高时魔种（做种人数 <= bonus_max_seeders 且单 GB 时魔 >= 0.9）保留挂魔力
            _ba, _bpg, _ad, _sd = _item_bonus_metrics(it, info, now)
            _bonus_keep = (goal == "balanced" and _sd <= b_max_s and _bpg >= 0.9)
            if (not _bonus_keep) and float(info.get("upspeed") or 0) < _HIGH_UP_PROTECT_BPS:
                acted += _drop(h, "做种到期")
                continue
        # ★ 死种清理（2026-11-06）：见 `_is_dead()`。
        if _is_dead(it, info, now):
            if goal == "bonus":
                _ban_bonus_item(tid=it.get("tid"), h=h, now=now)
            acted += _drop(h, "死种（0%无源）")
            continue
        # ★ 刷时魔下载期 0 速/断源快筛（15m 冷启动 / 30m 半路断源，同时拉黑 7 天防复抓；下完后永不触发）
        if not archive_mode and goal == "bonus" and progress < 0.999:
            _bstall, _breason = _is_bonus_dl_stall(it, info, now)
            if _bstall:
                _ban_bonus_item(tid=it.get("tid"), h=h, now=now)
                acted += _drop(h, _breason)
                continue
        # ★ 低产种提前换血（仅循环刷流模式；专刷时魔模式下已完成做种绝不按低上传删；均衡模式豁免高时魔冷门种）
        if not archive_mode:
            if progress >= 0.999 and goal == "bonus":
                pass
            elif progress < 0.999 and goal == "bonus":
                pass
            elif progress >= 0.999 and goal == "balanced":
                _ba, _bpg, _ad, _sd = _item_bonus_metrics(it, info, now)
                if not (_sd <= b_max_s and _bpg >= 0.9) and _is_low_yield_stale(it, info, now):
                    acted += _drop(h, "低产换血（双低：低上传且低时魔）")
                    continue
            elif _is_low_yield_stale(it, info, now):
                acted += _drop(h, "低产换血（长期低速/红海）")
                continue
    if frozen or archive_mode:
        # 停机或「刷流并入库」模式下绝不执行配额淘汰删除，保护已完成资源不被删
        return acted
    goal = _recycle_goal()
    if goal == "bonus":
        # 刷时魔模式：满盘后停手养老，绝不按配额删除已完成保种的种子
        return acted
    # 配额：某块盘超了就淘汰已完成种（upload/balanced 优先淘汰低上传老种）
    for ds in _disk_state():
        over = ds["used"] - ds["quota"]
        if over <= 0:
            continue
        ds_norm = _norm_p(ds["dir"])
        alive_done = []
        with _lock:
            snap_items = list(_state["items"].items())
        for h, it in snap_items:
            if h in _keeps:
                continue               # 保留的不参与配额淘汰
            dr = _norm_p(it.get("dir"))
            sp = _norm_p(it.get("save_path"))
            if dr == ds_norm or dr.startswith(ds_norm + "/") or sp == ds_norm or sp.startswith(ds_norm + "/"):
                info = alive.get(h) or {}
                if float(info.get("progress") or 0) >= 0.999:
                    _ba, _bpg, _ad, _sd = _item_bonus_metrics(it, info, now)
                    low_up = 1 if float(info.get("upspeed") or 0) < 50 * 1024 else 0
                    # 均衡模式下优先保留高时魔种
                    bonus_pen = -_bpg if goal == "balanced" else 0.0
                    alive_done.append((low_up, bonus_pen, float(info.get("seeding_time") or 0), h))
        for tup in sorted(alive_done, reverse=True):
            h = tup[-1]
            if over <= 0:
                break
            with _lock:
                if h in _keeps:
                    continue
                it = _state["items"].get(h) or {}
                sz = int(it.get("size") or 0)
            if _drop(h, "超出磁盘配额"):
                over -= sz
                acted += 1
    return acted


def _brush_top_of(save, content):
    """这个种子占用的是「哪块盘的 brush 根下的哪个一级条目」。返回 (root, top)。"""
    c = (content or "").replace("\\", "/")
    for d in organizer.DISKS:
        root = disk_brush_root(d).replace("\\", "/").rstrip("/")
        if c.startswith(root + "/"):
            return root, c[len(root) + 1:].split("/")[0]
    s = (save or "").replace("\\", "/").rstrip("/")
    for d in organizer.DISKS:
        root = disk_brush_root(d).replace("\\", "/").rstrip("/")
        if s.startswith(root + "/"):
            return root, s[len(root) + 1:].split("/")[0]
    return None, ""


def _all_referenced():
    """qB 里**全部**种子占用的 (brush根, 一级条目) 集合；拿不到返回 None。

    必须用全量而不是 tag=brush：万一有种子被摘了 tag 但文件还在，删了它的
    文件会让 qB 变成 missingFiles 再resume重下。拿不到列表就一个字节都不删。
    """
    if not _qb:
        return None
    try:
        rows = json.loads(_qb.call("/api/v2/torrents/info") or "[]")
    except Exception:             # noqa: BLE001
        return None
    if not isinstance(rows, list):
        return None
    ref = set()
    for r in rows:
        root, top = _brush_top_of(r.get("save_path"), r.get("content_path"))
        if root and top:
            ref.add((root, top))
    return ref


def _path_size(p):
    if os.path.isdir(p) and not os.path.islink(p):
        total = 0
        for dirpath, _dirs, files in os.walk(p):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(dirpath, f))
                except OSError:
                    pass
        return total
    try:
        return os.path.getsize(p)
    except OSError:
        return 0


def gc(dry=True):
    """对账 + 清残留。返回报告 dict。

    三件事，顺序不能反：
      1. 先补记录（qB 有 tag=brush、记录没有 → 补回来，它们还在做种，不该丢）；
      2. 再清记录（qB 已经没了 → 删记录，文件交给第 3 步扫）；
      3. 最后扫磁盘：brush 根下**没有被任何 qB 种子引用**的条目就是纯残留
         （种子删了、文件还在），删掉。

    ★ 只碰 brush 根下的一级条目。`.!qB` 临时文件和隐藏文件一律跳过 ——
      那是 qB 正在写的，删了等于毁种。
    """
    alive, ok = _qb_brush_map()
    if not ok:
        return {"error": "qB 不可达，什么都没动"}
    ref = _all_referenced()
    if ref is None:
        return {"error": "拿不到 qB 全量种子列表，拒绝删文件"}

    # ★ 2026-11-21（第 84 轮）：`disks` 让「哪块盘的刷流目录没读到」能说出来。
    #   以前第 3 步对读不到的根直接 `continue`，报告里 orphans 就是 0，界面随即宣布
    #   「记录、种子、磁盘三方一致」—— 而那块盘里的残留根本没查（红线 R2 的又一次
    #   变形：不报错、不提示、结论是错的）。
    report = {"dry": bool(dry), "synced": 0, "synced_names": [],
              "dropped": [], "orphans": [], "kept": 0, "skipped": 0,
              "freed": 0, "freed_h": 0.0, "disks": [], "offline": 0}

    # 1. 补记录
    report["synced_names"] = _sync_records(alive, dry=dry)
    report["synced"] = len(report["synced_names"])

    # 2. 记录里有、qB 里没了
    gone = [h for h in _state["items"] if h not in alive]
    for h in gone:
        it = _state["items"].get(h) or {}
        report["dropped"].append({"name": it.get("name") or h,
                                  "path": it.get("save_path") or ""})
        if not dry:
            with _lock:
                _state["items"].pop(h, None)
    if not dry and gone:
        _save()
        _log(f"清理记录 {len(gone)} 条（qB 里已没有这些种子）")

    # 3. 磁盘残留
    for d in organizer.DISKS:
        root = disk_brush_root(d).replace("\\", "/").rstrip("/")
        info = {"id": d.get("id") or "", "root": root, "online": False,
                "orphans": 0, "skipped": 0, "freed": 0, "error": ""}
        report["disks"].append(info)
        # 判「这块盘在不在」用盘根，不用 brush 根：刷流目录可能还没建（全新环境），
        # 那是「没有残留」而不是「盘掉了」。
        if not os.path.isdir((d.get("root") or "").rstrip("/") or "/"):
            info["error"] = "这块盘现在读不到（没挂上）"
            report["offline"] += 1
            continue
        if not os.path.isdir(root):
            info["online"] = True          # 盘在、刷流目录还没建 → 就是没有残留
            continue
        try:
            names = sorted(os.listdir(root))
        except OSError as exc:
            info["error"] = "刷流目录读不动：%s" % exc
            report["offline"] += 1
            continue
        info["online"] = True
        for name in names:
            p = os.path.join(root, name)
            if name.startswith(".") or name.endswith(".!qB"):
                report["skipped"] += 1       # qB 正在写的临时文件
                info["skipped"] += 1
                continue
            if (root, name) in ref:
                report["kept"] += 1
                continue
            size = _path_size(p)
            report["orphans"].append({"path": p, "size": size, "disk": info["id"]})
            info["orphans"] += 1
            if not dry:
                _n = _rm_path(p)
                report["freed"] += _n
                info["freed"] += _n
    report["freed_h"] = round(report["freed"] / 1024.0 ** 3, 2)
    if not dry and report["orphans"]:
        _log(f"清残留 {len(report['orphans'])} 项，释放 {report['freed_h']:.1f}GB")
    return report


# ---------------------------------------------------------------- 主循环
def _active_count():
    return len(_state["items"])


def _downloading_count():
    """正在下载中的刷流种数量（progress < 99.9%）。下完转入做种不再占下载并发槽位，
    总占用由磁盘配额（quota_ratio / min_free_after_gb）兜底控制。"""
    with _lock:
        items = dict(_state["items"])
    if not items:
        return 0
    if not _qb:
        return len(items)
    alive, ok = _qb_brush_map()
    if not ok:
        return len(items)
    cnt = 0
    for h in items:
        if h in _keeps:
            continue
        info = alive.get(h)
        if not info:
            cnt += 1
            continue
        try:
            if float(info.get("progress") or 0) < 0.999:
                cnt += 1
        except (TypeError, ValueError):
            cnt += 1
    return cnt


def _preempt_for_candidate(need_bytes):
    """配额不足时，为高分新种执行「抢占式换血」：
    - 刷上传模式：仅淘汰已完成且低速（< 100 KB/s、至少已做种 30 分钟、非保留）的老种；
    - 刷时魔模式：满盘后自动停手养老，绝不淘汰已完成老种；
    - 「刷流并入库」模式下绝不淘汰已完成种子。
    """
    if _is_archive_mode() or not _qb or need_bytes <= 0:
        return False
    goal = _recycle_goal()
    if goal == "bonus":
        return False
    alive, ok = _qb_brush_map()
    if not ok:
        return False
    min_free = float(_cfg["min_free_after_gb"]) * 1024 ** 3
    pref_disk = str(_cfg.get("default_disk") or "").strip().lower()
    for ds in _disk_state():
        if pref_disk and pref_disk != "auto" and str(ds.get("id") or "").strip().lower() != pref_disk:
            continue
        if hasattr(organizer, "_is_disk_writable") and not organizer._is_disk_writable(ds["id"]):
            continue
        # 检查该盘物理空间是否够（即便腾空 brush 也不可能装下的超大种直接跳过）
        ds_norm = _norm_p(ds["dir"])
        evictable = []
        with _lock:
            snap_items = list(_state["items"].items())
        for h, it in snap_items:
            if h in _keeps:
                continue
            dr = _norm_p(it.get("dir"))
            sp = _norm_p(it.get("save_path"))
            if not (dr == ds_norm or dr.startswith(ds_norm + "/") or sp == ds_norm or sp.startswith(ds_norm + "/")):
                continue
            info = alive.get(h) or {}
            if float(info.get("progress") or 0) < 0.999:
                continue
            up = float(info.get("upspeed") or 0)
            if up >= 100 * 1024:
                continue               # 高产/中高速上传中的种受保护
            seeding = float(info.get("seeding_time") or 0)
            if seeding < 1800:
                continue               # 刚下完不到 30 分钟的种先给起速机会
            sz = int(info.get("size") or it.get("size") or 0)
            if sz > 0:
                if goal == "balanced":
                    _ba, _bpg, _ad, _sd = _item_bonus_metrics(it, info, time.time())
                    evictable.append((up + _bpg * 200 * 1024, -seeding, sz, h))
                else:
                    evictable.append((up, -seeding, sz, h))
        if not evictable:
            continue
        room_now = min(ds["quota"] - ds["used"], ds["free"] - min_free)
        shortfall = need_bytes - max(0, room_now)
        if shortfall <= 0:
            return True
        if sum(x[2] for x in evictable) < shortfall:
            continue                   # 全部低产种加起来都不够装这个新种，不动
        # 按「上传速度最低 → 做种最久」逐个淘汰直到凑够空间
        evictable.sort()
        freed = 0
        for _, _, sz, h in evictable:
            if freed >= shortfall:
                break
            if _drop(h, "让位新热种（低产换血）"):
                freed += sz
        if freed >= shortfall:
            return True
    return False


def _auto_fill():
    """有空下载槽就补种。搜馒头有最小间隔，避免触发「請求過於頻繁」。"""
    if _proxy_blocked():
        nv = _net_view()
        _state["idle_why"] = (
            f"检测到馒头 Tracker 正在走代理出口（{nv['ip']} · {nv['loc']}），"
            "已触发自动保护暂停补种，恢复家宽直连后自动继续"
        )
        return 0
    if _dl_yield_active():
        with _lock:
            u_cnt = int(_DL_YIELD.get("user_dl_count") or 0)
            lim = float(_DL_YIELD.get("limit_mbps") or 1.0)
        _state["idle_why"] = (
            f"检测到 {u_cnt} 部普通影片正在下载，已自动避让"
            f"（刷流下载限 {lim:g} MB/s 并暂缓拉新，下完自动恢复）"
        )
        return 0
    now = time.time()
    if now - float(_state["last_api"]) < float(_cfg["api_gap_sec"]):
        return 0
    _state["last_api"] = now
    max_dl = int(_cfg["max_active"])
    # 刷上传与刷时魔均完全由磁盘配额与安全余量决定，仅保留 300 颗防极端异常死循环的底层安全阀
    max_total = 300
    if _active_count() >= max_total:
        _state["idle_why"] = ""
        return 0
    need = min(max_dl - _downloading_count(), max_total - _active_count())
    if need <= 0:
        _state["idle_why"] = ""
        return 0
    cands = candidates(force=True)
    # ★ 「开着开关却什么都不加」必须说得出来。2026-11-20 用户问过一次「刷流没启动」，
    #   真实原因是 quota_ratio 只有 2%（每盘约 46 GB），而馒头当天的免费种全是
    #   50~76 GB —— 引擎每轮都老老实实跳过，界面上却只有「活跃 0」，看不出为什么。
    if not cands:
        _state["idle_why"] = ("候选池是空的：这一轮没拉到合格免费种"
                              "（可能被站方限流，或全部不合「体积/等种/免费期」条件）")
        return 0
    added = 0
    for c in cands:
        if added >= need:
            break
        if float(c.get("score") or 0) < float(_cfg["min_score"]):
            _state["idle_why"] = ("候选都低于最低分 %.1f（这一批最好的是 %.1f）"
                                  % (float(_cfg["min_score"]),
                                     float(cands[0].get("score") or 0)))
            break          # 已按得分倒序，后面只会更低
        if _pick_disk(int(c["size"])) is None:
            # 配额放不下时尝试「抢占式换血」：刷上传淘汰低速老种；刷时魔满盘后直接停手养老不删种
            if not (_preempt_for_candidate(int(c["size"])) and _pick_disk(int(c["size"])) is not None):
                room = _room_bytes()
                smallest = min(int(x["size"]) for x in cands if x.get("size")) if cands else 0
                if _is_archive_mode():
                    _state["idle_why"] = (
                        "刷流并入库模式：磁盘可用空间已接近安全下限（保留 %.0f GB，可用配额 %.0f GB，最小候选 %.0f GB），"
                        "已自动暂停拉新，不会删除已入库资源"
                        % (float(_cfg["min_free_after_gb"]),
                           max(0, room if room is not None else 0) / 1024.0 ** 3,
                           smallest / 1024.0 ** 3)
                        if room is not None else "刷流并入库模式：盘信息读不到，已暂停拉新"
                    )
                elif _recycle_goal() == "bonus":
                    _state["idle_why"] = (
                        "刷时魔模式：磁盘配额已满（剩余 %.0f GB，最小候选 %.0f GB），已自动停手养老，不删除已完成老种"
                        % (max(0, room if room is not None else 0) / 1024.0 ** 3,
                           smallest / 1024.0 ** 3)
                        if room is not None else "刷时魔模式：磁盘配额已满，已自动停手养老"
                    )
                else:
                    _state["idle_why"] = (
                        "磁盘配额放不下：配额还剩 %.0f GB，最小的候选要 %.0f GB"
                        % (max(0, room if room is not None else 0) / 1024.0 ** 3,
                           smallest / 1024.0 ** 3)
                        if room is not None else "磁盘配额放不下，而且盘信息读不到")
                continue       # 跳过这个放不下的大种，继续看后面更小的候选
        ok, msg = add(c["tid"], by="auto")
        if ok:
            added += 1
            _state["idle_why"] = ""
        elif "已经在刷" not in msg:
            _state["error"] = msg
    return added


# ----------------------------------------------------------------------------
# 刷流上传优先调度（队列置顶 + 上行高峰期软让路）
# ----------------------------------------------------------------------------
# 设计原则：
#   1. 平时不拥堵时全员不限速（up_limit = 0），绝不浪费空闲上行。
#   2. 按上传价值分三梯队：
#        T1：带 brush 标签的刷流种（2XFREE 优先于 FREE）
#        T2：高需求非刷流老种（num_incomplete >= 3 且做种/下载比 <= 10）
#        T3：其余红海/低效老种
#   3. 队列置顶：把 T1 + T2 高价值种 topPrio 置顶，防被 max_active_uploads 挤出队列。
#   4. 高峰软让路：仅当「T1 正在上传」且「总上行 >= 上行参考值的 75%」时，对当前正在
#      占上行的 T3/T2 老种临时设软上限（150~500 KB/s），把约 80% 上行喂给刷流种；
#      压力回落即自动恢复 0（不限速）。绝不修改用户手动设过限速的种子。

_UP_PRIO = {
    "throttled": {},       # {hash: limit_bps} 仅记录本调度器临时限速过的种子
    "peak_bps": 0,         # 历史观察到的最高总上行（B/s），用于 upload_cap_mbps=0 自动估算
    "low_streak": 0,       # 连续低负载轮次（防抖）
    "last_top": [],        # 上一次 topPrio 置顶的 hash 列表
    "mode": "idle",        # "off" | "idle" | "yielding"
    "summary": "空闲（全员不限速）",
    "brush_active": 0,     # 当前正在上传的 T1 刷流种数量
    "throttled_count": 0,  # 当前被临时让路的普通种数量
    "t1_count": 0,
    "t2_count": 0,
    "cap_mbps": 30.0,
    "updated": 0.0,
}


def _qb_set_up_limit(hashes, limit_bps):
    if not _qb or not hashes:
        return False
    try:
        _qb.call("/api/v2/torrents/setUploadLimit", {
            "hashes": "|".join(hashes),
            "limit": str(int(max(0, limit_bps))),
        })
        return True
    except Exception:              # noqa: BLE001
        return False


def _qb_top_prio(hashes):
    if not _qb or not hashes:
        return False
    try:
        _qb.call("/api/v2/torrents/topPrio", {"hashes": "|".join(hashes)})
        return True
    except Exception:              # noqa: BLE001
        return False


def _upload_prio_restore_all(reason="已恢复全员不限速", mode="idle"):
    with _lock:
        old = list(_UP_PRIO["throttled"].keys())
    if old:
        _qb_set_up_limit(old, 0)
    with _lock:
        _UP_PRIO["throttled"].clear()
        _UP_PRIO["low_streak"] = 0
        _UP_PRIO["mode"] = mode
        _UP_PRIO["throttled_count"] = 0
        _UP_PRIO["summary"] = reason
        _UP_PRIO["updated"] = time.time()


def _upload_prio_view():
    with _lock:
        return {
            "enabled": bool(_cfg.get("upload_prio_enabled", True)),
            "mode": _UP_PRIO["mode"],
            "summary": _UP_PRIO["summary"],
            "brush_active": _UP_PRIO["brush_active"],
            "throttled_count": _UP_PRIO["throttled_count"],
            "t1_count": _UP_PRIO["t1_count"],
            "t2_count": _UP_PRIO["t2_count"],
            "cap_mbps": round(float(_UP_PRIO["cap_mbps"]), 1),
            "updated": _UP_PRIO["updated"],
        }


def _upload_prio_tick():
    if not _cfg.get("upload_prio_enabled", True):
        _upload_prio_restore_all("已关闭", mode="off")
        return
    if not _qb:
        return
    try:
        raw = _qb.call("/api/v2/torrents/info")
        torrents = json.loads(raw or "[]")
    except Exception:              # noqa: BLE001
        return
    if not isinstance(torrents, list):
        return

    now = time.time()
    total_up = sum(int(t.get("upspeed") or 0) for t in torrents)
    with _lock:
        if total_up > _UP_PRIO["peak_bps"]:
            _UP_PRIO["peak_bps"] = total_up
        peak_bps = _UP_PRIO["peak_bps"]
        items_snap = dict(_state.get("items") or {})
        throttled_map = dict(_UP_PRIO["throttled"])
        last_top = list(_UP_PRIO["last_top"])

    cfg_cap = int(_cfg.get("upload_cap_mbps") or 0)
    if cfg_cap > 0:
        cap_bps = cfg_cap * 125_000
    else:
        cap_bps = max(30 * 125_000, peak_bps)
    cap_mbps = cap_bps / 125_000.0

    t1, t2, t3 = [], [], []
    alive_hashes = set()
    for t in torrents:
        h = str(t.get("hash") or "").lower()
        if not h:
            continue
        alive_hashes.add(h)
        st = str(t.get("state") or "")
        if st in _PAUSED_STATES or st in ("error", "missingFiles"):
            continue
        tags = {x.strip().lower() for x in str(t.get("tags") or "").split(",") if x.strip()}
        is_brush = ("brush" in tags) or (h in items_snap)
        ncomp = int(t.get("num_complete") or 0)
        ninc = int(t.get("num_incomplete") or 0)
        up_spd = int(t.get("upspeed") or 0)
        up_lim = int(t.get("up_limit") or 0)
        prio = int(t.get("priority") or 0)
        if is_brush:
            disc = str((items_snap.get(h) or {}).get("discount") or "").upper()
            is_2x = 1 if "2X" in disc else 0
            score = (is_2x, (ninc + 1.0) / (ncomp + 1.0), up_spd)
            t1.append((score, h, up_spd, up_lim, prio, is_2x))
        elif ninc >= 3 and (ncomp <= 0 or (ncomp / max(1, ninc)) <= 10.0):
            score = ((ninc + 1.0) / (ncomp + 1.0), ninc, up_spd)
            t2.append((score, h, up_spd, up_lim, prio, 0))
        else:
            t3.append(((ninc, up_spd), h, up_spd, up_lim, prio, 0))

    # 清理已从 qB 删除的旧记录
    for h in list(throttled_map.keys()):
        if h not in alive_hashes:
            throttled_map.pop(h, None)

    t1.sort(key=lambda x: x[0], reverse=True)
    t2.sort(key=lambda x: x[0], reverse=True)

    # ① 队列置顶：先置顶 T2 前 12 个，再置顶 T1 前 10 个，使 T1 永远排最前、T2 紧随其后
    t2_top = [x[1] for x in t2[:12]]
    t1_top = [x[1] for x in t1[:10]]
    desired_top = t1_top + t2_top
    need_prio_fix = any(
        x[4] > max(25, len(desired_top) + 5)
        for x in (t1[:10] + t2[:12])
        if x[4] > 0
    )
    if desired_top and (desired_top != last_top or need_prio_fix):
        if t2_top:
            _qb_top_prio(t2_top)
        if t1_top:
            _qb_top_prio(t1_top)
        last_top = desired_top

    # ② 高峰期软让路：仅在刷流种活跃上传且总上行 >= 75% 时触发
    t1_up = sum(x[2] for x in t1)
    t1_active_cnt = sum(1 for x in t1 if x[2] >= 50_000)
    t1_2x_busy = any(x[5] and x[2] >= 200_000 for x in t1)
    t1_busy = (t1_up >= 500_000) or t1_2x_busy

    # 防御：如果 T1 曾被本调度器限速，立刻解除
    t1_release = [x[1] for x in t1 if x[1] in throttled_map]
    if t1_release:
        _qb_set_up_limit(t1_release, 0)
        for h in t1_release:
            throttled_map.pop(h, None)

    mode = "idle"
    summary = "空闲（全员不限速）"
    low_streak = _UP_PRIO["low_streak"]

    if t1_busy and total_up >= cap_bps * 0.75:
        low_streak = 0
        # 优先让 T3 正在占上行的老种让路；若 T3 很少，再补上 T2 里占上行的老种
        victims = []
        for pool in (t3, t2):
            for item in pool:
                _, h, up_spd, up_lim, _, _ = item
                # 绝不碰用户手动限速的种子
                if up_lim > 0 and h not in throttled_map:
                    continue
                if up_spd >= 100_000 or h in throttled_map:
                    victims.append(h)
        victim_set = set(victims)
        # 先释放不再需要限速的旧种子
        to_release = [h for h in list(throttled_map.keys()) if h not in victim_set]
        if to_release:
            _qb_set_up_limit(to_release, 0)
            for h in to_release:
                throttled_map.pop(h, None)
        if victims:
            soft_bps = int(cap_bps * 0.20 / max(1, len(victims)))
            soft_bps = max(150_000, min(500_000, soft_bps))
            need_set = [
                h for h in victims
                if h not in throttled_map or abs(throttled_map[h] - soft_bps) > soft_bps * 0.25
            ]
            if need_set and _qb_set_up_limit(need_set, soft_bps):
                for h in need_set:
                    throttled_map[h] = soft_bps
            mode = "yielding"
            summary = "高峰让路中：保障 %d 个刷流种，%d 个普通种临时软限速（%d KB/s）" % (
                max(1, t1_active_cnt), len(throttled_map), soft_bps // 1024
            )
        else:
            mode = "idle"
            summary = "刷流优先中：%d 个刷流种独占上行（无需限速老种）" % max(1, t1_active_cnt)
    else:
        if (not t1_busy) or total_up <= cap_bps * 0.50:
            low_streak += 1
            if (not t1_busy) or low_streak >= 2:
                if throttled_map:
                    _qb_set_up_limit(list(throttled_map.keys()), 0)
                    throttled_map.clear()
                mode = "idle"
                summary = "空闲（全员不限速）"
            elif throttled_map:
                mode = "yielding"
                summary = "高峰让路保持中（观察回落，%d 个普通种软限速）" % len(throttled_map)
        elif throttled_map:
            mode = "yielding"
            summary = "高峰让路中：保障 %d 个刷流种，%d 个普通种临时软限速" % (
                max(1, t1_active_cnt), len(throttled_map)
            )

    with _lock:
        _UP_PRIO["throttled"] = throttled_map
        _UP_PRIO["low_streak"] = low_streak
        _UP_PRIO["last_top"] = last_top
        _UP_PRIO["mode"] = mode
        _UP_PRIO["summary"] = summary
        _UP_PRIO["brush_active"] = t1_active_cnt
        _UP_PRIO["throttled_count"] = len(throttled_map)
        _UP_PRIO["t1_count"] = len(t1)
        _UP_PRIO["t2_count"] = len(t2)
        _UP_PRIO["cap_mbps"] = cap_mbps
        _UP_PRIO["updated"] = now


# ----------------------------------------------------------------------------
# 用户下载优先 · 刷流下行自动避让（用户任务 topPrio 置顶 + 刷流下载软限速 + 暂缓拉新）
# ----------------------------------------------------------------------------
# 设计原则：
#   1. 平时无普通影片下载时，刷流种按策略原限速（默认 0 不限速）全速跑。
#   2. 检测到非 brush 标签的普通影片正在下载（downloading/forcedDL/metaDL/stalledDL/queuedDL 等）：
#        - 排队层面：对新出现的用户下载任务调 qB topPrio 置顶，绝不被刷流种挤进排队；
#        - 带宽层面：对正在下载的 brush 刷流种调 setDownloadLimit 压到 dl_yield_mbps（默认 1 MB/s），
#          不断连且完全不影响已下完正在做种的刷流种满速上传；
#        - 拉新层面：_auto_fill() 见 _dl_yield_active() 为真即暂缓抢新刷流种。
#   3. 用户影片全部下完或暂停后，自动把之前临时降速的 brush 刷流种恢复为策略原限速（默认 0 不限速）。

_USER_DL_ACTIVE_STATES = frozenset({
    "downloading", "forcedDL", "metaDL", "stalledDL",
    "queuedDL", "allocating", "checkingDL", "checkingResumeData",
})

_BRUSH_DL_SKIP_STATES = frozenset({
    "pausedDL", "stoppedDL", "pausedUP", "stoppedUP",
    "uploading", "stalledUP", "forcedUP", "queuedUP",
})

_DL_YIELD = {
    "throttled": {},       # {hash: limit_bps} 仅记录本调度器临时压低过下载速度的刷流种
    "top_priod": set(),    # 已置顶过的用户下载任务 hash（避免每轮重复调 topPrio）
    "mode": "idle",        # "off" | "idle" | "yielding"
    "summary": "空闲（不限速）",
    "user_dl_count": 0,    # 当前正在下载的普通用户影片数
    "throttled_count": 0,  # 当前被临时降速的刷流种数
    "limit_mbps": 1.0,
    "updated": 0.0,
}


def _base_brush_dl_limit():
    """策略里配置的刷流基础下载限速（B/s，0 = 不限速）。"""
    try:
        v = float(_cfg.get("dl_limit_mbps") or 0)
    except (TypeError, ValueError):
        v = 0.0
    return int(max(0.0, v) * 1024 * 1024)


def _qb_set_dl_limit(hashes, limit_bps):
    if not _qb or not hashes:
        return False
    try:
        _qb.call("/api/v2/torrents/setDownloadLimit", {
            "hashes": "|".join(hashes),
            "limit": str(int(max(0, limit_bps))),
        })
        return True
    except Exception:              # noqa: BLE001
        return False


def _dl_yield_active():
    with _lock:
        return _DL_YIELD["mode"] == "yielding"


def _dl_yield_restore_all(reason="空闲（不限速）", mode="idle"):
    base_bps = _base_brush_dl_limit()
    with _lock:
        old = list(_DL_YIELD["throttled"].keys())
    if old:
        _qb_set_dl_limit(old, base_bps)
    with _lock:
        _DL_YIELD["throttled"].clear()
        _DL_YIELD["top_priod"].clear()
        _DL_YIELD["mode"] = mode
        _DL_YIELD["user_dl_count"] = 0
        _DL_YIELD["throttled_count"] = 0
        _DL_YIELD["limit_mbps"] = round(float(_cfg.get("dl_yield_mbps") or 1.0), 2)
        _DL_YIELD["summary"] = reason
        _DL_YIELD["updated"] = time.time()


def _dl_yield_view():
    with _lock:
        return {
            "enabled": bool(_cfg.get("dl_yield_enabled", True)),
            "mode": _DL_YIELD["mode"],
            "summary": _DL_YIELD["summary"],
            "user_dl_count": _DL_YIELD["user_dl_count"],
            "throttled_count": _DL_YIELD["throttled_count"],
            "limit_mbps": round(float(_DL_YIELD["limit_mbps"]), 2),
            "updated": _DL_YIELD["updated"],
        }


def _dl_yield_tick():
    if not _cfg.get("dl_yield_enabled", True):
        _dl_yield_restore_all("已关闭", mode="off")
        return
    if not _qb:
        return
    try:
        all_torrents = _qb.torrents()
    except Exception:              # noqa: BLE001
        return
    if all_torrents is None:
        return

    now = time.time()
    base_bps = _base_brush_dl_limit()
    limit_mbps = max(0.1, float(_cfg.get("dl_yield_mbps") or 1.0))
    yield_bps = int(limit_mbps * 1024 * 1024)
    # 若策略自身已设置了更严格的单种限速，不反向放宽
    target_bps = min(base_bps, yield_bps) if base_bps > 0 else yield_bps

    with _lock:
        tracked_brush = set(_state["items"].keys())
        prev_throttled = dict(_DL_YIELD["throttled"])
        prev_top = set(_DL_YIELD["top_priod"])

    user_dls = []
    brush_dls = {}
    alive_hashes = set()
    for t in all_torrents:
        h = str(t.get("hash") or "").lower()
        if not h:
            continue
        alive_hashes.add(h)
        tags = {x.strip().lower() for x in str(t.get("tags") or "").split(",") if x.strip()}
        is_brush = ("brush" in tags) or (h in tracked_brush)
        st_name = str(t.get("state") or "")
        prog = _num_or(t.get("progress"), 0.0)
        if not is_brush:
            if prog < 0.999 and st_name in _USER_DL_ACTIVE_STATES:
                user_dls.append(h)
        else:
            if prog < 0.999 and st_name not in _BRUSH_DL_SKIP_STATES:
                brush_dls[h] = int(t.get("dl_limit") or 0)

    if not user_dls:
        # 没有普通影片在下载：恢复所有之前临时降速的刷流种
        was_yielding = False
        with _lock:
            was_yielding = (_DL_YIELD["mode"] == "yielding")
        _dl_yield_restore_all("空闲（不限速）", mode="idle")
        if was_yielding:
            _log("用户下载已结束，刷流下载限速与拉新已自动恢复")
        return

    # 1) 排队层面：把新发现的普通影片置顶，绝不被刷流种挤进排队
    new_user_dls = [h for h in user_dls if h not in prev_top]
    if new_user_dls:
        _qb_top_prio(new_user_dls)
    next_top = (prev_top & set(user_dls)) | set(new_user_dls)

    # 2) 带宽层面：对正在下载的刷流种压到 target_bps（默认 1 MB/s），已做种的刷流种完全不动
    to_throttle = [
        h for h, cur_lim in brush_dls.items()
        if cur_lim != target_bps or h not in prev_throttled
    ]
    if to_throttle:
        _qb_set_dl_limit(to_throttle, target_bps)

    # 之前降过速但此刻已经下完转做种的刷流种，顺手把它的 dl_limit 恢复干净
    finished_brush = [
        h for h in prev_throttled
        if h in alive_hashes and h not in brush_dls
    ]
    if finished_brush:
        _qb_set_dl_limit(finished_brush, base_bps)

    next_throttled = {h: target_bps for h in brush_dls}
    with _lock:
        was_yielding = (_DL_YIELD["mode"] == "yielding")
        _DL_YIELD["throttled"] = next_throttled
        _DL_YIELD["top_priod"] = next_top
        _DL_YIELD["mode"] = "yielding"
        _DL_YIELD["user_dl_count"] = len(user_dls)
        _DL_YIELD["throttled_count"] = len(next_throttled)
        _DL_YIELD["limit_mbps"] = round(target_bps / (1024 * 1024), 2)
        _DL_YIELD["summary"] = (
            f"避让中（{len(user_dls)} 部影片下载中 · 刷流限 {target_bps / (1024 * 1024):g} MB/s"
            + (f" [{len(next_throttled)} 个]" if next_throttled else "")
            + " · 暂缓拉新）"
        )
        _DL_YIELD["updated"] = now
    if not was_yielding:
        _log(
            f"检测到 {len(user_dls)} 部普通影片下载中：已置顶用户任务，"
            f"刷流下载限速 {target_bps / (1024 * 1024):g} MB/s 并暂缓拉新"
        )


def trigger_dl_yield_async(delay=1.5):
    """用户刚在网页端提交新下载后异步触发一次下行避让，不必等下一轮 60s 循环。"""
    def _run():
        if delay > 0:
            time.sleep(delay)
        try:
            _dl_yield_tick()
        except Exception:          # noqa: BLE001
            pass
    threading.Thread(target=_run, name="brush-dl-yield", daemon=True).start()


# ----------------------------------------------------------------------------
# 模块 B：保上传下行自适应让路（高上传时给刷流新种温和下行软限速，防机械盘卡顿与 ACK 拥塞）
# ----------------------------------------------------------------------------
_UP_PROTECT_DL = {
    "throttled": {},       # {hash: limit_bps} 仅记录本模块临时限速的刷流下载种
    "low_streak": 0,       # 连续低负载轮次（防抖）
    "mode": "idle",        # "off" | "idle" | "protecting"
    "limit_mbps": 0.0,
    "throttled_count": 0,
    "summary": "空闲（全速下载）",
    "updated": 0.0,
}


def _up_protect_dl_restore_all(reason="空闲（全速下载）", mode="idle"):
    with _lock:
        old = list(_UP_PROTECT_DL["throttled"].keys())
    if old and not _dl_yield_active():
        _qb_set_dl_limit(old, _base_brush_dl_limit())
    with _lock:
        _UP_PROTECT_DL["throttled"].clear()
        _UP_PROTECT_DL["low_streak"] = 0
        _UP_PROTECT_DL["mode"] = mode
        _UP_PROTECT_DL["throttled_count"] = 0
        _UP_PROTECT_DL["limit_mbps"] = 0.0
        _UP_PROTECT_DL["summary"] = reason
        _UP_PROTECT_DL["updated"] = time.time()


def _up_protect_dl_view():
    with _lock:
        return {
            "enabled": bool(_cfg.get("up_protect_dl", True)),
            "mode": _UP_PROTECT_DL["mode"],
            "limit_mbps": _UP_PROTECT_DL["limit_mbps"],
            "throttled_count": _UP_PROTECT_DL["throttled_count"],
            "summary": _UP_PROTECT_DL["summary"],
            "updated": _UP_PROTECT_DL["updated"],
        }


def _up_protect_dl_tick():
    """模块 B 主调度：当总上传高负载（>=65% 上行参考值）时，温和抑制正在下载的刷流新种。
    若用户影片下行避让（_dl_yield_active）正在生效，本模块自动让权，绝不覆写 1 MB/s 用户避让限速。
    """
    if not _cfg.get("up_protect_dl", True):
        _up_protect_dl_restore_all("已关闭", mode="off")
        return
    if _dl_yield_active():
        # 用户正在下载普通影片，已由 _dl_yield_tick 压低刷流下载，本模块不插手
        with _lock:
            _UP_PROTECT_DL["throttled"].clear()
            _UP_PROTECT_DL["mode"] = "idle"
            _UP_PROTECT_DL["throttled_count"] = 0
            _UP_PROTECT_DL["summary"] = "用户下载避让接管中"
            _UP_PROTECT_DL["updated"] = time.time()
        return
    if not _qb:
        return
    try:
        raw = _qb.call("/api/v2/torrents/info")
        all_torrents = json.loads(raw or "[]")
    except Exception:              # noqa: BLE001
        return
    if not isinstance(all_torrents, list):
        return

    now = time.time()
    total_up = sum(int(t.get("upspeed") or 0) for t in all_torrents)
    with _lock:
        tracked_brush = set(_state["items"].keys())
        prev_throttled = dict(_UP_PROTECT_DL["throttled"])
        low_streak = int(_UP_PROTECT_DL["low_streak"] or 0)
        peak_bps = max(int(_UP_PRIO.get("peak_bps") or 0), total_up)
        if total_up > int(_UP_PRIO.get("peak_bps") or 0):
            _UP_PRIO["peak_bps"] = total_up

    cfg_cap = int(_cfg.get("upload_cap_mbps") or 0)
    cap_bps = (cfg_cap * 125_000) if cfg_cap > 0 else max(30 * 125_000, peak_bps)

    brush_dls = {}
    for t in all_torrents:
        h = str(t.get("hash") or "").lower()
        if not h:
            continue
        tags = {x.strip().lower() for x in str(t.get("tags") or "").split(",") if x.strip()}
        if ("brush" in tags) or (h in tracked_brush):
            st_name = str(t.get("state") or "")
            prog = _num_or(t.get("progress"), 0.0)
            if prog < 0.999 and st_name not in _BRUSH_DL_SKIP_STATES:
                brush_dls[h] = int(t.get("dl_limit") or 0)

    if not brush_dls:
        _up_protect_dl_restore_all("空闲（无在途刷流下载）", mode="idle")
        return

    base_bps = _base_brush_dl_limit()
    if total_up >= cap_bps * 0.65:
        low_streak = 0
        # 温和下行软上限：3~15 MB/s（默认按上行容量的 1.5 倍估算，兼顾下载进度与机械盘 I/O）
        soft_bps = max(3 * 1024 * 1024, min(15 * 1024 * 1024, int(cap_bps * 1.5)))
        target_bps = min(base_bps, soft_bps) if base_bps > 0 else soft_bps
        need_set = [h for h, cur_lim in brush_dls.items() if cur_lim != target_bps]
        if need_set:
            _qb_set_dl_limit(need_set, target_bps)
        # 已经下完或不再下载的旧记录恢复原限速
        to_release = [h for h in prev_throttled if h not in brush_dls]
        if to_release:
            _qb_set_dl_limit(to_release, base_bps)
        next_map = {h: target_bps for h in brush_dls}
        lim_mb = round(target_bps / (1024 * 1024), 1)
        with _lock:
            _UP_PROTECT_DL["throttled"] = next_map
            _UP_PROTECT_DL["low_streak"] = 0
            _UP_PROTECT_DL["mode"] = "protecting"
            _UP_PROTECT_DL["limit_mbps"] = lim_mb
            _UP_PROTECT_DL["throttled_count"] = len(next_map)
            _UP_PROTECT_DL["summary"] = f"保上传中：总上传高负载，{len(next_map)} 个刷流下载软限 {lim_mb:g} MB/s"
            _UP_PROTECT_DL["updated"] = now
    elif total_up <= cap_bps * 0.40:
        low_streak += 1
        if low_streak >= 2 or not prev_throttled:
            _up_protect_dl_restore_all("空闲（全速下载）", mode="idle")
        else:
            with _lock:
                _UP_PROTECT_DL["low_streak"] = low_streak
                _UP_PROTECT_DL["updated"] = now
    else:
        with _lock:
            _UP_PROTECT_DL["updated"] = now


# ----------------------------------------------------------------------------
# 模块 D：qBittorrent 家宽刷流参数体检与一键优化
# ----------------------------------------------------------------------------
_CHOKING_LABELS = {0: "轮询（RoundRobin）", 1: "最快上传优先（FastestUpload）", 2: "防吸血（AntiLeech）"}
_SLOTS_LABELS = {0: "固定槽位（FixedSlots）", 1: "基于速率浮动（UploadRateBased）"}


def _qb_tune_specs():
    """返回家宽刷流 qB 参数体检规格列表。"""
    return [
        {
            "key": "upload_choking_algorithm",
            "label": "上传阻塞算法",
            "recommended": 1,
            "check": lambda v: int(v) == 1,
            "fmt": lambda v: _CHOKING_LABELS.get(int(v), str(v)),
            "reason": "优先把家宽上行喂给能吃满速度的快 Peer，避免轮询把带宽切碎导致掉速",
        },
        {
            "key": "upload_slots_behavior",
            "label": "上传槽位分配策略",
            "recommended": 0,
            "check": lambda v: int(v) == 0,
            "fmt": lambda v: _SLOTS_LABELS.get(int(v), str(v)),
            "reason": "固定槽位上限配合合理槽位数，防止连接激增时每个 Peer 速度骤降断连",
        },
        {
            "key": "max_uploads",
            "label": "全局最大上传槽位",
            "recommended": 30,
            "check": lambda v: 15 <= int(v) <= 60,
            "fmt": lambda v: "不限" if int(v) <= 0 else f"{int(v)} 个",
            "reason": "家宽上行建议 15~60 个槽位，过多会把带宽切碎、过少容易吃不满上行",
        },
        {
            "key": "max_uploads_per_torrent",
            "label": "单种最大上传槽位",
            "recommended": 8,
            "check": lambda v: 4 <= int(v) <= 15,
            "fmt": lambda v: "不限" if int(v) <= 0 else f"{int(v)} 个",
            "reason": "单种建议 4~15 个上传槽位，确保首发热种能集中吃满上行带宽",
        },
        {
            "key": "max_connec",
            "label": "全局最大连接数",
            "recommended": 500,
            "check": lambda v: 300 <= int(v) <= 1000,
            "fmt": lambda v: "不限" if int(v) <= 0 else f"{int(v)}",
            "reason": "家宽路由器 NAT 表有限，建议 300~1000，过高易导致路由卡死或全员断流",
        },
        {
            "key": "max_connec_per_torrent",
            "label": "单种最大连接数",
            "recommended": 60,
            "check": lambda v: 40 <= int(v) <= 120,
            "fmt": lambda v: "不限" if int(v) <= 0 else f"{int(v)}",
            "reason": "单种 40~120 连接兼顾抢 Peer 效率与家宽路由稳定性",
        },
        {
            "key": "async_io_threads",
            "label": "异步磁盘 I/O 线程数",
            "recommended": 8,
            "check": lambda v: 4 <= int(v) <= 16,
            "fmt": lambda v: f"{int(v)} 线程",
            "reason": "提升机械盘/多盘并发读写与哈希校验能力，减少刷流期间卡盘掉速",
        },
        {
            "key": "bittorrent_protocol",
            "label": "对等连接协议（TCP/uTP）",
            "recommended": 0,
            "check": lambda v: int(v) == 0,
            "fmt": lambda v: {0: "TCP 和 uTP", 1: "仅 TCP", 2: "仅 uTP"}.get(int(v), str(v)),
            "reason": "家宽 NAT/防火墙受限时开启 TCP + uTP 可明显提升连入做种节点数与下载速度",
        },
        {
            "key": "upnp",
            "label": "UPnP / NAT-PMP 自动端口映射",
            "recommended": True,
            "check": lambda v: bool(v),
            "fmt": lambda v: "已开启" if bool(v) else "已关闭",
            "reason": "自动向路由器申请公网监听端口映射，改善 firewalled 状态下的下载与上传速度",
        },
    ]


def qb_tune_inspect():
    """读取当前 qBittorrent 参数并生成家宽刷流优化体检报告。"""
    if not _qb:
        return {"ok": False, "error": "qB 客户端未就绪"}
    try:
        raw = _qb.call("/api/v2/app/preferences")
        prefs = json.loads(raw or "{}")
    except Exception as exc:       # noqa: BLE001
        return {"ok": False, "error": f"读取 qB 设置失败：{type(exc).__name__}: {exc}"}
    if not isinstance(prefs, dict):
        return {"ok": False, "error": "qB 返回的配置格式异常"}

    items = []
    ok_cnt = 0
    for sp in _qb_tune_specs():
        k = sp["key"]
        if k not in prefs:
            continue
        cur = prefs.get(k)
        try:
            is_ok = bool(sp["check"](cur))
            cur_txt = sp["fmt"](cur)
        except (TypeError, ValueError):
            is_ok = False
            cur_txt = str(cur)
        rec = sp["recommended"]
        rec_txt = sp["fmt"](rec)
        if is_ok:
            ok_cnt += 1
        items.append({
            "key": k,
            "label": sp["label"],
            "current": cur,
            "current_text": cur_txt,
            "recommended": rec,
            "recommended_text": rec_txt,
            "ok": is_ok,
            "reason": sp["reason"],
        })
    return {
        "ok": True,
        "items": items,
        "ok_count": ok_cnt,
        "total": len(items),
        "need_tune": len(items) - ok_cnt,
    }


def qb_tune_apply(keys=None):
    """将家宽刷流推荐参数一键写入 qBittorrent（默认只写未达标项）。"""
    if not _qb:
        return {"ok": False, "error": "qB 客户端未就绪"}
    report = qb_tune_inspect()
    if not report.get("ok"):
        return report
    wanted = {str(x).strip() for x in (keys or []) if str(x).strip()} if keys else None
    patch = {}
    applied_labels = []
    for it in report.get("items") or []:
        k = it["key"]
        if wanted is not None:
            if k not in wanted:
                continue
        elif it["ok"]:
            continue
        patch[k] = it["recommended"]
        applied_labels.append(f"{it['label']}→{it['recommended_text']}")
    if not patch:
        return {
            "ok": True,
            "applied": 0,
            "msg": "当前 qB 参数已全部符合家宽刷流推荐标准，无需修改",
            "report": report,
        }
    try:
        _qb.call("/api/v2/app/setPreferences", {"json": json.dumps(patch)})
    except Exception as exc:       # noqa: BLE001
        return {"ok": False, "error": f"写入 qB 设置失败：{type(exc).__name__}: {exc}"}
    _log("qB 家宽参数优化：" + "，".join(applied_labels))
    after = qb_tune_inspect()
    return {
        "ok": True,
        "applied": len(patch),
        "applied_keys": list(patch.keys()),
        "msg": f"已优化 {len(patch)} 项 qB 家宽刷流参数，立即生效",
        "report": after if after.get("ok") else report,
    }


# ----------------------------------------------------------------------------
# qB 绑定网卡健康巡检与失效自动自愈（防 Windows 网卡编号变化导致全员 disconnected / 0 上传）
# ----------------------------------------------------------------------------
_IFACE_SKIP_KW = (
    "tun", "singbox", "wintun", "vethernet", "wsl", "default switch",
    "loopback", "蓝牙", "bluetooth", "本地连接*", "virtual", "vmware",
    "docker", "tailscale", "zerotier", "clash", "mihomo", "hyper-v",
)

_QB_IFACE = {
    "bound": "",
    "dead": False,
    "suggest_name": "",
    "suggest_value": "",
    "checked_at": 0.0,
    "last_healed_at": 0.0,
    "last_healed_msg": "",
}


def _pick_best_physical_iface(ifaces):
    """从 qB networkInterfaceList 挑最合适的物理网卡（优先有线以太网，避开 TUN/WSL/蓝牙/虚拟网卡）。"""
    cands = []
    for item in (ifaces or []):
        name = str(item.get("name") or "").strip()
        val = str(item.get("value") or "").strip()
        if not val:
            continue
        low = (name + " " + val).lower()
        if any(k in low for k in _IFACE_SKIP_KW):
            continue
        # 有线以太网优先于无线
        prio = 0 if ("以太网" in name or "ethernet" in low) else 1
        cands.append((prio, name, val))
    cands.sort(key=lambda x: (x[0], x[1]))
    if not cands:
        return None
    return {"name": cands[0][1], "value": cands[0][2]}


def _qb_iface_view():
    with _lock:
        return dict(_QB_IFACE)


def fix_qb_iface():
    """手动一键或后台自愈：把 qB 绑定网卡切到当前活跃物理网卡（无合适网卡则回退任意网卡），并重新汇报。"""
    if not _qb:
        return {"ok": False, "error": "qBittorrent 未配置"}
    try:
        raw_list = _qb.call("/api/v2/app/networkInterfaceList")
        ifaces = json.loads(raw_list) if isinstance(raw_list, str) else (raw_list or [])
    except Exception as exc:       # noqa: BLE001
        return {"ok": False, "error": f"读取 qB 网卡列表失败：{exc}"}

    best = _pick_best_physical_iface(ifaces)
    new_val = best["value"] if best else ""
    new_name = best["name"] if best else "任意网卡"
    try:
        _qb.call("/api/v2/app/setPreferences", {
            "json": json.dumps({
                "current_network_interface": new_val,
                "current_interface_address": "",
            }),
        })
        try:
            _qb.call("/api/v2/torrents/reannounce", {"hashes": "all"})
        except Exception:          # noqa: BLE001
            pass
    except Exception as exc:       # noqa: BLE001
        return {"ok": False, "error": f"切换 qB 网卡失败：{exc}"}

    msg = f"已切换 qB 网卡至 {new_name}" + (f"（{new_val}）" if new_val else "") + "并重新汇报"
    now = time.time()
    with _lock:
        _QB_IFACE["bound"] = new_val
        _QB_IFACE["dead"] = False
        _QB_IFACE["suggest_name"] = new_name
        _QB_IFACE["suggest_value"] = new_val
        _QB_IFACE["checked_at"] = now
        _QB_IFACE["last_healed_at"] = now
        _QB_IFACE["last_healed_msg"] = msg
        _OV_CACHE["ts"] = 0.0   # 立刻失效 qB 概览缓存，刷新 conn_status
    _log(msg)
    return {"ok": True, "iface": new_val, "name": new_name, "msg": msg}


def _qb_iface_check(auto_heal=False, force=False):
    """检查 qB 当前绑定的网卡是否仍存在；仅当绑定网卡已彻底失效（不存在于列表）时才自动自愈。"""
    if not _qb:
        return _qb_iface_view()
    now = time.time()
    with _lock:
        if not force and (now - float(_QB_IFACE["checked_at"])) < 30:
            return dict(_QB_IFACE)
    try:
        raw_p = _qb.call("/api/v2/app/preferences")
        prefs = json.loads(raw_p) if isinstance(raw_p, str) else (raw_p or {})
        bound = str(prefs.get("current_network_interface") or "").strip()
        raw_l = _qb.call("/api/v2/app/networkInterfaceList")
        ifaces = json.loads(raw_l) if isinstance(raw_l, str) else (raw_l or [])
    except Exception:              # noqa: BLE001
        return _qb_iface_view()

    live_vals = {str(x.get("value") or "").strip() for x in (ifaces or [])}
    dead = bool(bound) and (bound not in live_vals)
    best = _pick_best_physical_iface(ifaces)
    with _lock:
        _QB_IFACE["bound"] = bound
        _QB_IFACE["dead"] = dead
        _QB_IFACE["suggest_name"] = best["name"] if best else ""
        _QB_IFACE["suggest_value"] = best["value"] if best else ""
        _QB_IFACE["checked_at"] = now

    if dead and auto_heal:
        old_bound = bound
        res = fix_qb_iface()
        if res.get("ok"):
            _log(f"检测到 qB 绑定网卡 {old_bound} 已失效，已自动自愈：{res.get('msg')}")
    return _qb_iface_view()


def _local_day_str(now=None):
    return time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else float(now)))


def _qb_get_global_up_limit():
    if not _qb:
        return 0
    try:
        raw = _qb.call("/api/v2/transfer/uploadLimit")
        return max(0, int(float(raw or 0)))
    except Exception:              # noqa: BLE001
        return 0


def _qb_set_global_up_limit(bps):
    if not _qb:
        return False
    try:
        _qb.call("/api/v2/transfer/setUploadLimit", {"limit": max(0, int(bps))})
        _OV_CACHE["ts"] = 0.0
        return True
    except Exception:              # noqa: BLE001
        return False


def _daily_ul_view(now=None):
    with _lock:
        du = dict(_daily_ul_slot())
        limit_gb = max(0, int(_cfg.get("daily_upload_limit_gb") or 0))
    today_bytes = max(0, int(du.get("today_bytes") or 0))
    return {
        "limit_gb": limit_gb,
        "today_bytes": today_bytes,
        "today_gb": round(today_bytes / (1024.0 ** 3), 2),
        "day": str(du.get("day") or _local_day_str(now)),
        "capped": bool(du.get("capped")),
        "capped_at": int(du.get("capped_at") or 0),
        "prev_up_limit": int(du.get("prev_up_limit") or 0),
    }


def _daily_ul_tick(now=None, qb_ov=None):
    """每日上传总量熔断守护（24h 自然日 00:00 重置，按本机 qB 全机上传增量统计）。

    - 达标时将 qB 全局上传限速压至 1 KB/s（保持全部种子正常做种，不掉时魔、不触发 H&R）；
    - 次日 00:00 或用户将限额调高/清零（0）后自动恢复原全局上传限速。
    """
    global _DAILY_UL_SAVE_TS
    now_ts = time.time() if now is None else float(now)
    day_str = _local_day_str(now_ts)
    ov = qb_ov if qb_ov is not None else _qb_allstats()
    cur_alltime = None
    cur_up_lim = None
    if isinstance(ov, dict) and ov.get("ok"):
        try:
            cur_alltime = max(0, int(ov.get("alltime_ul") or 0))
        except (TypeError, ValueError):
            cur_alltime = None
        try:
            cur_up_lim = max(0, int(ov.get("up_limit") or 0))
        except (TypeError, ValueError):
            cur_up_lim = None

    need_restore = False
    restore_reason = ""
    restore_bps = 0
    need_cap = False
    need_recap = False
    dirty = False
    force_save = False

    with _lock:
        du = _daily_ul_slot()
        limit_gb = max(0, int(_cfg.get("daily_upload_limit_gb") or 0))
        # 1. 自然日 00:00 跨天重置
        if du.get("day") != day_str:
            old_day = du.get("day") or ""
            if du.get("capped"):
                need_restore = True
                restore_bps = max(0, int(du.get("prev_up_limit") or 0))
                restore_reason = "次日 00:00 重置"
            du["day"] = day_str
            du["today_bytes"] = 0
            du["last_alltime_ul"] = cur_alltime if cur_alltime is not None else -1
            du["capped"] = False
            du["capped_at"] = 0
            if old_day:
                force_save = True
            dirty = True
        # 2. 同日累加本机 qB 全机上传增量（即使 qB 重装清零也不会扣成负数）
        elif cur_alltime is not None:
            prev_all = int(du.get("last_alltime_ul", -1))
            if prev_all < 0:
                du["last_alltime_ul"] = cur_alltime
                dirty = True
            elif cur_alltime > prev_all:
                du["today_bytes"] = max(0, int(du.get("today_bytes") or 0)) + (cur_alltime - prev_all)
                du["last_alltime_ul"] = cur_alltime
                dirty = True
            elif cur_alltime < prev_all:
                du["last_alltime_ul"] = cur_alltime
                dirty = True

        today_bytes = max(0, int(du.get("today_bytes") or 0))
        limit_bytes = limit_gb * (1024 ** 3)
        if not need_restore:
            if limit_gb > 0 and today_bytes >= limit_bytes:
                if not du.get("capped"):
                    need_cap = True
                elif cur_up_lim is not None and cur_up_lim != _DAILY_UL_CAP_BPS:
                    need_recap = True
            elif du.get("capped"):
                need_restore = True
                restore_bps = max(0, int(du.get("prev_up_limit") or 0))
                restore_reason = "已调高或关闭"

    if need_restore:
        if _qb_set_global_up_limit(restore_bps):
            with _lock:
                du = _daily_ul_slot()
                du["capped"] = False
                du["capped_at"] = 0
            _DAILY_UL_SAVE_TS = now_ts
            _save()
            lim_txt = ("%.1f MB/s" % (restore_bps / 1048576.0)) if restore_bps > 0 else "不限速"
            _log(f"每日上传限额{restore_reason}，已自动恢复 qB 全局上传限速（{lim_txt}）")
        return _daily_ul_view(now_ts)

    if need_cap:
        prev_lim = cur_up_lim if cur_up_lim is not None else _qb_get_global_up_limit()
        if prev_lim == _DAILY_UL_CAP_BPS:
            prev_lim = 0
        if _qb_set_global_up_limit(_DAILY_UL_CAP_BPS):
            with _lock:
                du = _daily_ul_slot()
                du["capped"] = True
                du["prev_up_limit"] = max(0, int(prev_lim))
                du["capped_at"] = int(now_ts)
                tb = max(0, int(du.get("today_bytes") or 0))
            _DAILY_UL_SAVE_TS = now_ts
            _save()
            _log(
                f"今日全机上传已达 {tb / (1024.0 ** 3):.1f}/{limit_gb} GB 上限，"
                f"已自动将 qB 全局上传限速压至 1 KB/s（保持做种不掉时魔），次日 00:00 自动恢复"
            )
            try:
                import notifier
                notifier.send(
                    "daily_ul_cap",
                    "刷流每日上传已达上限",
                    f"今日全机上传已达 {tb / (1024.0 ** 3):.1f} / {limit_gb} GB，已自动限速至 1 KB/s 保种不掉时魔，明日 00:00 恢复。",
                    cooldown=21600,
                )
            except Exception:      # noqa: BLE001
                pass
        return _daily_ul_view(now_ts)

    if need_recap:
        _qb_set_global_up_limit(_DAILY_UL_CAP_BPS)

    if force_save or (dirty and (now_ts - _DAILY_UL_SAVE_TS) >= 60.0):
        _DAILY_UL_SAVE_TS = now_ts
        _save()
    return _daily_ul_view(now_ts)


def _loop():
    global _started
    time.sleep(15)         # 让 organizer / qB 先就绪
    while True:
        try:
            _state["last_round"] = time.time()
            # 定期检测 Tracker 出口是否被 TUN/代理劫持（180s 缓存，纯 CF 边缘，0 消耗馒头额度）
            try:
                netcheck(force=False)
            except Exception as exc:      # noqa: BLE001
                print(f"[brush] 出口合规检测失败：{type(exc).__name__}: {exc}",
                      flush=True)
            # 检测 qB 绑定网卡是否失效（如 Windows 网卡重排导致全员 disconnected / 0 上传），失效即自动自愈
            try:
                _qb_iface_check(auto_heal=True)
            except Exception as exc:      # noqa: BLE001
                print(f"[brush] qB 网卡自检失败：{type(exc).__name__}: {exc}",
                      flush=True)
            # 每轮先把「跑 / 停」收敛到开关状态：qB 里被手动动过、上次 pause
            # 请求超时、进程刚重启 —— 都靠这一步纠回来（幂等，不会反复停/开）。
            try:
                _apply_engine_switch()
            except Exception as exc:      # noqa: BLE001
                print(f"[brush] 收敛开关状态失败：{type(exc).__name__}: {exc}",
                      flush=True)
            # 每日上传总量熔断守护：无论自动刷流开关是否开启均持续统计，达标压至 1 KB/s，00:00 自动恢复
            try:
                _daily_ul_tick()
            except Exception as exc:      # noqa: BLE001
                print(f"[brush] 每日上传限额守护失败：{type(exc).__name__}: {exc}",
                      flush=True)
            # 用户下载优先：先检测普通影片下载并置顶/压低刷流下载速度，再决定是否 _auto_fill 拉新
            try:
                _dl_yield_tick()
            except Exception as exc:      # noqa: BLE001
                print(f"[brush] 下行避让调度失败：{type(exc).__name__}: {exc}",
                      flush=True)
            if _cfg.get("enabled") and not _proxy_blocked():
                clean()
                _auto_fill()
            else:
                # 关着或代理保护触发时只对账、不删任何东西。
                clean()
            # 保留（下完转正入库）：开关关着也照跑 —— 用户要的是「这部片我要」，
            # 与「刷流跑不跑」是两件事。
            try:
                _keep_tick()
            except Exception as exc:      # noqa: BLE001
                print(f"[brush] 保留处理失败：{type(exc).__name__}: {exc}",
                      flush=True)
            # 上传优先调度：队列置顶 + 上行高峰期自动为刷流种让路
            try:
                _upload_prio_tick()
            except Exception as exc:      # noqa: BLE001
                print(f"[brush] 上传优先调度失败：{type(exc).__name__}: {exc}",
                      flush=True)
            # 保上传下行自适应让路：总上传高负载时抑制刷流下载防机械盘 I/O 卡顿
            try:
                _up_protect_dl_tick()
            except Exception as exc:      # noqa: BLE001
                print(f"[brush] 保上传下行让路调度失败：{type(exc).__name__}: {exc}",
                      flush=True)
        except Exception as exc:      # noqa: BLE001
            _state["error"] = f"{type(exc).__name__}: {exc}"
            print(f"[brush] 循环异常：{type(exc).__name__}: {exc}", flush=True)
        time.sleep(max(30, int(_cfg["loop_sec"])))


def start():
    global _started
    if _started:
        return False
    _load()
    _keep_load()
    if not _torrent:
        return False
    _started = True
    threading.Thread(target=_loop, name="brush", daemon=True).start()
    return True


# ---------------------------------------------------------------- 对外视图
def config():
    return dict(_cfg)


def set_config(patch):
    """白名单式改配置：类型按默认值对齐，非法值丢弃（不让前端把引擎写崩）。"""
    changed = []
    with _lock:
        for k, v in (patch or {}).items():
            if k not in DEFAULTS:
                continue
            dv = DEFAULTS[k]
            try:
                if isinstance(dv, bool):
                    # ★ bool("false") / bool("0") / bool("off") 全是 True ——
                    #   只要有任何一条路径用字符串下发（表单、curl -d、前端某次
                    #   序列化失误），enabled=false 就会变成「开启自动刷流」；
                    #   而这个开关一开就会自动加种、到期自动删种删文件，后果
                    #   不可逆。必须按白名单转换，不认识的值直接丢弃。
                    if isinstance(v, bool):
                        pass
                    elif isinstance(v, (int, float)):
                        v = bool(v)
                    elif isinstance(v, str):
                        low = v.strip().lower()
                        if low in ("1", "true", "yes", "on"):
                            v = True
                        elif low in ("0", "false", "no", "off", ""):
                            v = False
                        else:
                            continue
                    else:
                        continue
                elif isinstance(dv, int):
                    v = int(float(v))
                elif isinstance(dv, float):
                    v = float(v)
                elif isinstance(dv, list):
                    v = [str(x) for x in (v or []) if str(x) in ("normal", "adult")]
                    if not v:
                        continue
                else:
                    v = str(v)
            except (TypeError, ValueError):
                continue
            # 把危险值夹回可用区间（比如把做种时长设成 0 会立刻删光）
            if k == "max_active":
                v = max(0, min(10, v))
            if k == "quota_ratio":
                # ★ 下界必须和 _load() 的 QUOTA_FLOOR 一致：只靠加载时抬一次
                #   是不够的 —— 运行时从页面把它设回 2%，候选池会被 _pick_disk
                #   全挡掉，引擎每轮静默跳过（2026-11-20 用户遇到的「刷流开着
                #   却一颗不加」就是这个数）。
                v = max(QUOTA_FLOOR, min(0.8, float(v)))
            if k == "quota_cap_gb":
                # 0 = 不封顶；负数会让 _disk_state() 里 `cap > 0` 判假，
                # 行为上等于不封顶，但页面上会显示「-5 GB」，必须夹回 0。
                v = max(0, min(200000, v))
            if k == "keep_hours":
                v = max(1, min(24 * 30, v))
            if k == "min_free_after_gb":
                v = max(0, min(2000, v))
            if k == "loop_sec":
                v = max(30, min(600, v))
            if k == "api_gap_sec":
                v = max(60, min(3600, v))
            if k == "dead_after_h":
                v = max(2, min(72, v))
            if k == "dead_grace_h":
                v = max(0, min(24, v))
            if k == "upload_cap_mbps":
                v = max(0, min(10000, int(v)))
            if k == "daily_upload_limit_gb":
                v = max(0, min(100000, int(v)))
            if k == "dl_yield_mbps":
                v = round(max(0.1, min(100.0, float(v))), 2)
            if k == "brush_mode":
                v = str(v or "recycle").strip().lower()
                if v not in ("recycle", "archive"):
                    continue
            if k == "recycle_goal":
                v = str(v or "balanced").strip().lower()
                if v not in ("upload", "balanced", "bonus"):
                    continue
            if k == "bonus_min_seeders":
                v = max(1, min(1000, int(v)))
            if k == "bonus_max_seeders":
                v = max(1, min(2000, int(v)))
            if k == "bonus_min_age_days":
                v = max(0, min(365, int(v)))
            if k == "min_share_ratio":
                v = round(max(0.0, min(5.0, float(v))), 2)
            if k == "default_disk":
                # 只能是 auto 或真实存在的盘 id —— 写错了会让所有加种全部失败，
                # 而失败原因藏在「配额不足」里，很难看出是配置写错了。
                v = str(v or "auto").strip().lower()
                ids = [d["id"] for d in organizer.DISKS]
                if v not in (["auto"] + ids):
                    continue
            if k == "size_min_gb" and v < 1:
                v = 1
            if k == "size_max_gb" and v <= _cfg.get("size_min_gb", 1):
                continue
            if _cfg.get(k) != v:
                _cfg[k] = v
                changed.append(k)
        # 保证 bonus_max_seeders >= bonus_min_seeders
        if int(_cfg.get("bonus_max_seeders") or 500) < int(_cfg.get("bonus_min_seeders") or 50):
            _cfg["bonus_max_seeders"] = int(_cfg.get("bonus_min_seeders") or 50)
            if "bonus_max_seeders" not in changed:
                changed.append("bonus_max_seeders")
    if changed:
        _save()
        _log("策略更新：" + "、".join(changed))
    if "enabled" in changed or "proxy_guard" in changed or "expect_loc" in changed:
        # 立刻收敛，不等下一轮 _loop（最长 loop_sec 秒）：用户按下「停止刷流」或开关代理保护，
        # 下载应该当场收敛，而不是一分钟后才生效。
        try:
            _apply_engine_switch()
        except Exception as exc:      # noqa: BLE001
            _state["error"] = f"切换开关失败：{type(exc).__name__}: {exc}"
    if "upload_prio_enabled" in changed or "upload_cap_mbps" in changed:
        try:
            _upload_prio_tick()
        except Exception as exc:      # noqa: BLE001
            print(f"[brush] 上传调度配置即时收敛失败：{type(exc).__name__}: {exc}", flush=True)
    if "dl_yield_enabled" in changed or "dl_yield_mbps" in changed or "dl_limit_mbps" in changed:
        try:
            _dl_yield_tick()
        except Exception as exc:      # noqa: BLE001
            print(f"[brush] 下行避让配置即时收敛失败：{type(exc).__name__}: {exc}", flush=True)
    if "daily_upload_limit_gb" in changed:
        try:
            _daily_ul_tick()
        except Exception as exc:      # noqa: BLE001
            print(f"[brush] 每日上传限额即时收敛失败：{type(exc).__name__}: {exc}", flush=True)
    if "up_protect_dl" in changed or "dl_limit_mbps" in changed or "upload_cap_mbps" in changed:
        try:
            _up_protect_dl_tick()
        except Exception as exc:      # noqa: BLE001
            print(f"[brush] 保上传下行让路即时收敛失败：{type(exc).__name__}: {exc}", flush=True)
    if "brush_mode" in changed and _is_archive_mode() and _cfg.get("enabled"):
        # 刚切到「刷流并入库」且刷流开启中：后台立即触发一轮归档检查，不必等下一轮 60s 轮询
        threading.Thread(target=clean, daemon=True).start()
    if any(k in changed for k in ("recycle_goal", "bonus_min_seeders", "bonus_max_seeders", "bonus_min_age_days", "brush_mode")):
        _LAST_CAND["ts"] = 0.0
        _LAST_CAND_ALL["ts"] = 0.0
    return {"ok": True, "changed": changed, "config": dict(_cfg)}


def status():
    """页面主数据。qB 侧信息实时拉，拿不到就降级成记录里的估值。

    ★ 一次批量拉 `tag=brush`，不要逐 hash 查：页面 5 秒轮询一次，10 个种就是
      10 次请求；而且逐条查失败会被误判成「种子已删」。
    """
    alive, qb_ok = _qb_brush_map()
    now = time.time()
    items = []
    up_total = 0
    progress = {}
    for h, it in list(_state["items"].items()):
        if not isinstance(it, dict):       # 第二十二轮：畸形条目不许把整张卡打崩
            continue
        info = alive.get(h) or {}
        if info:                       # 只在 qB 里真有这个种时才记进度
            progress[h] = float(info.get("progress") or 0)
        up = int(info.get("uploaded") or 0)
        up_total += up
        state = str(info.get("state") or "")
        fe = it.get("free_end")
        free_left_h = None
        if fe is not None:
            try:
                free_left_h = round((float(fe) - now) / 3600.0, 1)
            except (TypeError, ValueError):
                free_left_h = None
        if h in _keeps:
            # 标了保留的种只出现在「保留 · 转正入库队列」，不再挂在「正在刷流」里
            continue
        _ba, _bpg, _age_d, _sd = _item_bonus_metrics(it, info, now)
        items.append({
            "hash": h, "tid": it.get("tid"), "name": it.get("name"),
            "size": int(_num_or(info.get("size") or it.get("size"), 0)),
            "progress": round(float(info.get("progress") or 0) * 100, 1),
            "uploaded": up,
            "upspeed": int(info.get("upspeed") or 0),
            "dlspeed": int(info.get("dlspeed") or 0),
            "ratio": round(float(info.get("ratio") or 0), 2),
            "seeding_h": round(float(info.get("seeding_time") or 0) / 3600.0, 1),
            "seeders": _sd,
            "age_days": _age_d,
            "bonus_a": _ba,
            "bonus_per_gb": _bpg,
            "state": state,
            # 暂停态给前端：条目行要显示「已暂停」而不是「下载 17.3%」，
            # 否则开关关着、进度不动，看起来像卡住了。
            "paused": state in _PAUSED_STATES,
            # 恢复时被扣下的（免费期已过，再下要全额计费）
            "hold": it.get("hold") or "",
            "free_end": fe,
            "free_left_h": free_left_h,
            "added": _num_or(it.get("added"), 0.0),
            "mode": it.get("mode") or "normal",
            "by": it.get("by") or "manual",
            "disk": it.get("disk") or "",
            "keep_hours": _cfg["keep_hours"],
            # 保留状态：前端行内据此在「保留」和「已标记」之间切换
            "keep": (_keeps.get(h) or {}).get("state") or "",
            "keep_cat": (_keeps.get(h) or {}).get("cat") or "",
        })
    items.sort(key=lambda x: -(x["added"] or 0))
    disks = []
    for ds in _disk_state(progress):
        disks.append({"id": ds["id"], "free": ds["free"],
                      "quota": ds["quota"], "used": ds["used"]})
    # ★ error 里混着三种完全不同的东西：候选池拉取失败（限流/网络，等一会儿就好）、
    #   删种失败、手动刷新失败。以前前端只看「有没有 error」就把整个面板换成一行红字，
    #   于是「馒头限流」这种临时状态看起来像刷流整个坏了。
    #   这里给出 error_kind + throttle，让前端分开显示：限流是黄条倒计时，真错误才红。
    left, level = _throttle_state()
    # ★ 只认保鲜期内的错误：_state["error"] 可能还留着几小时前的那次限流
    #   （槽位满时 _auto_fill 根本不刷新它），拿它当「现在正在被限流」会误导用户。
    mode_texts = _mode_err_texts()
    mode_err = "；".join(mode_texts)
    _err = _state.get("error") or ""
    if _err == mode_err:
        err = mode_err                      # 两者一致：以新鲜的分模式错误为准
    elif mode_texts:
        err = mode_err
    elif _err and ("限流" in _err or "馒头站方" in _err):
        err = ""                            # 只剩陈旧的限流/站方波动文案 → 不再上报
        _state["error"] = ""
    else:
        err = _err                          # 删种失败这类真错误照常上报
    if not err:
        kind = ""
    elif err == mode_err and left > 0 and all("限流" in t for t in mode_texts):
        kind = "throttle"
    elif err == mode_err and mode_texts and all("馒头站方" in t for t in mode_texts):
        kind = "site_outage"
    else:
        kind = "error"
    # 「开着却什么都没加」的原因：页面上要能一眼看出来，不用猜。
    _blocked = ""
    if _cfg.get("enabled") and not _state["items"]:
        _blocked = str(_state.get("idle_why") or "")
    # 保留队列：进度从 qB 实时补（保留的种已经转正、不在 tag=brush 里了，需要批量问 qB）
    keep_list = keep_entries()
    need_keep_qb = [
        kp.get("hash") or ""
        for kp in keep_list
        if (kp.get("hash") or "") not in alive
        and kp.get("state") in ("claiming", "downloading", "ingesting")
    ]
    keep_qb = (_qb_infos(need_keep_qb) or {}) if need_keep_qb else {}
    keep_rows = []
    for kp in keep_list:
        h = kp.get("hash") or ""
        info = alive.get(h) or keep_qb.get(h) or {}
        try:
            prog = round(float(info.get("progress") or 0) * 100, 1)
        except (TypeError, ValueError):
            prog = 0.0
        keep_rows.append({
            "hash": h,
            "name": kp.get("name") or (info.get("name") or ""),
            "cat": kp.get("cat") or "",
            "state": kp.get("state") or "claiming",
            "error": kp.get("error") or "",
            "size": int(_num_or(info.get("size") or kp.get("size"), 0)),
            "progress": prog,
            "dest": kp.get("dest") or "",
            "at": _num_or(kp.get("at"), 0.0),
            "at_state": _num_or(kp.get("at_state"), 0.0),
            "tries": int(_num_or(kp.get("tries"), 0)),
            "in_qb": bool(info),
        })
    keep_rows.sort(key=lambda x: -(x["at"] or 0))
    if _started:
        _netcheck_bg()
    qb_ov = _qb_allstats()
    daily_ul_info = _daily_ul_tick(qb_ov=qb_ov)
    net_info = _net_view(qb_conn=(qb_ov or {}).get("conn_status") or "")
    seeding_items = [x for x in items if float(x.get("progress") or 0) >= 99.9]
    b_max_s = max(1, int(_cfg.get("bonus_max_seeders") or 500))
    brush_a = round(sum(float(x.get("bonus_a") or 0) for x in seeding_items), 1)
    # 优先使用全机 qB 做种总时魔（包含媒体库长期保种 + 刷流保种），qB 不可达时回退刷流区估算
    if qb_ov and qb_ov.get("ok"):
        total_a = float(qb_ov.get("bonus_a") or 0.0)
        hourly_b = float(qb_ov.get("bonus_per_h") or 0.0)
        daily_b = int(qb_ov.get("bonus_per_day") or 0)
        seeding_cnt = int(qb_ov.get("seeding") or len(seeding_items))
        cold_cnt = int(qb_ov.get("cold_seeding") or 0)
    else:
        total_a = brush_a
        hourly_b = _est_hourly_bonus(total_a)
        daily_b = int(round(hourly_b * 24.0))
        seeding_cnt = len(seeding_items)
        cold_cnt = sum(1 for x in seeding_items if int(x.get("seeders") or 0) <= b_max_s)
    bonus_summary = {
        "goal": _recycle_goal(),
        "total_a": round(total_a, 1),
        "brush_a": brush_a,
        "hourly": hourly_b,
        "daily": daily_b,
        "seeding_count": seeding_cnt,
        "cold_count": cold_cnt,
    }
    return {
        "enabled": bool(_cfg["enabled"]),
        # frozen = 引擎停机（关开关或代理保护触发）：未下完的种已暂停、clean() 一条都不删。
        "frozen": (not bool(_cfg["enabled"])) or bool(net_info.get("guard_active")),
        "net": net_info,
        "daily_ul": daily_ul_info,
        "bonus_summary": bonus_summary,
        "upload_prio": _upload_prio_view(),
        "dl_yield": _dl_yield_view(),
        "up_protect_dl": _up_protect_dl_view(),
        "qb_iface": _qb_iface_view(),
        "paused_count": sum(1 for x in items if x.get("paused")),
        "holds": sum(1 for x in items if x.get("hold")),
        # 保留（下完自动转正入库）：名单 + 各状态计数
        "keeps": keep_rows,
        "keep_count": len(keep_rows),
        # 「还在路上」= 没挪走的 + 已挪走在下载的 + 已下完等入库的
        "keep_waiting": sum(1 for x in keep_rows
                            if x["state"] in ("claiming", "downloading", "ingesting")),
        "keep_failed": sum(1 for x in keep_rows if x["state"] == "failed"),
        "qb_ok": qb_ok,
        "config": dict(_cfg),
        "items": items,
        "disks": disks,
        "active": len(items),
        # 刷流专项累计（只算 tag=brush）—— 副行里用来和「全部种子」对照
        "uploaded_total": up_total,
        # 本机全量：生涯累计 + 所有种子的做种数 + 实时带宽。页面主指标读这里。
        "qb": qb_ov,
        # 带宽曲线：[ts, 下载, 上传]，页面直接画折线。放状态里而不是前端自己攒，
        # 是为了「切到别的页再回来 / 手机重开」曲线不用从空白重新长。
        "speed_hist": [list(x) for x in _SPEED_HIST],
        "last_round": _state["last_round"],
        "next_api_in": max(0, int(float(_cfg["api_gap_sec"]) -
                                  (time.time() - float(_state["last_api"])))),
        "error": err,
        "error_kind": kind,
        # 馒头限流状态：前端据此显示「约 N 分钟后自动恢复」，并把候选池标成「等一等」
        "throttle": {"left": round(left, 1), "level": level},
        "log": _state["log"][-20:],
        "blocked": _blocked,
        "pool": len(_LAST_CAND.get("rows") or []),
        "stats": dict(_state["stats"]),
    }
