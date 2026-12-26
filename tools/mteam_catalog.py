# -*- coding: utf-8 -*-
"""馒头分类库（M-Team Category Catalog）本地 SQLite 持久化引擎。

设计要点（覆盖站内缓存 8 类边界情况）：
1. 全局主键 tid（PRIMARY KEY）：跨页漂移、分类变更、标题/标签修改时原位 UPSERT，零重复。
2. 增量刷新扫描整页 200 条：绝不因顶部置顶种（toppingLevel > 0）已存在而提前截断。
3. 促销实时过期判定：落库 discount_end_ts 与 mall_free_end_ts，渲染/筛选时按当前时间戳实时降级，
   避免已过期的免费标签误导用户扣下载量。
4. 兼容 promotionRule 与 mallSingleFree（免费商城）。
5. 删种自动隐藏：单条刷新发现种子已被删时标记 deleted=1。
6. 时效提示与单条刷新：记录 fetched_at，超过 24h 标记 stale=True，支持单条现查刷新。
7. 严格分级隔离：adult 分类在 include_adult=False（L1 纯净模式）下完全隐藏并拒绝访问。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone

from mteam_api import (
    MTEAM_ADULT_CAT,
    MTEAM_ADULT_CATS,
    MTEAM_ADULT_SUBLABELS,
    MTEAM_CATS,
    MTEAM_DISCOUNT,
)

# 默认单页拉取条数：M-Team API 单次支持 200 条，1 次请求性价比最高
DEFAULT_PAGE_SIZE = 200
# 超过 24 小时视为做种人数可能陈旧，前端展示轻提示
STALE_THRESHOLD_SEC = 86400

# 分类定义表（顺序即前端展示顺序）
# mode="normal" 与 mode="adult" 为独立命名空间（如 410 在两区含义完全不同）
CATALOG_DEFS = [
    {"id": "normal_all", "label": "综合全部", "mode": "normal", "adult": False, "categories": []},
    {"id": "movies", "label": "电影", "mode": "normal", "adult": False, "categories": ["401", "419", "420", "421", "439"]},
    {"id": "tv", "label": "剧集", "mode": "normal", "adult": False, "categories": ["402", "435", "438"]},
    {"id": "anime", "label": "动漫", "mode": "normal", "adult": False, "categories": ["405"]},
    {"id": "variety", "label": "综艺", "mode": "normal", "adult": False, "categories": ["403"]},
    {"id": "doc", "label": "纪录片", "mode": "normal", "adult": False, "categories": ["404"]},
    {"id": "music", "label": "音乐", "mode": "normal", "adult": False, "categories": ["406", "434"]},
    {"id": "books", "label": "电子书", "mode": "normal", "adult": False, "categories": ["410"]},
    {"id": "adult_all", "label": "成人全部", "mode": "adult", "adult": True, "categories": []},
    {"id": "av_censored", "label": "有码", "mode": "adult", "adult": True, "categories": ["410", "424", "431", "437"]},
    {"id": "av_uncensored", "label": "无码", "mode": "adult", "adult": True, "categories": ["429", "430", "432", "426"]},
    {"id": "av_0day", "label": "0Day", "mode": "adult", "adult": True, "categories": ["436"]},
    {"id": "av_anime", "label": "H-动漫", "mode": "adult", "adult": True, "categories": ["412"]},
    {"id": "av_game", "label": "H-游戏/漫画", "mode": "adult", "adult": True, "categories": ["411", "413"]},
    {"id": "av_photo", "label": "写真", "mode": "adult", "adult": True, "categories": ["425", "433"]},
]

CATALOG_DEF_MAP = {c["id"]: c for c in CATALOG_DEFS}

_DB_LOCK = threading.RLock()
_RE_4K = re.compile(r"(?:2160p|4k|uhd)", re.I)
_RE_1080P = re.compile(r"1080[pi]", re.I)
_RE_720P = re.compile(r"720p", re.I)
_RE_ZH_SUB = re.compile(r"(?:中字|中文字幕|简繁|双语|国语|粤语|chs|cht|zh-cn|zh-tw|chinese)", re.I)


def db_path_for(state_dir: str) -> str:
    return os.path.join(state_dir, "mteam_catalog.db")


def _connect(state_dir: str) -> sqlite3.Connection:
    os.makedirs(state_dir, exist_ok=True)
    path = db_path_for(state_dir)
    conn = sqlite3.connect(path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    _init_schema(conn)
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS torrents (
            tid TEXT PRIMARY KEY,
            mode TEXT NOT NULL,
            category_id TEXT NOT NULL DEFAULT '',
            cat_key TEXT NOT NULL DEFAULT 'other',
            cat_label TEXT NOT NULL DEFAULT '',
            adult_tag TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL,
            small_descr TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            seeders INTEGER NOT NULL DEFAULT 0,
            leechers INTEGER NOT NULL DEFAULT 0,
            created_ts REAL NOT NULL DEFAULT 0,
            discount TEXT NOT NULL DEFAULT '',
            discount_end_ts REAL NOT NULL DEFAULT 0,
            mall_free_end_ts REAL NOT NULL DEFAULT 0,
            topping_level INTEGER NOT NULL DEFAULT 0,
            sub_zh INTEGER NOT NULL DEFAULT 0,
            sub_label TEXT NOT NULL DEFAULT '',
            labels_json TEXT NOT NULL DEFAULT '[]',
            res TEXT NOT NULL DEFAULT '',
            fetched_at REAL NOT NULL DEFAULT 0,
            deleted INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_torrents_mode_cat
            ON torrents(mode, category_id, deleted, created_ts DESC);
        CREATE INDEX IF NOT EXISTS idx_torrents_created
            ON torrents(deleted, created_ts DESC);

        CREATE TABLE IF NOT EXISTS cat_progress (
            cat_id TEXT PRIMARY KEY,
            mode TEXT NOT NULL,
            loaded_pages INTEGER NOT NULL DEFAULT 0,
            total_pages INTEGER NOT NULL DEFAULT 0,
            total_count INTEGER NOT NULL DEFAULT 0,
            last_sync_at REAL NOT NULL DEFAULT 0
        );
        """
    )


