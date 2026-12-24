#!/usr/bin/env python3
"""影视助手（Cinema Hub）「订阅」后台引擎（P1 + P2）。

职责：
  1. 订阅数据持久化（state/subscriptions.json）、30 天删除防重墓碑
     （state/sub_tombstones.json）、按订阅留存的运行日志（state/sub_logs.json）。
  2. 馒头专属令牌桶（总预算 15/min：手动 4 + 最新列表 3 + 关键词 8），
     Prowlarr / 动漫花园不消耗馒头额度；命中限流时全通道暂停、绝不重试。
  3. 双通道发现：
     - 最新列表通道（每 3 分钟拉馒头综合区，仅在有成人订阅时拉成人区），
       通过本地索引（IMDb 精确匹配 + 规范化片名/别名/年份/季）毫秒级匹配。
     - 分档关键词搜索通道（热/温/冷，±20% 抖动，同词 2 分钟共享缓存）。
  4. 过滤、打分、三重去重（订阅 grabbed + 墓碑、qB 现有 hash、资源账本）、
     磁盘余量检查（满盘暂停标红、绝不换盘）、共用加种函数入队。
"""

import collections
import datetime
import json
import math
import os
import random
import re
import secrets
import threading
import time

# ---------------------------------------------------------------- 常量与路径

STATE_DIR = os.environ.get("STATE_DIR", "/state")
SUBS_FILE = os.path.join(STATE_DIR, "subscriptions.json")
TOMBSTONE_FILE = os.path.join(STATE_DIR, "sub_tombstones.json")
LOGS_FILE = os.path.join(STATE_DIR, "sub_logs.json")

MAX_SUBS = max(1, int(os.environ.get("SUB_MAX", "100") or 100))
TOMBSTONE_TTL_SEC = 30 * 86400
MAX_LOGS_PER_SUB = 100
KW_CACHE_TTL_SEC = 120.0
FEED_INTERVAL_SEC = 180.0
FEED_MAX_PAGES = 3
SCHED_TICK_SEC = 5.0
MIN_FREE_MARGIN_BYTES = 2 * 1024 ** 3  # 至少保留 2GB 余量

# 令牌桶（仅馒头请求消耗）：总 15/min = 手动 4 + 最新列表 3 + 关键词 8
TB_TOTAL_PER_MIN = 15
TB_MANUAL_LIMIT = 4
TB_FEED_LIMIT = 3
TB_KW_LIMIT = 8

# 馒头 standard 字段映射（常见 NexusPHP/M-Team standard id）
MTEAM_STANDARD_RES = {
    "1": "1080p",
    "2": "1080p",   # 1080i 归 1080p
    "3": "720p",
    "5": "sd",
    "6": "2160p",   # 4K / 2160p
}

_RES_2160_RE = re.compile(r"(?<![0-9a-z])(?:2160p|4k|uhd)(?![0-9a-z])", re.I)
_RES_1080_RE = re.compile(r"(?<![0-9a-z])(?:1080[pi]|fhd)(?![0-9a-z])", re.I)
_RES_720_RE = re.compile(r"(?<![0-9a-z])(?:720p)(?![0-9a-z])", re.I)
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_IMDB_RE = re.compile(r"(tt\d{6,9})", re.I)
_NORM_RE = re.compile(r"[^0-9a-z\u3400-\u9fff\uf900-\ufaff]+")

# ---------------------------------------------------------------- 运行时依赖注入

_DEPS = {
    "mteam_latest": None,      # (mode, page, size) -> list[dict] (normalized rows)
    "search_source": None,     # (source_id, query) -> list[dict]
    "add_torrent": None,       # (payload_dict) -> dict {ok, hash, cat_key, error}
    "qb_hashes": None,         # () -> set[str] | None
    "qb_info": None,           # () -> dict[hash, {progress, state, dlspeed}] | None
    "ledger_hashes": None,     # () -> set[str]
    "throttle_state": None,    # () -> (left_sec, level)
    "req_stats": None,         # (window_sec) -> dict
    "disk_choices": None,      # () -> dict {disks: [...], default: str}
    "episode_info": None,      # (title) -> dict
    "sub_info": None,          # (title) -> dict
    "tmdb_enrich": None,       # (tmdb_id, kind, season) -> dict
    "local_owned": None,       # (tmdb_id, kind, season, title, aliases) -> dict {owned, episodes}
    "mteam_throttled_cls": None,
}

_LOCK = threading.RLock()
_SUB_EXEC_LOCKS = {}           # sub_id -> threading.Lock（防同一订阅并发重复加种）
_SUB_EXEC_GUARD = threading.Lock()
_SUBS = {}                     # id -> sub dict
_TOMBSTONES = {}               # key/hash -> expire_ts
_LOGS = {}                     # sub_id -> list[dict]
_LOADED = False

# 本地匹配索引（每次增删改重建）
_IDX_IMDB = {}                 # imdb_id -> set[sub_id]
_IDX_TOKEN = {}                # norm_title -> set[sub_id]
_IDX_ALL_IDS = set()

# 最新列表通道状态
_FEED_STATE = {
    "last_run_at": 0.0,
    "next_run_at": 0.0,
    "max_tid_normal": 0,
    "max_tid_adult": 0,
    "last_rows_normal": 0,
    "last_rows_adult": 0,
    "last_hits": 0,
    "last_error": "",
}

# 关键词 2 分钟缓存: (source_id, query_lower) -> (ts, rows)
_KW_CACHE = {}
_KW_CACHE_LOCK = threading.Lock()

# 调度线程
_THREAD = None
_STOP_EV = threading.Event()
_WAKE_EV = threading.Event()
_SCHED_RUNNING = False


# ---------------------------------------------------------------- 工具函数

def _now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_iso(s):
    if not s:
        return 0.0
    try:
        return datetime.datetime.fromisoformat(str(s)).timestamp()
    except Exception:          # noqa: BLE001
        return 0.0


def _iso_from_ts(ts):
    if not ts or ts <= 0:
        return ""
    return datetime.datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")


def _norm(text):
    return _NORM_RE.sub("", str(text or "").lower())


def _norm_imdb(val):
    if not val:
        return ""
    m = _IMDB_RE.search(str(val))
    return m.group(1).lower() if m else ""


def _atomic_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:          # noqa: BLE001
        return default


def _new_sub_id():
    day = datetime.datetime.now().strftime("%Y%m%d")
    return f"sub_{day}_{secrets.token_hex(2)}"


def _jitter(sec):
    return float(sec) * random.uniform(0.8, 1.2)


# ---------------------------------------------------------------- 馒头令牌桶

class MteamTokenBucket:
    """仅对馒头请求计数的滑动窗口令牌桶。

    总预算 15/min：
      - manual: 独立预留 4/min（立即检查 / 试运行）
      - feed:   独立预留 3/min（最新列表通道）
      - kw:     上限 8/min（关键词搜索通道，按 热 > 温 > 冷 调度）
    """

    def __init__(self, total=TB_TOTAL_PER_MIN, manual=TB_MANUAL_LIMIT,
                 feed=TB_FEED_LIMIT, kw=TB_KW_LIMIT, window=60.0):
        self.total = int(total)
        self.limits = {"manual": int(manual), "feed": int(feed), "kw": int(kw)}
        self.window = float(window)
        self._lock = threading.Lock()
        self._events = {k: collections.deque() for k in self.limits}

    def _prune(self, now):
        cutoff = now - self.window
        for dq in self._events.values():
            while dq and dq[0] <= cutoff:
                dq.popleft()

    def try_acquire(self, channel="kw", now=None):
        """尝试消耗 1 个令牌。返回 (ok, wait_sec)。"""
        ch = channel if channel in self.limits else "kw"
        t = time.time() if now is None else float(now)
        with self._lock:
            self._prune(t)
            ch_dq = self._events[ch]
            if len(ch_dq) >= self.limits[ch]:
                wait = max(0.5, (ch_dq[0] + self.window) - t)
                return False, round(wait, 1)
            total_used = sum(len(dq) for dq in self._events.values())
            if total_used >= self.total:
                oldest = min(dq[0] for dq in self._events.values() if dq)
                wait = max(0.5, (oldest + self.window) - t)
                return False, round(wait, 1)
            ch_dq.append(t)
            return True, 0.0

    def snapshot(self, now=None):
        t = time.time() if now is None else float(now)
        with self._lock:
            self._prune(t)
            used = {k: len(dq) for k, dq in self._events.items()}
            total_used = sum(used.values())
            return {
                "total_limit": self.total,
                "total_used": total_used,
                "channels": {
                    k: {"used": used[k], "limit": self.limits[k]}
                    for k in self.limits
                },
            }


TOKEN_BUCKET = MteamTokenBucket()


# ---------------------------------------------------------------- 依赖配置 & 启停

def configure(**kwargs):
    """由 server.py 注入运行时能力。"""
    for k, v in kwargs.items():
        if k in _DEPS:
            _DEPS[k] = v


def _throttle_info():
    fn = _DEPS.get("throttle_state")
    if callable(fn):
        try:
            left, level = fn()
            return max(0.0, float(left or 0)), int(level or 0)
        except Exception:      # noqa: BLE001
            pass
    return 0.0, 0


def _is_throttled_exc(exc):
    cls = _DEPS.get("mteam_throttled_cls")
    if cls and isinstance(exc, cls):
        return True
    msg = str(exc or "").lower()
    return "限流" in msg or "限速" in msg or "throttl" in msg or "頻繁" in msg


def _episode_info(title):
    fn = _DEPS.get("episode_info")
    if callable(fn):
        try:
            return fn(title) or {}
        except Exception:      # noqa: BLE001
            pass
    # 轻量兜底正则（单测无 server 时也可用）
    t = str(title or "")
    m = re.search(r"[Ss](\d{1,2})[Ee](\d{1,4})(?:[-~][Ee]?(\d{1,4}))?", t)
    if m:
        s, e1 = int(m.group(1)), int(m.group(2))
        e2 = int(m.group(3)) if m.group(3) else e1
        return {"season": s, "ep_start": e1, "ep_end": e2, "is_pack": e2 - e1 >= 3, "show": ""}
    m = re.search(r"第\s*(\d{1,4})(?:\s*[-~到至]\s*(\d{1,4}))?\s*[集话話]", t)
    if m:
        e1 = int(m.group(1))
        e2 = int(m.group(2)) if m.group(2) else e1
        return {"season": None, "ep_start": e1, "ep_end": e2, "is_pack": e2 - e1 >= 3, "show": ""}
    m = re.search(r"(?<![A-Za-z0-9])[Ss](\d{1,2})(?![0-9Ee])", t)
    if m:
        return {"season": int(m.group(1)), "ep_start": None, "ep_end": None, "is_pack": True, "show": ""}
    return {"season": None, "ep_start": None, "ep_end": None, "is_pack": False, "show": ""}


def _sub_info(text):
    fn = _DEPS.get("sub_info")
    if callable(fn):
        try:
            return fn(text) or {"zh": "", "hard": False, "label": ""}
        except Exception:      # noqa: BLE001
            pass
    t = str(text or "")
    if re.search(r"简繁|繁简|CHS|CHT|中字|中文字幕|简中|繁中|国语中字|中英", t, re.I):
        return {"zh": "zh", "hard": bool(re.search(r"内嵌|内封|硬字", t)), "label": "中字"}
    return {"zh": "", "hard": False, "label": ""}


# ---------------------------------------------------------------- 持久化与索引

def load_state(force=False):
    global _LOADED
    with _LOCK:
        if _LOADED and not force:
            return
        raw = _read_json(SUBS_FILE, {})
        items = raw.get("items") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        _SUBS.clear()
        now = time.time()
        for it in items or []:
            if not isinstance(it, dict) or not it.get("id"):
                continue
            sub = _normalize_sub(it)
            # 重启时若 next_check_at 已过期，加抖动错开，避免集中补发
            nxt = _parse_iso(sub["state"].get("next_check_at"))
            if sub.get("enabled") and not sub["state"].get("done") and nxt <= now:
                sub["state"]["next_check_at"] = _iso_from_ts(now + random.uniform(10, 90))
            _SUBS[sub["id"]] = sub

        tomb = _read_json(TOMBSTONE_FILE, {})
        _TOMBSTONES.clear()
        if isinstance(tomb, dict):
            for k, exp in tomb.items():
                try:
                    if float(exp) > now:
                        _TOMBSTONES[str(k)] = float(exp)
                except (TypeError, ValueError):
                    pass

        logs = _read_json(LOGS_FILE, {})
        _LOGS.clear()
        if isinstance(logs, dict):
            for sid, arr in logs.items():
                if sid in _SUBS and isinstance(arr, list):
                    _LOGS[sid] = arr[-MAX_LOGS_PER_SUB:]

        _rebuild_index_locked()
        _LOADED = True


def _save_subs_locked():
    payload = {
        "version": 1,
        "updated_at": _now_iso(),
        "items": list(_SUBS.values()),
    }
    try:
        _atomic_json(SUBS_FILE, payload)
    except Exception as exc:   # noqa: BLE001
        print(f"[subscribe] 写入 {SUBS_FILE} 失败: {exc}", flush=True)


def _save_tombstones_locked():
    now = time.time()
    alive = {k: v for k, v in _TOMBSTONES.items() if v > now}
    _TOMBSTONES.clear()
    _TOMBSTONES.update(alive)
    try:
        _atomic_json(TOMBSTONE_FILE, alive)
    except Exception as exc:   # noqa: BLE001
        print(f"[subscribe] 写入 {TOMBSTONE_FILE} 失败: {exc}", flush=True)


def _save_logs_locked():
    try:
        _atomic_json(LOGS_FILE, _LOGS)
    except Exception as exc:   # noqa: BLE001
        print(f"[subscribe] 写入 {LOGS_FILE} 失败: {exc}", flush=True)


def _add_log(sub_id, kind, message, detail=None):
    """记录订阅日志：kind in ('check', 'hit', 'filter', 'add', 'error', 'info')。"""
    entry = {
        "at": _now_iso(),
        "kind": str(kind or "info"),
        "message": str(message or ""),
    }
    if detail is not None:
        entry["detail"] = detail
    with _LOCK:
        arr = _LOGS.setdefault(sub_id, [])
        arr.append(entry)
        if len(arr) > MAX_LOGS_PER_SUB:
            del arr[:-MAX_LOGS_PER_SUB]
        _save_logs_locked()


def _rebuild_index_locked():
    _IDX_IMDB.clear()
    _IDX_TOKEN.clear()
    _IDX_ALL_IDS.clear()
    for sid, sub in _SUBS.items():
        if not sub.get("enabled") or sub.get("state", {}).get("done"):
            continue
        _IDX_ALL_IDS.add(sid)
        tgt = sub.get("target") or {}
        imdb = _norm_imdb(tgt.get("imdb_id"))
        if imdb:
            _IDX_IMDB.setdefault(imdb, set()).add(sid)
        names = [tgt.get("title"), tgt.get("original_title")] + list(tgt.get("aliases") or [])
        for nm in names:
            n = _norm(nm)
            if len(n) >= 2:
                _IDX_TOKEN.setdefault(n, set()).add(sid)


def _normalize_sub(raw):
    """补齐缺省字段，确保结构一致。"""
    tgt_in = raw.get("target") or {}
    mtype = "tv" if str(tgt_in.get("type") or "movie").lower() in ("tv", "series", "anime") else "movie"
    season = None
    if mtype == "tv" and tgt_in.get("season") not in (None, ""):
        try:
            sv = int(tgt_in.get("season"))
            season = sv if sv > 0 else None
        except (TypeError, ValueError):
            season = None
    year = None
    if tgt_in.get("year") not in (None, ""):
        try:
            year = int(str(tgt_in.get("year"))[:4])
        except (TypeError, ValueError):
            year = None
    tmdb_id = None
    if tgt_in.get("tmdb_id") not in (None, ""):
        try:
            tmdb_id = int(tgt_in.get("tmdb_id"))
        except (TypeError, ValueError):
            tmdb_id = None

    aliases = []
    for a in (tgt_in.get("aliases") or []):
        s = str(a or "").strip()
        if s and s not in aliases:
            aliases.append(s)

    target = {
        "tmdb_id": tmdb_id,
        "imdb_id": _norm_imdb(tgt_in.get("imdb_id")),
        "type": mtype,
        "title": str(tgt_in.get("title") or "").strip(),
        "original_title": str(tgt_in.get("original_title") or "").strip(),
        "year": year,
        "season": season,
        "aliases": aliases,
        "poster": str(tgt_in.get("poster") or "").strip(),
        "total_episodes": int(tgt_in.get("total_episodes") or 0),
        "aired_episodes": int(tgt_in.get("aired_episodes") or 0),
        "air_dates": dict(tgt_in.get("air_dates") or {}),
        "tv_status": str(tgt_in.get("tv_status") or "").strip(),
        "tmdb_refreshed_at": str(tgt_in.get("tmdb_refreshed_at") or "").strip(),
    }

    dest_in = raw.get("dest") or {}
    default_cat = "tv" if mtype == "tv" else "movies"
    cat_key = str(dest_in.get("cat_key") or default_cat).strip() or default_cat
    cat_path = str(dest_in.get("cat_path") or "").strip()
    if cat_path and "/" in cat_path:
        cat_key = cat_path.split("/", 1)[0]
    dest = {
        "disk": str(dest_in.get("disk") or "").strip(),
        "cat_key": cat_key,
        "cat_path": cat_path,
    }

    sources = [str(s).strip() for s in (raw.get("sources") or []) if str(s).strip()]
    if not sources:
        sources = ["mteam"]

    rule_in = raw.get("rule") or {}
    res_list = [str(x).lower().strip() for x in (rule_in.get("res") or []) if str(x).strip()]
    backfill = bool(rule_in.get("backfill", False))
    try:
        start_ep = int(rule_in.get("start_episode") or 0)
    except (TypeError, ValueError):
        start_ep = 0
    if mtype == "tv":
        if start_ep <= 0:
            start_ep = 1 if backfill else max(1, target["aired_episodes"] + 1)
    else:
        start_ep = 1

    policy = str(rule_in.get("policy") or "strict").strip().lower()
    if policy not in ("strict", "wait"):
        policy = "strict"

    rule = {
        "res": res_list,
        "subtitle": "zh" if str(rule_in.get("subtitle") or "any").lower() == "zh" else "any",
        "subtitle_loose": bool(rule_in.get("subtitle_loose", True)),
        "include": [str(x).strip() for x in (rule_in.get("include") or []) if str(x).strip()],
        "exclude": [str(x).strip() for x in (rule_in.get("exclude") or []) if str(x).strip()],
        "min_gb": max(0.0, float(rule_in.get("min_gb") or 0)),
        "max_gb": max(0.0, float(rule_in.get("max_gb") or 0)),
        "free_only": bool(rule_in.get("free_only", False)),
        "policy": policy,
        "wait_hours": max(1, min(168, int(rule_in.get("wait_hours") or 24))),
        "backfill": backfill,
        "start_episode": start_ep,
    }

    sched_in = raw.get("schedule") or {}
    try:
        hot_min = max(2, min(1440, int(sched_in.get("hot_interval_min") or 3)))
    except (TypeError, ValueError):
        hot_min = 3
    schedule = {"hot_interval_min": hot_min}

    st_in = raw.get("state") or {}
    state = {
        "tier": str(st_in.get("tier") or "warm"),
        "next_check_at": str(st_in.get("next_check_at") or ""),
        "last_check_at": str(st_in.get("last_check_at") or ""),
        "last_hit_at": str(st_in.get("last_hit_at") or ""),
        "last_error": str(st_in.get("last_error") or ""),
        "disk_paused": bool(st_in.get("disk_paused", False)),
        "alias_cursor": int(st_in.get("alias_cursor") or 0),
        "gap_cursor": int(st_in.get("gap_cursor") or 0),
        "check_seq": int(st_in.get("check_seq") or 0),
        "episodes": dict(st_in.get("episodes") or {}),
        "grabbed": list(st_in.get("grabbed") or []),
        "done": bool(st_in.get("done", False)),
        "unread_hits": int(st_in.get("unread_hits") or 0),
    }

    return {
        "id": str(raw.get("id") or _new_sub_id()),
        "enabled": bool(raw.get("enabled", True)),
        "created_at": str(raw.get("created_at") or _now_iso()),
        "target": target,
        "dest": dest,
        "sources": sources,
        "rule": rule,
        "schedule": schedule,
        "state": state,
    }


# ---------------------------------------------------------------- 分档计算

def compute_tier(sub, now=None):
    """根据 TMDB 播出日期/上映窗口自动分档：hot / warm / cold。"""
    t = time.time() if now is None else float(now)
    today = datetime.date.fromtimestamp(t)
    tgt = sub.get("target") or {}
    mtype = tgt.get("type") or "movie"

    if mtype == "tv":
        air_dates = tgt.get("air_dates") or {}
        nearest_days = None
        for ds in air_dates.values():
            if not ds or len(str(ds)) < 10:
                continue
            try:
                d = datetime.date.fromisoformat(str(ds)[:10])
            except ValueError:
                continue
            diff = abs((d - today).days)
            if nearest_days is None or diff < nearest_days:
                nearest_days = diff
        if nearest_days is not None:
            if nearest_days <= 1:
                return "hot"
            if nearest_days <= 7:
                return "warm"
        tv_st = (tgt.get("tv_status") or "").lower()
        if tv_st in ("ended", "canceled"):
            return "cold"
        # 连载中但 TMDB 尚未填下集日期 → 温档
        if tv_st in ("returning series", "in production"):
            return "warm"
        return "cold"

    # 电影：今年或明年的新片归温档，老片归冷档
    year = tgt.get("year")
    if year:
        if abs(int(year) - today.year) <= 1:
            return "warm"
        return "cold"
    return "warm"


def _tier_interval_sec(sub, tier):
    hot_min = max(2, int((sub.get("schedule") or {}).get("hot_interval_min") or 3))
    if tier == "hot":
        return hot_min * 60.0
    if tier == "warm":
        # 温档默认 15 分钟，但绝不能短于用户设定的检查间隔（避免设为 60 分钟后仍每 15 分钟检查）
        return max(15, hot_min) * 60.0
    return max(240, hot_min) * 60.0


# ---------------------------------------------------------------- 匹配 / 解析 / 过滤 / 打分