def _parse_ts(val) -> float:
    """解析 M-Team 时间字段（支持毫秒/秒时间戳、'YYYY-MM-DD HH:MM:SS'、ISO8601）。"""
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        num = float(val)
        return num / 1000.0 if num > 1e12 else num
    s = str(val).strip()
    if not s:
        return 0.0
    if s.isdigit():
        num = float(s)
        return num / 1000.0 if num > 1e12 else num
    # 标准 M-Team 格式 "2026-12-26 18:30:00"
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(s[:19], fmt))
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _detect_res(name: str, standard: str = "") -> str:
    text = f"{name} {standard}"
    if _RE_4K.search(text):
        return "4k"
    if _RE_1080P.search(text):
        return "1080p"
    if _RE_720P.search(text):
        return "720p"
    return ""


def _human_size(n: int) -> str:
    if not n or n <= 0:
        return "-"
    val = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit not in ("B", "KB") else f"{int(val)} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def _parse_torrent_row(row: dict, mode: str, now: float, sub_info_fn=None) -> dict | None:
    """把 M-Team 原始种子 dict 归一化为入库记录。"""
    if not isinstance(row, dict):
        return None
    tid = str(row.get("id") or "").strip()
    name = str(row.get("name") or "").strip()
    if not tid or not name:
        return None
    adult = str(mode).lower() == "adult"
    mode_norm = "adult" if adult else "normal"
    cid = str(row.get("category") or "").strip()
    if adult:
        cat_key, cat_label, _kind = MTEAM_ADULT_CATS.get(cid, MTEAM_ADULT_CAT)
        adult_tag = MTEAM_ADULT_SUBLABELS.get(cid, "")
    else:
        cat_key, cat_label, _kind = MTEAM_CATS.get(cid, ("other", "其他", "other"))
        adult_tag = ""

    st = row.get("status") or {}
    if not isinstance(st, dict):
        st = {}

    # 促销与到期时间：promotionRule 优先覆盖 status.discount
    discount = str(st.get("discount") or "").strip()
    discount_end_ts = _parse_ts(st.get("discountEndTime"))
    promo = st.get("promotionRule") or {}
    if isinstance(promo, dict) and promo.get("discount"):
        discount = str(promo.get("discount") or "").strip()
        promo_end = _parse_ts(promo.get("endTime") or promo.get("endDate"))
        if promo_end > 0:
            discount_end_ts = promo_end

    # 免费商城（mallSingleFree）：单独记录到期时间；无法解析但 ONGOING 记 -1
    mall_free_end_ts = 0.0
    msf = st.get("mallSingleFree")
    if isinstance(msf, dict) and str(msf.get("status") or "").upper() == "ONGOING":
        parsed_msf = _parse_ts(msf.get("endDate") or msf.get("endTime"))
        mall_free_end_ts = parsed_msf if parsed_msf > 0 else -1.0

    try:
        size_bytes = int(row.get("size") or 0)
    except (TypeError, ValueError):
        size_bytes = 0
    try:
        seeders = int(st.get("seeders") or 0)
    except (TypeError, ValueError):
        seeders = 0
    try:
        leechers = int(st.get("leechers") or 0)
    except (TypeError, ValueError):
        leechers = 0
    try:
        topping_level = int(st.get("toppingLevel") or row.get("toppingLevel") or 0)
    except (TypeError, ValueError):
        topping_level = 0

    created_ts = _parse_ts(row.get("createdDate") or row.get("createdAt"))
    small_descr = str(row.get("smallDescr") or "").strip()
    labs = [str(x).strip() for x in (row.get("labelsNew") or []) if str(x).strip()]
    sub_official = ("中字" in labs or "中文字幕" in labs or bool(row.get("hasChineseSubtitle")))

    sub_zh = 0
    sub_label = ""
    if callable(sub_info_fn):
        try:
            sinfo = sub_info_fn(name) or {}
            if sinfo.get("zh"):
                sub_zh = 1
                sub_label = str(sinfo.get("label") or "中字")
        except Exception:  # noqa: BLE001
            pass
    elif _RE_ZH_SUB.search(name):
        sub_zh = 1
        sub_label = "中字"

    if not sub_zh and sub_official:
        sub_zh = 1
        sub_label = "中字（站内标）"

    extra_labels = [lb for lb in labs if lb not in ("中字", "中文字幕")]
    res = _detect_res(name, str(row.get("standard") or ""))

    return {
        "tid": tid,
        "mode": mode_norm,
        "category_id": cid,
        "cat_key": cat_key,
        "cat_label": cat_label,
        "adult_tag": adult_tag,
        "name": name,
        "small_descr": small_descr,
        "size_bytes": size_bytes,
        "seeders": seeders,
        "leechers": leechers,
        "created_ts": created_ts,
        "discount": discount,
        "discount_end_ts": discount_end_ts,
        "mall_free_end_ts": mall_free_end_ts,
        "topping_level": topping_level,
        "sub_zh": sub_zh,
        "sub_label": sub_label,
        "labels_json": json.dumps(extra_labels, ensure_ascii=False),
        "res": res,
        "fetched_at": now,
        "deleted": 0,
    }