def detect_resolution(row):
    """优先用馒头 standard 字段，再用标题/副标题正则补充。"""
    std = str(row.get("standard") or "").strip()
    if std in MTEAM_STANDARD_RES:
        return MTEAM_STANDARD_RES[std]
    text = f"{row.get('title') or ''} {row.get('small_descr') or ''}"
    if _RES_2160_RE.search(text):
        return "2160p"
    if _RES_1080_RE.search(text):
        return "1080p"
    if _RES_720_RE.search(text):
        return "720p"
    return ""


def detect_subtitle(row):
    """返回 (has_zh: bool, certain: 'official'|'keyword'|'', label: str)。"""
    is_mteam = str(row.get("url") or "").startswith("mteam:") or str(row.get("source") or "").startswith("馒头")
    if row.get("sub_official"):
        return True, "official", row.get("sub_label") or "中字（站内标）"
    if is_mteam and "站内标" in str(row.get("sub_label") or ""):
        return True, "official", row.get("sub_label") or "中字（站内标）"
    # 标题 + 副标题关键词
    text = f"{row.get('title') or ''} {row.get('small_descr') or ''}"
    info = _sub_info(text)
    if info.get("zh"):
        return True, "keyword", info.get("label") or "中字"
    if row.get("sub_zh"):
        return True, "keyword", row.get("sub_label") or "中字"
    return False, "", ""


def match_candidate_to_sub(row, sub):
    """判断一条候选资源是否属于该订阅。返回 (matched: bool, reason: str)。"""
    tgt = sub.get("target") or {}
    mtype = tgt.get("type") or "movie"
    title = str(row.get("title") or "")
    small = str(row.get("small_descr") or "")
    combined = f"{title} {small}"

    # 1. IMDb 精确匹配（v1.1 修订 #3）
    sub_imdb = _norm_imdb(tgt.get("imdb_id"))
    row_imdb = _norm_imdb(row.get("imdb"))
    imdb_matched = bool(sub_imdb and row_imdb and sub_imdb == row_imdb)
    if sub_imdb and row_imdb and sub_imdb != row_imdb:
        return False, f"IMDb 不符 ({row_imdb} != {sub_imdb})"

    # 2. 名称/别名匹配（IMDb 已一致则跳过名称检查）
    if not imdb_matched:
        norm_comb = _norm(combined)
        raw_names = [str(n or "").strip() for n in ([tgt.get("title"), tgt.get("original_title")] + list(tgt.get("aliases") or []))]
        norm_pairs = [(raw, _norm(raw)) for raw in raw_names if len(_norm(raw)) >= 2]
        if not norm_pairs:
            return False, "订阅缺少片名"

        def _name_hit(raw_n, norm_n):
            # 短纯 ASCII 片名（如 "It", "Up", "Us", "AI"）要求词边界匹配，避免误中 "edition"/"subtitle"/"group"
            if len(norm_n) <= 3 and norm_n.isascii() and norm_n.isalnum():
                return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(raw_n)}(?![A-Za-z0-9])", combined, re.I))
            return norm_n in norm_comb

        if not any(_name_hit(rn, nn) for rn, nn in norm_pairs):
            return False, "片名/别名不匹配"

        # 电影年份校验：若标题里明确带年份且与目标年份差 > 1，排除同名异片
        if mtype == "movie" and tgt.get("year"):
            years = [int(y) for y in _YEAR_RE.findall(title)]
            if years and all(abs(y - int(tgt["year"])) > 1 for y in years):
                return False, f"年份不符 ({years[0]} != {tgt['year']})"

    # 3. 剧集季号校验
    if mtype == "tv" and tgt.get("season"):
        ep = _episode_info(title)
        cand_s = row.get("season") if row.get("season") is not None else ep.get("season")
        if cand_s is not None and int(cand_s) != int(tgt["season"]):
            return False, f"季号不符 (S{int(cand_s):02d} != S{int(tgt['season']):02d})"

    return True, "IMDb 精确匹配" if imdb_matched else "片名匹配"


def _row_dedup_keys(row):
    keys = []
    ih = str(row.get("info_hash") or "").strip().lower()
    if ih:
        keys.append(ih)
    k = str(row.get("key") or "").strip().lower()
    if k:
        keys.append(k)
    url = str(row.get("url") or "").strip()
    if url.startswith("mteam:"):
        keys.append("mt:" + url[len("mteam:"):].strip().lower())
    return keys


def _get_qb_info_safe():
    """返回 qB 种子状态表 hash -> {progress, state, dlspeed}；qB 不可达时返回 None。"""
    fn = _DEPS.get("qb_info")
    if callable(fn):
        try:
            res = fn()
            if res is None:
                return None
            if isinstance(res, dict):
                return {str(k).strip().lower(): v for k, v in res.items() if k}
        except Exception:      # noqa: BLE001
            return None
    fn_h = _DEPS.get("qb_hashes")
    if callable(fn_h):
        try:
            hs = fn_h()
            if hs is None:
                return None
            return {str(h).strip().lower(): {"progress": 0.0, "state": "", "dlspeed": 0} for h in hs if h}
        except Exception:      # noqa: BLE001
            return None
    return None


def _get_qb_hashes_safe():
    """返回 qB 当前 hash 集合；若 qB 不可达或未配置，返回 None。"""
    info = _get_qb_info_safe()
    return set(info.keys()) if info is not None else None


def _classify_qb_state(qinfo):
    """将 qB 单种信息归类为前端展示态：(code, short_label, pct)。"""
    if not isinstance(qinfo, dict):
        return "downloading", "下载中", 0
    try:
        prog = float(qinfo.get("progress") or 0.0)
    except (TypeError, ValueError):
        prog = 0.0
    pct = max(0, min(100, int(round(prog * 100))))
    st = str(qinfo.get("state") or "").lower()
    dlspeed = int(qinfo.get("dlspeed") or 0)
    if st in ("error", "missingfiles"):
        return "error", "出错", pct
    if prog >= 0.999 or st in ("uploading", "stalledup", "queuedup", "forcedup", "pausedup", "stoppedup", "checkingup"):
        return "pending_organize", "待入库", 100
    if st in ("pauseddl", "stoppeddl"):
        return "paused", (f"暂停 {pct}%" if pct > 0 else "已暂停"), pct
    if st == "stalleddl" and dlspeed <= 0:
        return "stalled", (f"无源 {pct}%" if pct > 0 else "无源 0%"), pct
    return "downloading", (f"{pct}%" if pct > 0 else "下载中"), pct


def notify_qb_deleted(hashes):
    """下载队列主动彻底删除种子时调用：跳过 120s 宽限期，立刻同步订阅状态。"""
    load_state()
    dead = {str(h).strip().lower() for h in (hashes or []) if h}
    if not dead:
        return 0
    touched = 0
    with _LOCK:
        for sid, s in _SUBS.items():
            st = s["state"]
            tgt = s["target"]
            changed = False
            if tgt.get("type") == "tv":
                for ep_str, info in list((st.get("episodes") or {}).items()):
                    h = str((info or {}).get("hash") or "").strip().lower()
                    if h and h in dead:
                        st["episodes"].pop(ep_str, None)
                        changed = True
            for g in (st.get("grabbed") or []):
                h = str(g.get("hash") or "").strip().lower()
                if h and h in dead and g.get("status") != "removed":
                    g["status"] = "removed"
                    changed = True
            if changed:
                if st.get("done"):
                    st["done"] = False
                    _rebuild_index_locked()
                touched += 1
        if touched:
            _save_subs_locked()
    return touched


def _reconcile_sub_state(sub_id, qb_set=None, local_owned=None, grace_sec=120.0):
    """核对订阅记录与「qB 实际任务 + 本地片库」的一致性。

    场景：用户在 qB 放弃下载（删种）或在片库主动删除了影片/某集。
    - 若某集/电影既不在 qB 中，也不在本地片库中（且已超过 120s 宽限期）：
      1. 从 state.episodes 中移除失效记录（UI 分集网格立刻恢复为等待状态，不再假绿）；
      2. 将对应 grabbed 条目标记 status='removed'（保留 hash 防死种死循环，UI 显示「已删除/放弃」）；
      3. 若原本已标 done=True，则重置 done=False 恢复追踪。
    - 若 qB 不可达（qb_set is None），不做清理，避免误删状态。
    返回 bool（是否有状态变更）。
    """
    if qb_set is None:
        return False
    now = time.time()
    changed = False
    local_eps = set(int(e) for e in ((local_owned or {}).get("episodes") or []))
    local_movie = bool((local_owned or {}).get("owned"))

    with _LOCK:
        s = _SUBS.get(sub_id)
        if not s:
            return False
        st = s["state"]
        tgt = s["target"]

        # 1. 核对剧集 episodes
        if tgt.get("type") == "tv":
            stale_eps = []
            for ep_str, info in list((st.get("episodes") or {}).items()):
                if not str(ep_str).isdigit():
                    continue
                ep_num = int(ep_str)
                if ep_num in local_eps:
                    continue
                at_ts = _parse_iso((info or {}).get("at"))
                if at_ts > 0 and now - at_ts < grace_sec:
                    continue
                h = str((info or {}).get("hash") or "").strip().lower()
                if h and h in qb_set:
                    continue
                stale_eps.append(ep_str)
            if stale_eps:
                for ep_str in stale_eps:
                    st["episodes"].pop(ep_str, None)
                changed = True
                if st.get("done"):
                    st["done"] = False
                    _rebuild_index_locked()

        # 2. 核对 grabbed 状态标签（qb / library / removed）
        any_alive_grab = False
        for g in (st.get("grabbed") or []):
            h = str(g.get("hash") or "").strip().lower()
            at_ts = _parse_iso(g.get("at"))
            in_grace = at_ts > 0 and now - at_ts < grace_sec
            in_qb = bool(h and h in qb_set)
            in_lib = False
            if tgt.get("type") == "movie":
                in_lib = local_movie
            else:
                ep_txt = str(g.get("ep") or "")
                m = re.match(r"E(\d+)(?:-E(\d+))?", ep_txt, re.I)
                if m:
                    e1 = int(m.group(1))
                    e2 = int(m.group(2)) if m.group(2) else e1
                    in_lib = any(e in local_eps for e in range(e1, min(e2, e1 + 200) + 1))

            if in_lib:
                new_st = "library"
                any_alive_grab = True
            elif in_qb or (in_grace and g.get("status") != "removed"):
                new_st = "qb"
                any_alive_grab = True
            else:
                new_st = "removed"

            if g.get("status") != new_st:
                g["status"] = new_st
                changed = True

        # 3. 核对电影 done 状态：用户删了电影且 qB 也没了 → 恢复追踪
        if tgt.get("type") == "movie" and st.get("done") and not local_movie and not any_alive_grab:
            st["done"] = False
            _rebuild_index_locked()
            changed = True

        if changed:
            _save_subs_locked()
    return changed


def _collect_existing_hashes():
    """收集 qB + 资源账本中已有的 hash 集合（用于三重去重）。"""
    out = set()
    for dep_name in ("qb_hashes", "ledger_hashes"):
        fn = _DEPS.get(dep_name)
        if callable(fn):
            try:
                res = fn()
                if res:
                    out.update(str(h).strip().lower() for h in res if h)
            except Exception:  # noqa: BLE001
                pass
    return out


def _get_local_owned(sub):
    """查询本地片库已入库情况：返回 {'owned': bool, 'episodes': set[int]}。"""
    fn = _DEPS.get("local_owned")
    if not callable(fn):
        return {"owned": False, "episodes": set()}
    tgt = (sub or {}).get("target") or {}
    try:
        res = fn(
            tgt.get("tmdb_id"),
            tgt.get("type") or "movie",
            tgt.get("season"),
            tgt.get("title") or "",
            list(tgt.get("aliases") or []),
        ) or {}
        eps = {int(e) for e in (res.get("episodes") or []) if str(e).isdigit() or isinstance(e, int)}
        return {"owned": bool(res.get("owned")) or bool(eps), "episodes": eps}
    except Exception:          # noqa: BLE001
        return {"owned": False, "episodes": set()}


def query_local_owned(tmdb_id=None, kind="tv", season=1, title="", aliases=None):
    """供 /api/subs/local 查询本地片库已有影片/集数。"""
    sub_stub = {
        "target": {
            "tmdb_id": tmdb_id,
            "type": kind,
            "season": season,
            "title": title,
            "aliases": aliases or [],
        }
    }
    info = _get_local_owned(sub_stub)
    eps = sorted(info["episodes"])
    return {
        "ok": True,
        "owned": info["owned"],
        "episodes": eps,
        "count": len(eps),
        "max_ep": eps[-1] if eps else 0,
        "next_ep": (eps[-1] + 1) if eps else 1,
    }


def _aired_ep_ceiling(tgt):
    """计算剧集截至今日已播出的最大集号（用于防止无集号 S01 包误抓或误标未播集）。"""
    tot = int((tgt or {}).get("total_episodes") or 0)
    aired = int((tgt or {}).get("aired_episodes") or 0)
    tv_st = str((tgt or {}).get("tv_status") or "").strip().lower()
    if tv_st in ("ended", "canceled") and tot > 0:
        return tot
    air_dates = (tgt or {}).get("air_dates") or {}
    if isinstance(air_dates, dict) and air_dates:
        today = time.strftime("%Y-%m-%d")
        aired_eps = []
        for k, ds in air_dates.items():
            if not str(k).isdigit() or not ds:
                continue
            if str(ds)[:10] <= today:
                aired_eps.append(int(k))
        if aired_eps:
            hi = max(aired_eps)
            return min(hi, tot) if tot > 0 else hi
        return 0
    if aired > 0:
        return min(aired, tot) if tot > 0 else aired
    return tot


def evaluate_candidate(row, sub, existing_hashes=None, local_owned=None):
    """对单条候选执行匹配 + 过滤 + 去重 + 打分。

    返回 dict:
      {matched, ok, decision: 'download'|'skip', reason, score, res, sub_label,
       sub_certain, season, ep_start, ep_end, is_pack, ...}
    """
    matched, match_reason = match_candidate_to_sub(row, sub)
    res = detect_resolution(row)
    has_zh, sub_certain, sub_label = detect_subtitle(row)
    title = str(row.get("title") or "")
    small = str(row.get("small_descr") or "")
    combined_low = f"{title} {small}".lower()
    ep = _episode_info(title)
    cand_s = row.get("season") if row.get("season") is not None else ep.get("season")
    ep_start = row.get("ep_start") if row.get("ep_start") is not None else ep.get("ep_start")
    ep_end = row.get("ep_end") if row.get("ep_end") is not None else ep.get("ep_end")
    is_pack = bool(row.get("is_pack") if row.get("is_pack") is not None else ep.get("is_pack"))
    size_bytes = int(row.get("size_bytes") or 0)
    size_gb = size_bytes / (1024 ** 3) if size_bytes > 0 else 0.0
    seeders = int(row.get("seeders") or 0)
    is_free = bool(row.get("free"))

    base = {
        "title": title,
        "small_descr": small,
        "source": str(row.get("source") or ""),
        "url": str(row.get("url") or ""),
        "key": str(row.get("key") or ""),
        "info_hash": str(row.get("info_hash") or ""),
        "page": str(row.get("page") or ""),
        "size_bytes": size_bytes,
        "size": str(row.get("size") or (f"{size_gb:.2f} GB" if size_gb else "-")),
        "seeders": seeders,
        "free": is_free,
        "discount": str(row.get("discount") or ""),
        "res": res,
        "sub_zh": has_zh,
        "sub_certain": sub_certain,
        "sub_label": sub_label,
        "season": cand_s,
        "ep_start": ep_start,
        "ep_end": ep_end,
        "is_pack": is_pack,
        "matched": matched,
        "match_reason": match_reason,
    }

    if not matched:
        return {**base, "ok": False, "decision": "skip", "reason": f"未匹配: {match_reason}", "score": 0}

    rule = sub.get("rule") or {}
    tgt = sub.get("target") or {}
    st = sub.get("state") or {}

    # 1. 分辨率
    want_res = [str(x).lower() for x in (rule.get("res") or []) if x]
    if want_res and res not in want_res:
        return {**base, "ok": False, "decision": "skip",
                "reason": f"分辨率不符 ({res or '未知'} ∉ {'/'.join(want_res)})", "score": 0}

    # 2. 中字
    if rule.get("subtitle") == "zh":
        is_mteam = str(row.get("url") or "").startswith("mteam:") or str(row.get("source") or "").startswith("馒头")
        if not has_zh:
            return {**base, "ok": False, "decision": "skip", "reason": "无中字", "score": 0}
        if is_mteam and not rule.get("subtitle_loose", True) and sub_certain != "official":
            return {**base, "ok": False, "decision": "skip", "reason": "非站内官方中字标", "score": 0}

    # 3. 仅 Free
    if rule.get("free_only") and not is_free:
        return {**base, "ok": False, "decision": "skip", "reason": "非 Free 资源", "score": 0}

    # 4. 体积范围
    min_gb = float(rule.get("min_gb") or 0)
    max_gb = float(rule.get("max_gb") or 0)
    if size_bytes > 0:
        if min_gb > 0 and size_gb < min_gb:
            return {**base, "ok": False, "decision": "skip",
                    "reason": f"体积过小 ({size_gb:.2f}GB < {min_gb:g}GB)", "score": 0}
        if max_gb > 0 and size_gb > max_gb:
            return {**base, "ok": False, "decision": "skip",
                    "reason": f"体积超限 ({size_gb:.2f}GB > {max_gb:g}GB)", "score": 0}

    # 5. 包含/排除关键词
    for kw in (rule.get("include") or []):
        if kw.lower() not in combined_low:
            return {**base, "ok": False, "decision": "skip", "reason": f"缺少关键词「{kw}」", "score": 0}
    for kw in (rule.get("exclude") or []):
        if kw.lower() in combined_low:
            return {**base, "ok": False, "decision": "skip", "reason": f"命中排除词「{kw}」", "score": 0}

    # 6. 本地片库 & 剧集集号范围与已获取集去重
    local_eps = set(int(e) for e in ((local_owned or {}).get("episodes") or []))
    if tgt.get("type") == "movie":
        if (local_owned or {}).get("owned"):
            return {**base, "ok": False, "decision": "skip", "reason": "本地片库已有", "score": 0}
    else:
        start_ep = max(1, int(rule.get("start_episode") or 1))
        got_eps = {int(k) for k in (st.get("episodes") or {}).keys() if str(k).isdigit()}
        owned_eps = got_eps | local_eps
        if ep_start is not None:
            e_hi = ep_end if ep_end is not None else ep_start
            if e_hi < start_ep:
                return {**base, "ok": False, "decision": "skip",
                        "reason": f"早于起始集 (E{e_hi:02d} < E{start_ep:02d})", "score": 0}
            in_range = list(range(max(ep_start, start_ep), e_hi + 1))
            need_eps = [e for e in in_range if e not in owned_eps]
            if not need_eps:
                if all(e in local_eps for e in in_range):
                    lbl = f"E{in_range[0]:02d}" if len(in_range) == 1 else f"E{in_range[0]:02d}-E{in_range[-1]:02d}"
                    return {**base, "ok": False, "decision": "skip",
                            "reason": f"本地片库已有 ({lbl})", "score": 0}
                return {**base, "ok": False, "decision": "skip", "reason": "目标集数已获取", "score": 0}
        elif start_ep > 1:
            # 没有明确集号区间的整季包（如 S01 Complete）：设了起始集 > 1 时绝不误下
            return {**base, "ok": False, "decision": "skip",
                    "reason": f"无明确集号（已设第 {start_ep} 集起，跳过整季包）", "score": 0}
        else:
            # 无明确集号的 S01 包：若截至今日已播出的集数已全部拥有（如在播剧已收齐 E01-E15，
            # E16-E22 尚未播出），绝不重复抓取只标 S01 的旧包/重压包。
            ceil_ep = _aired_ep_ceiling(tgt)
            if ceil_ep > 0:
                aired_need = [e for e in range(start_ep, ceil_ep + 1) if e not in owned_eps]
                if not aired_need:
                    return {**base, "ok": False, "decision": "skip",
                            "reason": f"已播集（E{start_ep:02d}-E{ceil_ep:02d}）已全部收齐，跳过无集号整季包", "score": 0}
            elif isinstance(tgt.get("air_dates"), dict) and tgt.get("air_dates"):
                # air_dates 非空且 ceil_ep == 0 → 该季尚未开播
                return {**base, "ok": False, "decision": "skip",
                        "reason": "该季尚未开播，跳过无集号整季包", "score": 0}

    # 7. 三重去重：grabbed / tombstones / qB + ledger
    keys = _row_dedup_keys(row)
    grabbed_keys = set()
    for g in (st.get("grabbed") or []):
        if g.get("hash"):
            grabbed_keys.add(str(g["hash"]).lower())
        if g.get("key"):
            grabbed_keys.add(str(g["key"]).lower())
    now_tomb = time.time()
    with _LOCK:
        tomb_hit = any(float(_TOMBSTONES.get(k) or 0) > now_tomb for k in keys)
    if any(k in grabbed_keys for k in keys) or tomb_hit:
        return {**base, "ok": False, "decision": "skip", "reason": "已下载过（历史记录）", "score": 0}
    if existing_hashes and any(k in existing_hashes for k in keys):
        return {**base, "ok": False, "decision": "skip", "reason": "已在 qB 或片库账本中", "score": 0}

    # 8. 打分：满足硬条件 > Free > 做种数 > 分辨率 > 官方中字 > 整季包
    score = 100.0
    if is_free:
        score += 30.0
    if seeders > 0:
        score += min(25.0, math.log10(seeders + 1) * 12.0)
    res_bonus = {"2160p": 15.0, "1080p": 10.0, "720p": 5.0}.get(res, 0.0)
    score += res_bonus
    if sub_certain == "official":
        score += 10.0
    elif sub_certain == "keyword":
        score += 5.0
    if is_pack and tgt.get("type") == "tv" and rule.get("backfill"):
        score += 15.0

    return {**base, "ok": True, "decision": "download", "reason": f"符合条件（{match_reason}）", "score": round(score, 1)}


# ---------------------------------------------------------------- 磁盘检查 & 自动加种