def _upsert_rows(conn: sqlite3.Connection, parsed_rows: list[dict]) -> int:
    if not parsed_rows:
        return 0
    sql = """
        INSERT INTO torrents (
            tid, mode, category_id, cat_key, cat_label, adult_tag,
            name, small_descr, size_bytes, seeders, leechers, created_ts,
            discount, discount_end_ts, mall_free_end_ts, topping_level,
            sub_zh, sub_label, labels_json, res, fetched_at, deleted
        ) VALUES (
            :tid, :mode, :category_id, :cat_key, :cat_label, :adult_tag,
            :name, :small_descr, :size_bytes, :seeders, :leechers, :created_ts,
            :discount, :discount_end_ts, :mall_free_end_ts, :topping_level,
            :sub_zh, :sub_label, :labels_json, :res, :fetched_at, :deleted
        )
        ON CONFLICT(tid) DO UPDATE SET
            mode=excluded.mode,
            category_id=excluded.category_id,
            cat_key=excluded.cat_key,
            cat_label=excluded.cat_label,
            adult_tag=excluded.adult_tag,
            name=excluded.name,
            small_descr=excluded.small_descr,
            size_bytes=excluded.size_bytes,
            seeders=excluded.seeders,
            leechers=excluded.leechers,
            created_ts=excluded.created_ts,
            discount=excluded.discount,
            discount_end_ts=excluded.discount_end_ts,
            mall_free_end_ts=excluded.mall_free_end_ts,
            topping_level=excluded.topping_level,
            sub_zh=excluded.sub_zh,
            sub_label=excluded.sub_label,
            labels_json=excluded.labels_json,
            res=excluded.res,
            fetched_at=excluded.fetched_at,
            deleted=0
    """
    conn.executemany(sql, parsed_rows)
    return len(parsed_rows)