def _check_disk_space(disk_id, size_bytes):
    """检查目标磁盘余量。返回 (ok, err_msg)。绝不自动换盘。"""
    fn = _DEPS.get("disk_choices")
    if not callable(fn):
        return True, ""
    try:
        info = fn() or {}
        disks = info.get("disks") or []
    except Exception:          # noqa: BLE001
        return True, ""
    if not disks:
        return True, ""
    target = None
    want = str(disk_id or "").strip()
    if want:
        for d in disks:
            if d.get("id") == want:
                target = d
                break
        if not target:
            return False, f"目标磁盘「{want}」不存在或已离线"
    else:
        for d in disks:
            if d.get("is_default"):
                target = d
                break
        if not target:
            target = disks[0]

    if not target.get("online", True):
        return False, f"目标磁盘「{target.get('label') or target.get('id')}」已离线"
    if not target.get("writable", True):
        return False, f"目标磁盘「{target.get('label') or target.get('id')}」为只读"
    free = int(target.get("free") or 0)
    need = max(int(size_bytes or 0) + MIN_FREE_MARGIN_BYTES, MIN_FREE_MARGIN_BYTES)
    if "free" in target and free < need:
        return False, (
            f"目标磁盘「{target.get('label') or target.get('id')}」剩余空间不足"
            f"（剩余 {free / 1024**3:.1f}GB，需要 {need / 1024**3:.1f}GB），已暂停订阅"
        )
    return True, ""


def _sub_exec_lock(sub_id):
    """按订阅 ID 获取串行执行锁，防止手动检查 / 定时调度 / 最新列表并发重复加种。"""
    with _SUB_EXEC_GUARD:
        lk = _SUB_EXEC_LOCKS.get(sub_id)
        if lk is None:
            lk = threading.Lock()
            _SUB_EXEC_LOCKS[sub_id] = lk
        return lk


def _candidate_sort_key(ev):
    """候选排序：会下载的在前 → 做种数最多优先 → 综合评分降序。"""
    return (
        0 if ev.get("decision") == "download" else 1,
        -int(ev.get("seeders") or 0),
        -float(ev.get("score") or 0.0),
    )


def _select_best_candidates(evaluated, sub, local_owned=None):
    """从已评估并按做种数降序排列的候选中，按影片/集数去重挑选最优项。

    - 电影：只选做种数最多的 1 条。
    - 剧集：同一集命中多个候选时，只选做种数最多的 1 条；合集包仅在包含尚未覆盖的缺失集时入选。
    """
    ordered = sorted(evaluated, key=_candidate_sort_key)
    selected = []
    picked_eps = set()
    tgt = sub.get("target") or {}
    rule = sub.get("rule") or {}
    st = sub.get("state") or {}
    start_ep = max(1, int(rule.get("start_episode") or 1))
    owned_eps = (
        {int(k) for k in (st.get("episodes") or {}).keys() if str(k).isdigit()}
        | set(int(e) for e in ((local_owned or {}).get("episodes") or []))
    )

    for ev in ordered:
        if ev.get("decision") != "download":
            continue
        if tgt.get("type") == "movie":
            selected.append(ev)
            break
        e1 = ev.get("ep_start")
        e2 = ev.get("ep_end") if ev.get("ep_end") is not None else e1
        if e1 is not None:
            in_range = {e for e in range(max(int(e1), start_ep), int(e2) + 1)}
            uncovered = in_range - picked_eps - owned_eps
            if not uncovered:
                continue
            selected.append(ev)
            picked_eps.update(in_range)
        else:
            # 整季包等无单集号：只有尚未选过任何包且尚未选单集时取做种数最多的 1 个
            if not selected:
                selected.append(ev)
                break
    return selected


def _grab_candidate(sub, ev_row, local_owned=None):
    """执行加种并更新订阅状态。返回 (ok, msg)。"""
    add_fn = _DEPS.get("add_torrent")
    if not callable(add_fn):
        return False, "未配置加种函数"

    dest = sub.get("dest") or {}
    tgt = sub.get("target") or {}
    ok_disk, disk_err = _check_disk_space(dest.get("disk"), ev_row.get("size_bytes") or 0)
    if not ok_disk:
        with _LOCK:
            s = _SUBS.get(sub["id"])
            if s:
                s["enabled"] = False
                s["state"]["disk_paused"] = True
                s["state"]["last_error"] = disk_err
                _rebuild_index_locked()
                _save_subs_locked()
        _add_log(sub["id"], "error", disk_err)
        return False, disk_err

    payload = {
        "url": ev_row.get("url") or "",
        "name": ev_row.get("title") or "",
        "free": bool(ev_row.get("free")),
        "cat_key": dest.get("cat_key") or ("tv" if tgt.get("type") == "tv" else "movies"),
        "cat_path": dest.get("cat_path") or "",
        "disk": dest.get("disk") or "",
        "meta": {
            "title": tgt.get("title") or "",
            "year": str(tgt.get("year") or ""),
            "tmdb_id": tgt.get("tmdb_id"),
            "season": tgt.get("season"),
            "episode": ev_row.get("ep_start"),
            "kind": tgt.get("type") or "movie",
        },
    }
    try:
        res = add_fn(payload) or {}
    except Exception as exc:     # noqa: BLE001
        err = f"加种异常: {exc}"
        with _LOCK:
            s = _SUBS.get(sub["id"])
            if s:
                s["state"]["last_error"] = err
                _save_subs_locked()
        _add_log(sub["id"], "error", err, {"title": ev_row.get("title")})
        return False, err

    if not res.get("ok"):
        err = str(res.get("error") or "qBittorrent 拒绝了任务")
        with _LOCK:
            s = _SUBS.get(sub["id"])
            if s:
                s["state"]["last_error"] = err
                _save_subs_locked()
        _add_log(sub["id"], "error", f"加种失败: {err}", {"title": ev_row.get("title")})
        return False, err

    ih = str(res.get("hash") or ev_row.get("info_hash") or "").strip().lower()
    now_iso = _now_iso()
    ep_label = ""
    if ev_row.get("ep_start") is not None:
        e1 = int(ev_row["ep_start"])
        e2 = int(ev_row["ep_end"]) if ev_row.get("ep_end") is not None else e1
        ep_label = f"E{e1:02d}" if e1 == e2 else f"E{e1:02d}-E{e2:02d}"

    with _LOCK:
        s = _SUBS.get(sub["id"])
        if s:
            st = s["state"]
            st["last_hit_at"] = now_iso
            st["last_error"] = ""
            st["disk_paused"] = False
            st["unread_hits"] = int(st.get("unread_hits") or 0) + 1
            st["grabbed"].insert(0, {
                "hash": ih,
                "key": ev_row.get("key") or "",
                "name": ev_row.get("title") or "",
                "source": ev_row.get("source") or "",
                "res": ev_row.get("res") or "",
                "sub": ev_row.get("sub_label") or "",
                "ep": ep_label,
                "at": now_iso,
            })
            st["grabbed"] = st["grabbed"][:100]

            # 更新剧集获取记录（含整季包兜底：无 ep_start 但有 total_episodes 时标记 1..total）
            if s["target"]["type"] == "tv":
                qual = "/".join(x for x in (ev_row.get("res"), "zh" if ev_row.get("sub_zh") else "") if x) or "ok"
                if ev_row.get("ep_start") is not None:
                    e1 = int(ev_row["ep_start"])
                    e2 = int(ev_row["ep_end"]) if ev_row.get("ep_end") is not None else e1
                    for e in range(e1, min(e2, e1 + 200) + 1):
                        st["episodes"][str(e)] = {
                            "got": qual,
                            "hash": ih,
                            "title": ev_row.get("title") or "",
                            "at": now_iso,
                        }
                elif ev_row.get("is_pack"):
                    # 整季包兜底：上限严格限制在已播出集数（_aired_ep_ceiling），
                    # 绝不把未来未播出的集提前标成已抓取，避免真正播出时漏抓。
                    ceil_pack = _aired_ep_ceiling(s["target"])
                    tot_pack = min(ceil_pack, 300) if ceil_pack > 0 else 0
                    for e in range(1, tot_pack + 1):
                        st["episodes"].setdefault(str(e), {
                            "got": qual,
                            "hash": ih,
                            "title": ev_row.get("title") or "",
                            "at": now_iso,
                        })

            # 完结判定（合并订阅已抓集与本地片库已有集）
            if s["target"]["type"] == "movie":
                st["done"] = True
                _rebuild_index_locked()
            else:
                tv_st = (s["target"].get("tv_status") or "").lower()
                tot = int(s["target"].get("total_episodes") or 0)
                start_ep = max(1, int(s["rule"].get("start_episode") or 1))
                if tv_st in ("ended", "canceled") and tot >= start_ep:
                    local_eps = set(int(e) for e in ((local_owned or {}).get("episodes") or []))
                    all_owned = {int(k) for k in st["episodes"].keys() if str(k).isdigit()} | local_eps
                    if all(e in all_owned for e in range(start_ep, tot + 1)):
                        st["done"] = True
                        _rebuild_index_locked()
            _save_subs_locked()

    _add_log(sub["id"], "add", f"已自动加种: {ev_row.get('title')}", {
        "source": ev_row.get("source"),
        "res": ev_row.get("res"),
        "sub": ev_row.get("sub_label"),
        "ep": ep_label,
        "hash": ih,
    })
    return True, f"已加入下载队列: {ev_row.get('title')}"


# ---------------------------------------------------------------- 搜索与缓存

def _search_one_source(src_id, query, channel="kw", use_cache=True, imdb=None):
    """查询单个源。仅馒头源消耗令牌桶并受限流保护；馒头源支持按 imdb 直搜。返回 (rows, err)。"""
    is_mteam = src_id in ("mteam", "mteam_adult")
    imdb_use = _norm_imdb(imdb) if is_mteam else ""
    ckey = (src_id, str(query or "").strip().lower(), imdb_use)
    now = time.time()
    if use_cache:
        with _KW_CACHE_LOCK:
            hit = _KW_CACHE.get(ckey)
            if hit and now - hit[0] < KW_CACHE_TTL_SEC:
                return list(hit[1]), ""

    if is_mteam:
        left, _ = _throttle_info()
        if left > 0:
            return [], f"馒头限流中，约 {int(left)} 秒后恢复"
        ok_tb, wait_s = TOKEN_BUCKET.try_acquire(channel)
        if not ok_tb:
            return [], f"令牌桶已满（约 {int(wait_s)} 秒后可用）"

    fn = _DEPS.get("search_source")
    if not callable(fn):
        return [], "未配置搜索函数"
    try:
        if imdb_use:
            try:
                rows = fn(src_id, query, imdb=imdb_use) or []
            except TypeError:
                rows = fn(src_id, query) or []
        else:
            rows = fn(src_id, query) or []
    except Exception as exc:     # noqa: BLE001
        if _is_throttled_exc(exc):
            return [], f"馒头限流: {exc}"
        return [], f"{src_id}: {exc}"

    with _KW_CACHE_LOCK:
        _KW_CACHE[ckey] = (time.time(), list(rows))
        if len(_KW_CACHE) > 200:
            oldest = sorted(_KW_CACHE.items(), key=lambda kv: kv[1][0])[:100]
            for k, _ in oldest:
                _KW_CACHE.pop(k, None)
    return rows, ""


def _missing_aired_episodes(sub, local_owned):
    """找出剧集 [start_episode .. 已播最高集] 中本地片库与订阅都缺失的集号列表（按最新优先倒序）。"""
    tgt = sub.get("target") or {}
    if tgt.get("type") != "tv":
        return []
    start_ep = max(1, int((sub.get("rule") or {}).get("start_episode") or 1))
    local_eps = set(int(e) for e in ((local_owned or {}).get("episodes") or []))
    got_eps = {int(k) for k in ((sub.get("state") or {}).get("episodes") or {}).keys() if str(k).isdigit()}
    owned = local_eps | got_eps
    hi = max(int(tgt.get("aired_episodes") or 0), max(local_eps, default=0))
    if hi < start_ep:
        return []
    # 长篇番剧（如 1180 集且从第 1 集补全）不再静默返回空，最多回溯最近 1500 集并按最新集优先补齐
    lo = max(start_ep, hi - 1500)
    return [e for e in range(hi, lo - 1, -1) if e not in owned]


def _pick_query_term(sub, advance=False):
    """每轮 1 个查询词：优先中文名，搜不到下轮换别名。"""
    tgt = sub.get("target") or {}
    terms = []
    for t in [tgt.get("title"), tgt.get("original_title")] + list(tgt.get("aliases") or []):
        s = str(t or "").strip()
        if s and s not in terms:
            terms.append(s)
    if not terms:
        return ""
    cur = int((sub.get("state") or {}).get("alias_cursor") or 0)
    term = terms[cur % len(terms)]
    if advance:
        sub["state"]["alias_cursor"] = (cur + 1) % len(terms)
    return term


def run_check_for_sub(sub_id, dryrun=False, channel="manual"):
    """对单条订阅执行一次搜索检查（或试运行）。"""
    load_state()
    exec_lock = _sub_exec_lock(sub_id)
    if not dryrun:
        if not exec_lock.acquire(blocking=False):
            return {"ok": False, "error": "该订阅正在检查中，请稍候"}
    try:
        return _run_check_for_sub_impl(sub_id, dryrun=dryrun, channel=channel)
    finally:
        if not dryrun:
            exec_lock.release()


def _run_check_for_sub_impl(sub_id, dryrun=False, channel="manual"):
    qb_set = _get_qb_hashes_safe()
    with _LOCK:
        sub = _SUBS.get(sub_id)
        if not sub:
            return {"ok": False, "error": "订阅不存在"}
        sub_copy = json.loads(json.dumps(sub))

    local_owned = _get_local_owned(sub_copy)
    if _reconcile_sub_state(sub_id, qb_set=qb_set, local_owned=local_owned):
        with _LOCK:
            sub = _SUBS.get(sub_id)
            if not sub:
                return {"ok": False, "error": "订阅不存在"}
            sub_copy = json.loads(json.dumps(sub))

    term = _pick_query_term(sub_copy, advance=False)
    imdb_id = _norm_imdb(sub_copy["target"].get("imdb_id"))
    if not term and not imdb_id:
        return {"ok": False, "error": "订阅缺少片名"}

    missing_eps = _missing_aired_episodes(sub_copy, local_owned)
    check_seq = int(sub_copy["state"].get("check_seq") or 0)
    gap_ep = None
    # 定时轮询在偶数轮查最新 200 条（按 IMDb 或片名），奇数轮若有已播缺集则定向直搜 1 个缺集
    if not dryrun and channel != "manual" and missing_eps and (check_seq % 2 == 1):
        gcur = int(sub_copy["state"].get("gap_cursor") or 0)
        gap_ep = missing_eps[gcur % len(missing_eps)]

    def _run_search(target_ep=None):
        rows_acc, seen, errs = [], set(), []
        for src in (sub_copy.get("sources") or ["mteam"]):
            is_mt = src in ("mteam", "mteam_adult")
            if is_mt and imdb_id:
                q_use = str(target_ep) if target_ep is not None else ""
                rows, err = _search_one_source(src, q_use, channel=channel, use_cache=not dryrun, imdb=imdb_id)
            else:
                q_use = f"{term} {target_ep}" if target_ep is not None else term
                rows, err = _search_one_source(src, q_use, channel=channel, use_cache=not dryrun, imdb=None)
            if err:
                errs.append(err)
            for r in rows:
                dk = str(r.get("key") or r.get("info_hash") or r.get("url") or r.get("title") or "")
                if dk and dk in seen:
                    continue
                if dk:
                    seen.add(dk)
                rows_acc.append(r)
        return rows_acc, errs

    all_rows, errors = _run_search(gap_ep)
    query_label = (
        f"{imdb_id} E{gap_ep}" if (imdb_id and gap_ep is not None)
        else (f"{term} E{gap_ep}" if gap_ep is not None else (f"{imdb_id} ({term})" if imdb_id else term))
    )

    existing_hashes = _collect_existing_hashes()
    evaluated = [evaluate_candidate(r, sub_copy, existing_hashes, local_owned) for r in all_rows]
    # 排序：会下载的在前，同条件按做种数（seeders）最多优先
    evaluated.sort(key=_candidate_sort_key)

    selected = _select_best_candidates(evaluated, sub_copy, local_owned)

    # 手动点击「检查」且常规最新 200 条未命中，但存在已播缺集时，顺手补查 1 个缺集
    if not dryrun and channel == "manual" and not selected and gap_ep is None and missing_eps:
        gcur = int(sub_copy["state"].get("gap_cursor") or 0)
        gap_ep = missing_eps[gcur % len(missing_eps)]
        gap_rows, gap_errs = _run_search(gap_ep)
        errors.extend(gap_errs)
        if gap_rows:
            all_rows.extend(gap_rows)
            gap_eval = [evaluate_candidate(r, sub_copy, existing_hashes, local_owned) for r in gap_rows]
            evaluated.extend(gap_eval)
            evaluated.sort(key=_candidate_sort_key)
            selected = _select_best_candidates(evaluated, sub_copy, local_owned)
            query_label += f" + 补查 E{gap_ep}"

    selected_ids = {id(ev) for ev in selected}

    if dryrun:
        # 试运行里把同集次优候选标明「同集已有做种更多版本」，避免误以为会重复下
        annotated = []
        for ev in evaluated[:60]:
            if ev["decision"] == "download" and id(ev) not in selected_ids:
                annotated.append({**ev, "decision": "skip", "reason": "同集已有做种数更多的版本"})
            else:
                annotated.append(ev)
        annotated.sort(key=_candidate_sort_key)
        return {
            "ok": True,
            "query": query_label,
            "total": len(evaluated),
            "would_download": len(selected),
            "errors": errors,
            "items": annotated,
        }

    # 真实检查：只下载每部/每集做种数最多的最优候选
    grabbed_now = []
    for ev in selected:
        ok, msg = _grab_candidate(sub_copy, ev, local_owned=local_owned)
        if ok:
            grabbed_now.append(ev["title"])
        else:
            errors.append(msg)
            # 磁盘满 / 离线 / 限流拒绝时立刻停止本轮其余加种，避免连续撞击接口
            if any(k in msg for k in ("空间不足", "离线", "只读", "限流", "拒绝")):
                break

    now = time.time()
    with _LOCK:
        s = _SUBS.get(sub_id)
        if s:
            s["state"]["last_check_at"] = _now_iso()
            s["state"]["check_seq"] = check_seq + 1
            if gap_ep is not None:
                s["state"]["gap_cursor"] = int(s["state"].get("gap_cursor") or 0) + 1
            if grabbed_now:
                s["state"]["alias_cursor"] = 0
                s["state"]["last_error"] = ""
            else:
                # 没走 IMDb 直搜且有缺集或 0 结果时，轮换下一个别名
                if (not imdb_id) and (len(all_rows) == 0 or missing_eps) and not errors:
                    _pick_query_term(s, advance=True)
                if errors:
                    s["state"]["last_error"] = "；".join(errors[:2])
                elif not s["state"].get("disk_paused"):
                    s["state"]["last_error"] = ""
            tier = compute_tier(s, now)
            s["state"]["tier"] = tier
            s["state"]["next_check_at"] = _iso_from_ts(now + _jitter(_tier_interval_sec(s, tier)))
            _save_subs_locked()

    _add_log(
        sub_id,
        "hit" if grabbed_now else "check",
        f"检查「{query_label}」：扫 {len(all_rows)} 条，命中加种 {len(grabbed_now)} 条"
        + (f"（异常: {errors[0]}）" if errors else ""),
    )
    return {
        "ok": True,
        "query": query_label,
        "scanned": len(all_rows),
        "grabbed": grabbed_now,
        "errors": errors,
    }


def dryrun_preview(raw_sub):
    """保存前试运行（无需落盘）。"""
    sub = _normalize_sub(raw_sub or {})
    term = _pick_query_term(sub, advance=False)
    imdb_id = _norm_imdb(sub["target"].get("imdb_id"))
    if not term and not imdb_id:
        return {"ok": False, "error": "请先填写或选择影片"}
    all_rows, seen_keys, errors = [], set(), []
    for src in (sub.get("sources") or ["mteam"]):
        is_mt = src in ("mteam", "mteam_adult")
        if is_mt and imdb_id:
            rows, err = _search_one_source(src, "", channel="manual", use_cache=True, imdb=imdb_id)
        else:
            rows, err = _search_one_source(src, term, channel="manual", use_cache=True, imdb=None)
        if err:
            errors.append(err)
        for r in rows:
            dk = str(r.get("key") or r.get("info_hash") or r.get("url") or r.get("title") or "")
            if dk and dk in seen_keys:
                continue
            if dk:
                seen_keys.add(dk)
            all_rows.append(r)
    existing_hashes = _collect_existing_hashes()
    local_owned = _get_local_owned(sub)
    evaluated = [evaluate_candidate(r, sub, existing_hashes, local_owned) for r in all_rows]
    evaluated.sort(key=_candidate_sort_key)
    selected = _select_best_candidates(evaluated, sub, local_owned)
    selected_ids = {id(ev) for ev in selected}
    annotated = []
    for ev in evaluated[:60]:
        if ev["decision"] == "download" and id(ev) not in selected_ids:
            annotated.append({**ev, "decision": "skip", "reason": "同集已有做种数更多的版本"})
        else:
            annotated.append(ev)
    annotated.sort(key=_candidate_sort_key)
    return {
        "ok": True,
        "query": f"{imdb_id} ({term})" if imdb_id else term,
        "total": len(evaluated),
        "would_download": len(selected),
        "errors": errors,
        "items": annotated,
    }


# ---------------------------------------------------------------- 最新列表通道

def _match_feed_row_candidates(row):
    """用本地索引毫秒级找出可能匹配的订阅 id 集合。"""
    cands = set()
    imdb = _norm_imdb(row.get("imdb"))
    with _LOCK:
        if imdb and imdb in _IDX_IMDB:
            cands.update(_IDX_IMDB[imdb])
        comb = _norm(f"{row.get('title') or ''} {row.get('small_descr') or ''}")
        if comb:
            for tok, sids in _IDX_TOKEN.items():
                if tok in comb:
                    cands.update(sids)
    return cands