def _cat_where_clause(cat_def: dict) -> tuple[str, list]:
    clauses = ["deleted = 0", "mode = ?"]
    params: list = [cat_def["mode"]]
    cats = cat_def.get("categories") or []
    if cats:
        placeholders = ",".join("?" for _ in cats)
        clauses.append(f"category_id IN ({placeholders})")
        params.extend(cats)
    return " AND ".join(clauses), params


def _effective_discount(discount: str, discount_end_ts: float, mall_free_end_ts: float, now: float) -> tuple[str, bool]:
    """按当前时间实时评估有效促销，已过期的促销自动降级。"""
    if mall_free_end_ts == -1.0 or (mall_free_end_ts > 0 and now <= mall_free_end_ts):
        return "FREE", True
    code = str(discount or "").strip()
    if code and discount_end_ts > 0 and now > discount_end_ts:
        code = ""
    is_free = code in ("FREE", "_2X_FREE")
    return code, is_free


def _format_item(row: sqlite3.Row, now: float, qb_tids: set[str] | None = None,
                 cat_path_fn=None) -> dict:
    tid = row["tid"]
    eff_code, is_free = _effective_discount(
        row["discount"], float(row["discount_end_ts"] or 0),
        float(row["mall_free_end_ts"] or 0), now,
    )
    discount_label = MTEAM_DISCOUNT.get(eff_code, "")
    try:
        labels = json.loads(row["labels_json"] or "[]")
        if not isinstance(labels, list):
            labels = []
    except (ValueError, TypeError):
        labels = []

    adult = row["mode"] == "adult"
    cat_key = row["cat_key"] or ("adult" if adult else "other")
    cat_label = row["cat_label"] or ("成人" if adult else "其他")
    adult_tag = row["adult_tag"] or ""
    if callable(cat_path_fn):
        cat_path = cat_path_fn(adult, row["name"], cat_key, adult_tag or cat_label)
    else:
        cat_path = "adult" if adult else cat_key

    fetched_at = float(row["fetched_at"] or 0)
    stale_sec = max(0, int(now - fetched_at)) if fetched_at > 0 else 0
    size_bytes = int(row["size_bytes"] or 0)

    return {
        "tid": tid,
        "mode": row["mode"],
        "adult": adult,
        "category_id": row["category_id"],
        "cat_key": cat_key,
        "cat_label": cat_label,
        "cat_path": cat_path,
        "adult_tag": adult_tag,
        "title": row["name"],
        "small_descr": row["small_descr"] or "",
        "size_bytes": size_bytes,
        "size": _human_size(size_bytes),
        "seeders": int(row["seeders"] or 0),
        "leechers": int(row["leechers"] or 0),
        "created_ts": float(row["created_ts"] or 0),
        "discount": discount_label,
        "discount_code": eff_code,
        "discount_end_ts": float(row["discount_end_ts"] or 0),
        "mall_free_end_ts": float(row["mall_free_end_ts"] or 0),
        "free": is_free,
        "topping_level": int(row["topping_level"] or 0),
        "sub_zh": bool(row["sub_zh"]),
        "sub_label": row["sub_label"] or "",
        "labels": labels,
        "res": row["res"] or "",
        "fetched_at": fetched_at,
        "stale": stale_sec >= STALE_THRESHOLD_SEC,
        "stale_sec": stale_sec,
        "in_qb": bool(qb_tids and tid in qb_tids),
        "url": "mteam:" + tid,
        "page": f"https://kp.m-team.cc/detail/{tid}",
        "source": "馒头·成人" if adult else "馒头",
    }