def _poll_mteam_feed():
    """最新列表通道：综合区 1 次覆盖电影+剧集；成人区仅在有成人订阅时拉取。"""
    latest_fn = _DEPS.get("mteam_latest")
    if not callable(latest_fn):
        return
    left, _ = _throttle_info()
    if left > 0:
        _FEED_STATE["last_error"] = f"馒头限流中（约 {int(left)} 秒）"
        return

    with _LOCK:
        active_subs = [s for s in _SUBS.values() if s.get("enabled") and not s["state"].get("done")]
        need_normal = any("mteam" in (s.get("sources") or []) for s in active_subs)
        need_adult = any("mteam_adult" in (s.get("sources") or []) for s in active_subs)

    if not need_normal and not need_adult:
        return

    modes = []
    if need_normal:
        modes.append("normal")
    if need_adult:
        modes.append("adult")

    existing_hashes = None
    total_hits = 0
    _FEED_STATE["last_run_at"] = time.time()
    _FEED_STATE["last_error"] = ""

    for mode in modes:
        tid_key = "max_tid_adult" if mode == "adult" else "max_tid_normal"
        rows_key = "last_rows_adult" if mode == "adult" else "last_rows_normal"
        prev_max = int(_FEED_STATE.get(tid_key) or 0)
        new_max = prev_max
        fetched = []

        for pg in range(1, FEED_MAX_PAGES + 1):
            ok_tb, _ = TOKEN_BUCKET.try_acquire("feed")
            if not ok_tb:
                break
            try:
                rows = latest_fn(mode, pg, 100) or []
            except Exception as exc:  # noqa: BLE001
                _FEED_STATE["last_error"] = str(exc)
                if _is_throttled_exc(exc):
                    return
                break
            if not rows:
                break
            all_new = True
            for r in rows:
                tid = 0
                url = str(r.get("url") or "")
                if url.startswith("mteam:"):
                    try:
                        tid = int(url[len("mteam:"):])
                    except ValueError:
                        tid = 0
                if tid > new_max:
                    new_max = tid
                if prev_max > 0 and tid > 0 and tid <= prev_max:
                    all_new = False
                    continue
                fetched.append(r)
            if not all_new or prev_max == 0:
                # 首次启动只看第 1 页，不翻 3 页
                break

        _FEED_STATE[tid_key] = new_max
        _FEED_STATE[rows_key] = len(fetched)

        src_id = "mteam_adult" if mode == "adult" else "mteam"
        # 先按订阅分组收集本轮最新列表的候选，再按做种数降序挑选最优，避免同集下到做种少的版本
        by_sub = {}
        for r in fetched:
            cand_sids = _match_feed_row_candidates(r)
            for sid in cand_sids:
                by_sub.setdefault(sid, []).append(r)

        qb_set = _get_qb_hashes_safe()
        for sid, cand_rows in by_sub.items():
            exec_lock = _sub_exec_lock(sid)
            if not exec_lock.acquire(blocking=False):
                continue
            try:
                with _LOCK:
                    sub = _SUBS.get(sid)
                    if not sub or not sub.get("enabled") or sub["state"].get("done"):
                        continue
                    if src_id not in (sub.get("sources") or []):
                        continue
                    sub_copy = json.loads(json.dumps(sub))
                if existing_hashes is None:
                    existing_hashes = _collect_existing_hashes()
                local_owned = _get_local_owned(sub_copy)
                if _reconcile_sub_state(sid, qb_set=qb_set, local_owned=local_owned):
                    with _LOCK:
                        sub = _SUBS.get(sid)
                        if not sub or not sub.get("enabled") or sub["state"].get("done"):
                            continue
                        sub_copy = json.loads(json.dumps(sub))
                evaluated = [evaluate_candidate(r, sub_copy, existing_hashes, local_owned) for r in cand_rows]
                selected = _select_best_candidates(evaluated, sub_copy, local_owned)
                selected_ids = {id(ev) for ev in selected}
                for ev in selected:
                    ok, msg = _grab_candidate(sub_copy, ev, local_owned=local_owned)
                    if ok:
                        total_hits += 1
                        if ev.get("info_hash"):
                            existing_hashes.add(ev["info_hash"].lower())
                        if ev.get("key"):
                            existing_hashes.add(ev["key"].lower())
                    elif any(k in msg for k in ("空间不足", "离线", "只读", "限流", "拒绝")):
                        break
                for ev in evaluated:
                    if ev["matched"] and id(ev) not in selected_ids:
                        reason = "同集已有做种数更多的版本" if ev["decision"] == "download" else ev["reason"]
                        _add_log(sid, "filter", f"最新列表跳过「{ev['title']}」: {reason}")
            finally:
                exec_lock.release()

    _FEED_STATE["last_hits"] = total_hits


# ---------------------------------------------------------------- 后台调度循环

def _scheduler_loop():
    global _SCHED_RUNNING
    _SCHED_RUNNING = True
    load_state()
    _FEED_STATE["next_run_at"] = time.time() + 15.0
    while not _STOP_EV.is_set():
        try:
            now = time.time()
            left, _ = _throttle_info()
            # 1. 最新列表通道（每 3 分钟）
            if left <= 0 and now >= _FEED_STATE.get("next_run_at", 0.0):
                _FEED_STATE["next_run_at"] = now + FEED_INTERVAL_SEC
                try:
                    _poll_mteam_feed()
                except Exception as exc:  # noqa: BLE001
                    _FEED_STATE["last_error"] = str(exc)

            # 2. 关键词搜索通道：按 热 > 温 > 冷 挑一条到期订阅
            tier_rank = {"hot": 0, "warm": 1, "cold": 2}
            due = []
            with _LOCK:
                for sid, s in _SUBS.items():
                    if not s.get("enabled") or s["state"].get("done"):
                        continue
                    nxt = _parse_iso(s["state"].get("next_check_at"))
                    if nxt <= now:
                        # 限流期间跳过只含馒头的订阅，但允许纯 Prowlarr/dmhy 继续
                        srcs = s.get("sources") or []
                        only_mteam = all(x in ("mteam", "mteam_adult") for x in srcs)
                        if left > 0 and only_mteam:
                            continue
                        tr = tier_rank.get(s["state"].get("tier") or "warm", 1)
                        due.append((tr, nxt, sid))
            if due:
                due.sort()
                _, _, pick_sid = due[0]
                try:
                    _maybe_refresh_tmdb_for_sub(pick_sid)
                    run_check_for_sub(pick_sid, dryrun=False, channel="kw")
                except Exception as exc:  # noqa: BLE001
                    _add_log(pick_sid, "error", f"定时检查异常: {exc}")
        except Exception as exc:  # noqa: BLE001
            print(f"[subscribe] 调度循环异常: {exc}", flush=True)

        _WAKE_EV.wait(timeout=SCHED_TICK_SEC)
        _WAKE_EV.clear()
    _SCHED_RUNNING = False


def start():
    global _THREAD
    load_state()
    if _THREAD and _THREAD.is_alive():
        return False
    _STOP_EV.clear()
    _THREAD = threading.Thread(target=_scheduler_loop, name="subscribe-sched", daemon=True)
    _THREAD.start()
    return True


def stop():
    _STOP_EV.set()
    _WAKE_EV.set()


# ---------------------------------------------------------------- CRUD & API 辅助

def _enrich_target_from_tmdb(sub):
    """创建/更新时从 TMDB 补全 imdb_id、总集数、已播集数、播出日期、状态、别名。"""
    fn = _DEPS.get("tmdb_enrich")
    tgt = sub.get("target") or {}
    if not callable(fn) or not tgt.get("tmdb_id"):
        return
    try:
        info = fn(tgt["tmdb_id"], tgt.get("type") or "movie", tgt.get("season")) or {}
    except Exception:          # noqa: BLE001
        return
    if info.get("imdb_id") and not tgt.get("imdb_id"):
        tgt["imdb_id"] = _norm_imdb(info["imdb_id"])
    if info.get("original_title") and not tgt.get("original_title"):
        tgt["original_title"] = str(info["original_title"]).strip()
    if info.get("poster") and not tgt.get("poster"):
        tgt["poster"] = str(info["poster"]).strip()
    if info.get("year") and not tgt.get("year"):
        try:
            tgt["year"] = int(str(info["year"])[:4])
        except ValueError:
            pass
    if info.get("tv_status"):
        tgt["tv_status"] = str(info["tv_status"])
    if info.get("total_episodes") is not None:
        tgt["total_episodes"] = int(info["total_episodes"] or 0)
    if info.get("aired_episodes") is not None:
        tgt["aired_episodes"] = int(info["aired_episodes"] or 0)
    if info.get("air_dates"):
        tgt["air_dates"] = dict(info["air_dates"])
    for al in (info.get("aliases") or []):
        s = str(al or "").strip()
        if s and s != tgt.get("title") and s not in tgt["aliases"]:
            tgt["aliases"].append(s)
    tgt["tmdb_refreshed_at"] = _now_iso()


def _maybe_refresh_tmdb_for_sub(sub_id, max_age_sec=86400.0):
    """每 24 小时自动刷新一次活跃剧集的 TMDB 集数/播出日期/完结状态，防止长篇连载数据过期。"""
    with _LOCK:
        s = _SUBS.get(sub_id)
        if not s or not s.get("enabled") or s["state"].get("done"):
            return
        tgt = s["target"]
        if tgt.get("type") != "tv" or not tgt.get("tmdb_id"):
            return
        last = _parse_iso(tgt.get("tmdb_refreshed_at"))
        if last > 0 and (time.time() - last) < max_age_sec:
            return
        snap = json.loads(json.dumps(s))
    _enrich_target_from_tmdb(snap)
    with _LOCK:
        cur = _SUBS.get(sub_id)
        if not cur:
            return
        for k in ("total_episodes", "aired_episodes", "air_dates", "tv_status", "imdb_id", "tmdb_refreshed_at"):
            if snap["target"].get(k) not in (None, "", {}):
                cur["target"][k] = snap["target"][k]
        cur["state"]["tier"] = compute_tier(cur)
        _save_subs_locked()


def _attach_local_info(sub_dict, local_info=None, qb_info=None):
    info = local_info if local_info is not None else _get_local_owned(sub_dict)
    local_eps = set(info["episodes"])
    sub_dict["local_owned"] = bool(info["owned"])
    sub_dict["local_episodes"] = sorted(local_eps)

    qmap = qb_info if isinstance(qb_info, dict) else {}
    st = sub_dict.get("state") or {}
    tgt = sub_dict.get("target") or {}

    # 为剧集未入库的下载中集数附加实时 qB 进度与状态（68% / 暂停 / 无源 / 待入库 / 出错）
    ep_qb = {}
    if tgt.get("type") == "tv":
        for ep_str, einfo in (st.get("episodes") or {}).items():
            if not str(ep_str).isdigit():
                continue
            if int(ep_str) in local_eps:
                continue
            h = str((einfo or {}).get("hash") or "").strip().lower()
            if h and h in qmap:
                code, lbl, pct = _classify_qb_state(qmap[h])
                ep_qb[str(ep_str)] = {"status": code, "label": lbl, "progress": pct, "state": qmap[h].get("state", "")}
            else:
                ep_qb[str(ep_str)] = {"status": "downloading", "label": "下载中", "progress": 0, "state": ""}
    sub_dict["ep_qb"] = ep_qb

    # 为电影附加实时 qB 状态
    movie_qb = None
    if tgt.get("type") == "movie" and not info["owned"]:
        for g in (st.get("grabbed") or []):
            h = str(g.get("hash") or "").strip().lower()
            if h and h in qmap:
                code, lbl, pct = _classify_qb_state(qmap[h])
                movie_qb = {"status": code, "label": lbl, "progress": pct, "state": qmap[h].get("state", "")}
                break
    sub_dict["movie_qb"] = movie_qb

    # 为 grabbed 列表附加实时 qB 进度与状态
    for g in (st.get("grabbed") or []):
        h = str(g.get("hash") or "").strip().lower()
        if g.get("status") == "qb" and h and h in qmap:
            code, lbl, pct = _classify_qb_state(qmap[h])
            g["qb_status"] = code
            g["qb_label"] = lbl
            g["progress"] = pct
    return sub_dict