def list_categories(state_dir: str, include_adult: bool = True) -> list[dict]:
    """返回所有可见分类及各自本地缓存数与分页同步进度。"""
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            prog_rows = {
                r["cat_id"]: dict(r)
                for r in conn.execute("SELECT * FROM cat_progress").fetchall()
            }
            out = []
            for cdef in CATALOG_DEFS:
                if cdef["adult"] and not include_adult:
                    continue
                where_sql, params = _cat_where_clause(cdef)
                cached = conn.execute(
                    f"SELECT COUNT(1) FROM torrents WHERE {where_sql}", params
                ).fetchone()[0]
                prog = prog_rows.get(cdef["id"]) or {}
                out.append({
                    "id": cdef["id"],
                    "label": cdef["label"],
                    "mode": cdef["mode"],
                    "adult": cdef["adult"],
                    "categories": list(cdef["categories"]),
                    "cached_count": int(cached or 0),
                    "loaded_pages": int(prog.get("loaded_pages") or 0),
                    "total_pages": int(prog.get("total_pages") or 0),
                    "total_count": int(prog.get("total_count") or 0),
                    "last_sync_at": float(prog.get("last_sync_at") or 0),
                })
            return out
        finally:
            conn.close()


def sync_page(
    state_dir: str,
    cat_id: str,
    *,
    action: str = "latest",
    mteam_call_fn=None,
    sub_info_fn=None,
    page_size: int = DEFAULT_PAGE_SIZE,
    now_fn=None,
) -> dict:
    """按需拉取指定分类的一页（200 条）并 UPSERT 进本地 SQLite。

    action:
      - "latest": 拉取第 1 页最新种子，扫描整页 200 条并全量 UPSERT（不被置顶种截断）。
      - "next":   拉取 loaded_pages + 1 页（翻页扩充本地缓存）。
    """
    cdef = CATALOG_DEF_MAP.get(cat_id)
    if not cdef:
        raise ValueError(f"未知分类：{cat_id}")
    if not callable(mteam_call_fn):
        raise RuntimeError("未提供 M-Team 请求函数")

    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            prog = conn.execute(
                "SELECT * FROM cat_progress WHERE cat_id = ?", (cat_id,)
            ).fetchone()
            loaded_pages = int(prog["loaded_pages"]) if prog else 0
            prev_total_pages = int(prog["total_pages"]) if prog else 0
            prev_total_count = int(prog["total_count"]) if prog else 0
        finally:
            conn.close()

    act = str(action or "latest").strip().lower()
    if act == "next":
        page_num = max(1, loaded_pages + 1)
    else:
        act = "latest"
        page_num = 1

    payload = {
        "keyword": "",
        "categories": list(cdef["categories"]),
        "pageNumber": page_num,
        "pageSize": int(page_size or DEFAULT_PAGE_SIZE),
        "visible": 1,
        "mode": cdef["mode"],
        "sortField": "CREATED_DATE",
        "sortDirection": "DESC",
    }
    data = mteam_call_fn("/api/torrent/search", payload, timeout=20, tries=2, budget=45)
    if not isinstance(data, dict):
        data = {}
    rows = data.get("data") or []
    if not isinstance(rows, list):
        rows = []

    try:
        total_count = int(data.get("total") or 0)
    except (TypeError, ValueError):
        total_count = prev_total_count
    try:
        total_pages = int(data.get("totalPages") or 0)
    except (TypeError, ValueError):
        total_pages = prev_total_pages
    if total_pages <= 0 and total_count > 0:
        ps = max(1, int(page_size or DEFAULT_PAGE_SIZE))
        total_pages = (total_count + ps - 1) // ps

    now = float(now_fn()) if callable(now_fn) else time.time()
    parsed = []
    for raw in rows:
        item = _parse_torrent_row(raw, cdef["mode"], now, sub_info_fn=sub_info_fn)
        if item:
            parsed.append(item)

    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            with conn:
                upserted = _upsert_rows(conn, parsed)
                new_loaded = max(loaded_pages, page_num) if rows else loaded_pages
                if act == "latest" and loaded_pages == 0 and rows:
                    new_loaded = 1
                conn.execute(
                    """
                    INSERT INTO cat_progress (cat_id, mode, loaded_pages, total_pages, total_count, last_sync_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(cat_id) DO UPDATE SET
                        mode=excluded.mode,
                        loaded_pages=excluded.loaded_pages,
                        total_pages=CASE WHEN excluded.total_pages > 0 THEN excluded.total_pages ELSE cat_progress.total_pages END,
                        total_count=CASE WHEN excluded.total_count > 0 THEN excluded.total_count ELSE cat_progress.total_count END,
                        last_sync_at=excluded.last_sync_at
                    """,
                    (cat_id, cdef["mode"], new_loaded, total_pages, total_count, now),
                )
            where_sql, params = _cat_where_clause(cdef)
            cached_count = int(
                conn.execute(f"SELECT COUNT(1) FROM torrents WHERE {where_sql}", params).fetchone()[0] or 0
            )
            return {
                "ok": True,
                "cat_id": cat_id,
                "action": act,
                "page": page_num,
                "fetched": len(parsed),
                "upserted": upserted,
                "cached_count": cached_count,
                "loaded_pages": new_loaded,
                "total_pages": total_pages,
                "total_count": total_count,
                "has_more": bool(rows) and (total_pages <= 0 or new_loaded < total_pages),
                "last_sync_at": now,
            }
        finally:
            conn.close()


def query_items(
    state_dir: str,
    cat_id: str,
    *,
    include_adult: bool = True,
    only_free: bool = False,
    only_4k: bool = False,
    only_1080p: bool = False,
    only_sub: bool = False,
    only_undownloaded: bool = False,
    keyword: str = "",
    sort: str = "newest",
    limit: int = 60,
    offset: int = 0,
    qb_tids: set[str] | None = None,
    cat_path_fn=None,
    now_fn=None,
) -> dict:
    """毫秒级查询本地分类缓存，支持实时促销过期判定与多维过滤。"""
    cdef = CATALOG_DEF_MAP.get(cat_id)
    if not cdef:
        raise ValueError(f"未知分类：{cat_id}")
    if cdef["adult"] and not include_adult:
        raise PermissionError("当前处于纯净模式，无法访问成人分类")

    now = float(now_fn()) if callable(now_fn) else time.time()
    where_sql, params = _cat_where_clause(cdef)
    clauses = [where_sql]

    if only_4k:
        clauses.append("res = '4k'")
    elif only_1080p:
        clauses.append("res = '1080p'")
    if only_sub:
        clauses.append("sub_zh = 1")

    kw = str(keyword or "").strip()
    if kw:
        like = f"%{kw}%"
        clauses.append("(name LIKE ? OR small_descr LIKE ? OR labels_json LIKE ? OR adult_tag LIKE ?)")
        params.extend([like, like, like, like])

    if only_free:
        # 实时过滤：有效商城免费 OR (有效免费折扣且未过期)
        clauses.append(
            "((mall_free_end_ts = -1 OR mall_free_end_ts >= ?) "
            "OR (discount IN ('FREE', '_2X_FREE') AND (discount_end_ts = 0 OR discount_end_ts >= ?)))"
        )
        params.extend([now, now])

    sort_key = str(sort or "newest").strip().lower()
    if sort_key == "seeders":
        order_sql = "seeders DESC, created_ts DESC"
    elif sort_key == "size":
        order_sql = "size_bytes DESC, created_ts DESC"
    else:
        order_sql = "created_ts DESC, tid DESC"

    full_where = " AND ".join(clauses)
    lim = max(1, min(200, int(limit or 60)))
    off = max(0, int(offset or 0))

    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            prog = conn.execute(
                "SELECT * FROM cat_progress WHERE cat_id = ?", (cat_id,)
            ).fetchone()
            base_where, base_params = _cat_where_clause(cdef)
            cached_count = int(
                conn.execute(f"SELECT COUNT(1) FROM torrents WHERE {base_where}", base_params).fetchone()[0] or 0
            )

            if only_undownloaded and qb_tids:
                # 需要在 Python 侧剔除已在 qB 中的 tid 后再分页
                all_rows = conn.execute(
                    f"SELECT * FROM torrents WHERE {full_where} ORDER BY {order_sql}",
                    params,
                ).fetchall()
                filtered_rows = [r for r in all_rows if r["tid"] not in qb_tids]
                total_matched = len(filtered_rows)
                page_rows = filtered_rows[off: off + lim]
            else:
                total_matched = int(
                    conn.execute(f"SELECT COUNT(1) FROM torrents WHERE {full_where}", params).fetchone()[0] or 0
                )
                page_rows = conn.execute(
                    f"SELECT * FROM torrents WHERE {full_where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                    params + [lim, off],
                ).fetchall()

            items = [_format_item(r, now, qb_tids=qb_tids, cat_path_fn=cat_path_fn) for r in page_rows]
            loaded_pages = int(prog["loaded_pages"]) if prog else 0
            total_pages = int(prog["total_pages"]) if prog else 0
            total_count = int(prog["total_count"]) if prog else 0
            last_sync_at = float(prog["last_sync_at"]) if prog else 0.0
            stale_sec = max(0, int(now - last_sync_at)) if last_sync_at > 0 else 0

            return {
                "ok": True,
                "cat_id": cat_id,
                "label": cdef["label"],
                "mode": cdef["mode"],
                "adult": cdef["adult"],
                "items": items,
                "total": total_matched,
                "limit": lim,
                "offset": off,
                "progress": {
                    "cached_count": cached_count,
                    "loaded_pages": loaded_pages,
                    "total_pages": total_pages,
                    "total_count": total_count,
                    "has_more": total_pages <= 0 or loaded_pages < total_pages,
                    "last_sync_at": last_sync_at,
                    "stale": last_sync_at > 0 and stale_sec >= STALE_THRESHOLD_SEC,
                    "stale_sec": stale_sec,
                },
            }
        finally:
            conn.close()