def list_subs():
    load_state()
    qb_info = _get_qb_info_safe()
    qb_set = set(qb_info.keys()) if qb_info is not None else None
    with _LOCK:
        sids = list(_SUBS.keys())
    items = []
    for sid in sids:
        with _LOCK:
            s = _SUBS.get(sid)
            if not s:
                continue
            snap = json.loads(json.dumps(s))
        local_info = _get_local_owned(snap)
        if _reconcile_sub_state(sid, qb_set=qb_set, local_owned=local_info):
            with _LOCK:
                s = _SUBS.get(sid)
                if not s:
                    continue
                snap = json.loads(json.dumps(s))
        items.append(_attach_local_info(snap, local_info, qb_info))
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {
        "ok": True,
        "items": items,
        "max_subs": MAX_SUBS,
        "summary": get_status_summary(),
    }


def get_sub(sub_id):
    load_state()
    with _LOCK:
        s = _SUBS.get(sub_id)
        if not s:
            return None
        snap = json.loads(json.dumps(s))
    local_info = _get_local_owned(snap)
    qb_info = _get_qb_info_safe()
    qb_set = set(qb_info.keys()) if qb_info is not None else None
    if _reconcile_sub_state(sub_id, qb_set=qb_set, local_owned=local_info):
        with _LOCK:
            s = _SUBS.get(sub_id)
            if not s:
                return None
            snap = json.loads(json.dumps(s))
    return _attach_local_info(snap, local_info, qb_info)


def create_sub(payload):
    load_state()
    if not isinstance(payload, dict):
        return {"ok": False, "error": "请求体必须是 JSON 对象"}, 400
    with _LOCK:
        if len(_SUBS) >= MAX_SUBS:
            return {"ok": False, "error": f"已达到订阅上限（{MAX_SUBS} 条）"}, 400

    sub = _normalize_sub(payload)
    if not sub["target"]["title"]:
        return {"ok": False, "error": "请填写影片名称"}, 400

    _enrich_target_from_tmdb(sub)
    # 若用户未显式传 start_episode，按已播集数自动填充（v1.1 修订 #4）
    rule_in = payload.get("rule") or {}
    if sub["target"]["type"] == "tv" and not rule_in.get("start_episode"):
        if sub["rule"]["backfill"]:
            sub["rule"]["start_episode"] = 1
        else:
            sub["rule"]["start_episode"] = max(1, sub["target"]["aired_episodes"] + 1)

    now = time.time()
    tier = compute_tier(sub, now)
    sub["state"]["tier"] = tier
    # 新增后很快排一次检查（5~20s 错峰，走令牌桶，低于手动）
    sub["state"]["next_check_at"] = _iso_from_ts(now + random.uniform(5, 20))

    with _LOCK:
        if len(_SUBS) >= MAX_SUBS:
            return {"ok": False, "error": f"已达到订阅上限（{MAX_SUBS} 条）"}, 400
        _SUBS[sub["id"]] = sub
        _rebuild_index_locked()
        _save_subs_locked()
    _add_log(sub["id"], "info", f"创建订阅「{sub['target']['title']}」（{tier} 档）")
    _WAKE_EV.set()
    return {"ok": True, "item": sub}, 201


def update_sub(sub_id, patch):
    load_state()
    if not isinstance(patch, dict):
        return {"ok": False, "error": "请求体必须是 JSON 对象"}, 400
    with _LOCK:
        old = _SUBS.get(sub_id)
        if not old:
            return {"ok": False, "error": "订阅不存在"}, 404
        merged = json.loads(json.dumps(old))
        for k in ("enabled", "sources"):
            if k in patch:
                merged[k] = patch[k]
        for sec in ("target", "dest", "rule", "schedule"):
            if isinstance(patch.get(sec), dict):
                merged[sec].update(patch[sec])
        # 手动恢复时清除磁盘暂停标记
        if patch.get("enabled") is True:
            merged["state"]["disk_paused"] = False
            merged["state"]["last_error"] = ""
        if patch.get("mark_read"):
            merged["state"]["unread_hits"] = 0
        if patch.get("reset_done"):
            merged["state"]["done"] = False

        sub = _normalize_sub(merged)
        sub["id"] = sub_id
        sub["created_at"] = old["created_at"]
        # 若修改了 tmdb_id 或季号，清空旧季集数数据并重新从 TMDB 拉取
        changed_season = (
            sub["target"].get("tmdb_id") != old["target"].get("tmdb_id")
            or sub["target"].get("season") != old["target"].get("season")
        )
        changed_schedule = (sub.get("schedule") != old.get("schedule"))
        changed_match = (
            sub.get("target") != old.get("target")
            or sub.get("sources") != old.get("sources")
            or sub.get("rule") != old.get("rule")
        )
        re_enabled = (not old.get("enabled") and bool(sub.get("enabled")))
        lowered_start = (
            int((sub.get("rule") or {}).get("start_episode") or 1)
            < int((old.get("rule") or {}).get("start_episode") or 1)
        )
        if changed_season:
            sub["target"]["total_episodes"] = 0
            sub["target"]["aired_episodes"] = 0
            sub["target"]["air_dates"] = {}
        if (changed_season or lowered_start) and sub["state"].get("done"):
            sub["state"]["done"] = False
    if changed_season:
        _enrich_target_from_tmdb(sub)
    with _LOCK:
        cur = _SUBS.get(sub_id)
        if not cur:
            return {"ok": False, "error": "订阅不存在"}, 404
        # 保留锁外 TMDB 期间后台轮询可能新抓到的运行态（episodes / grabbed / last_check_at 等）
        if not changed_season and isinstance(cur.get("state"), dict):
            cur_st = cur["state"]
            sub_st = sub["state"]
            if cur_st.get("episodes"):
                merged_eps = dict(cur_st.get("episodes") or {})
                merged_eps.update(sub_st.get("episodes") or {})
                # 以最新后台状态为主保留新集
                for ek, ev in (cur_st.get("episodes") or {}).items():
                    if ek not in (sub_st.get("episodes") or {}):
                        merged_eps[ek] = ev
                sub_st["episodes"] = merged_eps
            if len(cur_st.get("grabbed") or []) > len(sub_st.get("grabbed") or []):
                sub_st["grabbed"] = list(cur_st.get("grabbed") or [])
            if not patch.get("mark_read"):
                sub_st["unread_hits"] = max(int(cur_st.get("unread_hits") or 0), int(sub_st.get("unread_hits") or 0))
            for rk in ("last_check_at", "last_hit_at"):
                if cur_st.get(rk) and (not sub_st.get(rk) or str(cur_st[rk]) > str(sub_st[rk])):
                    sub_st[rk] = cur_st[rk]
        old_tier = str((old.get("state") or {}).get("tier") or "")
        new_tier = compute_tier(sub)
        sub["state"]["tier"] = new_tier
        now = time.time()
        if sub.get("enabled") and not sub["state"].get("done"):
            if changed_season or changed_match or re_enabled:
                # 规则/源/片名/起始集变化或重新启用：3 秒后立刻按新配置检查
                sub["state"]["next_check_at"] = _iso_from_ts(now + 3.0)
            elif changed_schedule or new_tier != old_tier:
                # 仅调整了检查间隔或档位变化：按 last_check_at + 新间隔实时重算下次检查时间
                base_ts = _parse_iso(sub["state"].get("last_check_at")) or now
                interval_sec = _tier_interval_sec(sub, new_tier)
                sub["state"]["next_check_at"] = _iso_from_ts(max(now + 5.0, base_ts + interval_sec))
        _SUBS[sub_id] = sub
        _rebuild_index_locked()
        _save_subs_locked()

    _add_log(sub_id, "info", "更新订阅配置")
    _WAKE_EV.set()
    return {"ok": True, "item": sub}, 200


def delete_sub(sub_id):
    load_state()
    with _LOCK:
        old = _SUBS.pop(sub_id, None)
        if not old:
            return {"ok": False, "error": "订阅不存在"}, 404
        # 保留 grabbed hash 30 天防重，已加入 qB 的种子不动
        exp = time.time() + TOMBSTONE_TTL_SEC
        for g in (old.get("state", {}).get("grabbed") or []):
            if g.get("hash"):
                _TOMBSTONES[str(g["hash"]).lower()] = exp
            if g.get("key"):
                _TOMBSTONES[str(g["key"]).lower()] = exp
        _LOGS.pop(sub_id, None)
        with _SUB_EXEC_GUARD:
            _SUB_EXEC_LOCKS.pop(sub_id, None)
        _rebuild_index_locked()
        _save_subs_locked()
        _save_tombstones_locked()
        _save_logs_locked()
    return {"ok": True, "id": sub_id}, 200


def mark_all_read():
    load_state()
    changed = False
    with _LOCK:
        for s in _SUBS.values():
            if s["state"].get("unread_hits"):
                s["state"]["unread_hits"] = 0
                changed = True
        if changed:
            _save_subs_locked()
    return {"ok": True}


def get_logs(sub_id, limit=80):
    load_state()
    with _LOCK:
        if sub_id not in _SUBS:
            return {"ok": False, "error": "订阅不存在"}, 404
        items = list(_LOGS.get(sub_id) or [])
    items.reverse()
    return {"ok": True, "items": items[:max(1, int(limit or 80))]}, 200


def get_status_summary():
    load_state()
    left, level = _throttle_info()
    req_fn = _DEPS.get("req_stats")
    req_10m = req_fn(600.0) if callable(req_fn) else {"n": 0, "per_min": 0.0}
    tiers = {"hot": 0, "warm": 0, "cold": 0}
    active = paused = done = errored = unread = 0
    next_ts = None
    with _LOCK:
        total = len(_SUBS)
        for s in _SUBS.values():
            st = s["state"]
            unread += int(st.get("unread_hits") or 0)
            if st.get("done"):
                done += 1
            elif not s.get("enabled"):
                paused += 1
            else:
                active += 1
                tr = st.get("tier") or "warm"
                if tr in tiers:
                    tiers[tr] += 1
                nt = _parse_iso(st.get("next_check_at"))
                if nt > 0 and (next_ts is None or nt < next_ts):
                    next_ts = nt
            if st.get("last_error"):
                errored += 1

    return {
        "running": _SCHED_RUNNING,
        "total": total,
        "max_subs": MAX_SUBS,
        "active": active,
        "paused": paused,
        "done": done,
        "errored": errored,
        "unread_hits": unread,
        "tiers": tiers,
        "next_check_at": _iso_from_ts(next_ts) if next_ts else "",
        "mteam_req_10m": int(req_10m.get("n") or 0),
        "mteam_per_min": float(req_10m.get("per_min") or 0.0),
        "throttle": {
            "active": left > 0,
            "left_sec": int(round(left)),
            "level": level,
        },
        "token_bucket": TOKEN_BUCKET.snapshot(),
        "feed": {
            "last_run_at": _iso_from_ts(_FEED_STATE.get("last_run_at")),
            "next_run_at": _iso_from_ts(_FEED_STATE.get("next_run_at")),
            "last_rows_normal": _FEED_STATE.get("last_rows_normal", 0),
            "last_rows_adult": _FEED_STATE.get("last_rows_adult", 0),
            "last_hits": _FEED_STATE.get("last_hits", 0),
            "last_error": _FEED_STATE.get("last_error", ""),
        },
    }