def mark_deleted(state_dir: str, tid: str) -> bool:
    """将指定 tid 标记为已删种（不再展示在分类列表中）。"""
    tid_s = str(tid or "").strip()
    if not tid_s:
        return False
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            with conn:
                cur = conn.execute("UPDATE torrents SET deleted = 1 WHERE tid = ?", (tid_s,))
            return cur.rowcount > 0
        finally:
            conn.close()


def refresh_item(
    state_dir: str,
    tid: str,
    *,
    detail_fn=None,
    sub_info_fn=None,
    cat_path_fn=None,
    now_fn=None,
) -> dict:
    """单条现查刷新：更新做种/下载人数与实时促销；若站内已删除则自动标记 deleted=1。"""
    tid_s = str(tid or "").strip()
    if not tid_s or not tid_s.isdigit():
        raise ValueError("无效的种子 ID")
    if not callable(detail_fn):
        raise RuntimeError("未提供种子详情查询函数")

    now = float(now_fn()) if callable(now_fn) else time.time()
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            existing = conn.execute("SELECT * FROM torrents WHERE tid = ?", (tid_s,)).fetchone()
            existing_mode = existing["mode"] if existing else "normal"
        finally:
            conn.close()

    try:
        detail = detail_fn(tid_s)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if any(k in msg for k in ("不存在", "已删除", "not found", "NOT_FOUND", "404")):
            mark_deleted(state_dir, tid_s)
            return {"ok": True, "deleted": True, "tid": tid_s, "msg": "该种子在站内已删除，已从列表隐藏"}
        raise

    if not isinstance(detail, dict) or not detail.get("id"):
        mark_deleted(state_dir, tid_s)
        return {"ok": True, "deleted": True, "tid": tid_s, "msg": "该种子在站内已不存在，已从列表隐藏"}

    # 判断详情所属分区：若详情带 mode 则优先采用，否则保留原有 mode
    det_mode = str(detail.get("mode") or existing_mode or "normal").lower()
    if det_mode not in ("normal", "adult"):
        det_mode = existing_mode
    parsed = _parse_torrent_row(detail, det_mode, now, sub_info_fn=sub_info_fn)
    if not parsed:
        mark_deleted(state_dir, tid_s)
        return {"ok": True, "deleted": True, "tid": tid_s, "msg": "种子信息解析失败"}

    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            with conn:
                _upsert_rows(conn, [parsed])
            row = conn.execute("SELECT * FROM torrents WHERE tid = ?", (tid_s,)).fetchone()
            return {
                "ok": True,
                "deleted": False,
                "item": _format_item(row, now, cat_path_fn=cat_path_fn),
            }
        finally:
            conn.close()
