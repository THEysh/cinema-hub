# -*- coding: utf-8 -*-
"""馒头分类库（M-Team Category Catalog）本地 SQLite 持久化引擎（v2.9.1 动态两级分类树 + 收藏）。

设计要点：
1. 动态拉取 M-Team 官方 `/api/torrent/categoryList` 两级分类树并缓存至 SQLite（24h 自动更新，
   离线时自动降级到内置官方完整兜底表），100% 对齐官网所有大类与子分类。
2. 支持「⭐ 我的收藏」（`fav_normal` / `fav_adult`），通过 `onlyFav=1` 拉取站内收藏并支持
   站内收藏/取消收藏（`/api/torrent/collection`）。
3. 全局主键 tid（PRIMARY KEY）：跨页漂移、分类变更、标题/标签修改时原位 UPSERT，零重复。
4. 增量刷新扫描整页 200 条：绝不因顶部置顶种（toppingLevel > 0）已存在而提前截断。
5. 促销实时过期判定：落库 discount_end_ts 与 mall_free_end_ts，渲染/筛选时按当前时间戳实时降级。
6. 兼容 promotionRule 与 mallSingleFree（免费商城）。
7. 删种自动隐藏、24h 陈旧提示 + 单条刷新、L1/L2 严格成人隔离。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from mteam_api import (
    MTEAM_ADULT_CAT,
    MTEAM_ADULT_CATS,
    MTEAM_ADULT_SUBLABELS,
    MTEAM_CATS,
    MTEAM_DISCOUNT,
)

DEFAULT_PAGE_SIZE = 200
STALE_THRESHOLD_SEC = 86400
TREE_TTL_SEC = 86400

# 内置官方完整两级分类兜底表（取自 M-Team `/api/torrent/categoryList` 实测数据）
# 结构：(id, parent_id, mode, name, sort_order)
DEFAULT_CATEGORY_NODES = [
    # ---- 综合区一级大类 ----
    ("100", None, "normal", "电影", 1),
    ("105", None, "normal", "剧集/综艺", 2),
    ("444", None, "normal", "纪录", 3),
    ("110", None, "normal", "音乐", 4),
    ("449", None, "normal", "动漫", 5),
    ("447", None, "normal", "游戏", 6),
    ("450", None, "normal", "其他", 7),
    # ---- 成人区一级大类 ----
    ("115", None, "adult", "AV(有码)", 20),
    ("120", None, "adult", "AV(无码)", 21),
    ("445", None, "adult", "IV(写真)", 22),
    ("446", None, "adult", "H-ACG", 23),
    # ---- 电影子分类 (100) ----
    ("401", "100", "normal", "电影/SD", 1),
    ("419", "100", "normal", "电影/HD", 2),
    ("420", "100", "normal", "电影/DVDiSo", 3),
    ("421", "100", "normal", "电影/BluRay", 4),
    ("439", "100", "normal", "电影/Remux", 5),
    # ---- 剧集/综艺子分类 (105) ----
    ("403", "105", "normal", "剧集/综艺/SD", 1),
    ("402", "105", "normal", "剧集/综艺/HD", 2),
    ("438", "105", "normal", "剧集/综艺/BluRay", 3),
    ("435", "105", "normal", "剧集/综艺/DVDiSo", 4),
    # ---- 纪录 (444) ----
    ("404", "444", "normal", "纪录", 1),
    # ---- 音乐 (110) ----
    ("434", "110", "normal", "无损音乐", 1),
    ("406", "110", "normal", "演唱", 2),
    # ---- 动漫 (449) ----
    ("405", "449", "normal", "动画", 1),
    ("453", "449", "normal", "动画/BluRay", 2),
    # ---- 游戏 (447) ----
    ("423", "447", "normal", "PC游戏", 1),
    ("448", "447", "normal", "TV游戏", 2),
    # ---- 其他 (450) ----
    ("407", "450", "normal", "体育", 1),
    ("427", "450", "normal", "电子书", 2),
    ("422", "450", "normal", "软件", 3),
    ("442", "450", "normal", "有声书", 4),
    ("451", "450", "normal", "教育影片", 5),
    ("409", "450", "normal", "其他", 6),
    # ---- AV(有码) (115) ----
    ("410", "115", "adult", "有码/HD", 31),
    ("424", "115", "adult", "有码/SD", 33),
    ("437", "115", "adult", "有码/DVDiSo", 36),
    ("431", "115", "adult", "有码/Blu-Ray", 37),
    # ---- AV(无码) (120) ----
    ("429", "120", "adult", "无码/HD", 32),
    ("430", "120", "adult", "无码/SD", 34),
    ("426", "120", "adult", "无码/DVDiSo", 35),
    ("432", "120", "adult", "无码/Blu-Ray", 38),
    ("436", "120", "adult", "AV(网站)/0Day", 39),
    ("440", "120", "adult", "AV(Gay)/HD", 40),
    # ---- IV(写真) (445) ----
    ("425", "445", "adult", "写真影集", 41),
    ("433", "445", "adult", "写真图集", 42),
    # ---- H-ACG (446) ----
    ("411", "446", "adult", "H-游戏", 51),
    ("412", "446", "adult", "H-动漫", 52),
    ("413", "446", "adult", "H-漫画", 53),
]

# 兼容 v2.9.0 旧分类别名
LEGACY_CAT_ALIASES = {
    "movies": "100",
    "tv": "105",
    "variety": "105",
    "doc": "444",
    "music": "110",
    "anime": "449",
    "books": "427",
    "av_censored": "115",
    "av_uncensored": "120",
    "av_0day": "436",
    "av_anime": "412",
    "av_game": "446",
    "av_photo": "445",
}

_ADULT_PARENT_FALLBACK = {"115", "120", "445", "446"}

_DB_LOCK = threading.RLock()
_INITIALIZED_DBS: set[str] = set()
_INGEST_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cat-ingest")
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
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA synchronous=NORMAL")
    if path not in _INITIALIZED_DBS:
        with _DB_LOCK:
            if path not in _INITIALIZED_DBS:
                conn.execute("PRAGMA journal_mode=WAL")
                _init_schema(conn)
                _INITIALIZED_DBS.add(path)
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
            deleted INTEGER NOT NULL DEFAULT 0,
            is_fav INTEGER NOT NULL DEFAULT 0,
            imdb TEXT NOT NULL DEFAULT ''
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

        CREATE TABLE IF NOT EXISTS cat_tree (
            id TEXT PRIMARY KEY,
            parent_id TEXT,
            mode TEXT NOT NULL,
            name TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_leaf INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS cat_meta (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL DEFAULT ''
        );
        """
    )
    # 兼容旧库：若缺少 is_fav / imdb 列则热迁移补齐
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(torrents)").fetchall()}
    if "is_fav" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN is_fav INTEGER NOT NULL DEFAULT 0")
    if "imdb" not in cols:
        conn.execute("ALTER TABLE torrents ADD COLUMN imdb TEXT NOT NULL DEFAULT ''")


def _clean_short_label(name: str, parent_name: str = "") -> str:
    """为子分类生成精简展示名（如 '电影/BluRay' -> 'BluRay'，'AV(有码)/HD Censored' -> 'HD'）。"""
    s = str(name or "").strip()
    if not s:
        return s
    # 去掉常见重复前缀
    for sep in ("/", "／"):
        if sep in s:
            parts = [p.strip() for p in s.split(sep) if p.strip()]
            if len(parts) >= 2:
                # 若前段包含父名或 AV/电影/影剧/动画 等，取末段更清爽
                head = parts[0]
                if (parent_name and (head in parent_name or parent_name in head)) or any(
                    k in head for k in ("电影", "電影", "影剧", "影劇", "剧集", "劇集", "动画", "動畫", "AV(", "有码", "无码")
                ):
                    tail = parts[-1]
                    tail = re.sub(r"\s+(?:Censored|Uncensored)$", "", tail, flags=re.I).strip()
                    return tail or s
    return s


def _ensure_tree_seeded(conn: sqlite3.Connection) -> None:
    cnt = int(conn.execute("SELECT COUNT(1) FROM cat_tree").fetchone()[0] or 0)
    if cnt > 0:
        return
    rows = []
    for cid, pid, mode, name, order in DEFAULT_CATEGORY_NODES:
        rows.append((cid, pid, mode, name, order, 1 if pid else 0, 0.0))
    conn.executemany(
        "INSERT OR REPLACE INTO cat_tree (id, parent_id, mode, name, sort_order, is_leaf, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def _get_meta(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT v FROM cat_meta WHERE k = ?", (key,)).fetchone()
    return str(row["v"]) if row else default


def _set_meta(conn: sqlite3.Connection, key: str, val: str) -> None:
    conn.execute("INSERT OR REPLACE INTO cat_meta (k, v) VALUES (?, ?)", (key, str(val)))


def sync_category_tree(
    state_dir: str,
    mteam_call_fn=None,
    *,
    force: bool = False,
    now_fn=None,
) -> dict:
    """动态同步 M-Team `/api/torrent/categoryList` 两级分类树并缓存至 SQLite（24h 有效期）。"""
    now = float(now_fn()) if callable(now_fn) else time.time()
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            _ensure_tree_seeded(conn)
            last_ts = float(_get_meta(conn, "tree_synced_at", "0") or 0)
            if not force and last_ts > 0 and (now - last_ts) < TREE_TTL_SEC:
                return {"ok": True, "cached": True, "updated_at": last_ts}
        finally:
            conn.close()

    if not callable(mteam_call_fn):
        return {"ok": False, "cached": True, "error": "未提供 M-Team 请求函数"}

    data = mteam_call_fn("/api/torrent/categoryList", {}, timeout=15, tries=2, budget=25)
    if not isinstance(data, dict):
        raise RuntimeError("分类接口返回格式异常")
    raw_list = data.get("list") or []
    if not isinstance(raw_list, list) or not raw_list:
        raise RuntimeError("分类接口返回为空")

    adult_leaf_ids = {str(x).strip() for x in (data.get("adult") or []) if str(x).strip()}
    # 找出哪些父节点属于成人区（其子节点命中 adult_leaf_ids 或 id 在兜底成人父集内）
    adult_parents = set(_ADULT_PARENT_FALLBACK)
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        pid = str(item.get("parent") or "").strip() or None
        if pid and cid in adult_leaf_ids:
            adult_parents.add(pid)

    rows = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        if not cid:
            continue
        raw_p = item.get("parent")
        pid = str(raw_p).strip() if raw_p not in (None, "", "null", "0") else None
        name = str(item.get("nameChs") or item.get("nameCht") or item.get("nameEng") or cid).strip()
        try:
            order = int(item.get("order") or 0)
        except (TypeError, ValueError):
            order = 0
        is_adult = (cid in adult_leaf_ids) or (cid in adult_parents) or (pid in adult_parents)
        mode = "adult" if is_adult else "normal"
        is_leaf = 1 if pid else 0
        rows.append((cid, pid, mode, name, order, is_leaf, now))

    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            with conn:
                conn.execute("DELETE FROM cat_tree")
                conn.executemany(
                    "INSERT OR REPLACE INTO cat_tree (id, parent_id, mode, name, sort_order, is_leaf, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                _set_meta(conn, "tree_synced_at", str(now))
            return {"ok": True, "cached": False, "count": len(rows), "updated_at": now}
        finally:
            conn.close()


def _resolve_category_spec(conn: sqlite3.Connection, cat_id: str) -> dict:
    """把分类 ID（虚拟分类 / 一级父分类 / 二级子分类 / 旧别名）解析为统一查询规格。"""
    _ensure_tree_seeded(conn)
    raw = str(cat_id or "normal_all").strip() or "normal_all"
    cid = LEGACY_CAT_ALIASES.get(raw, raw)

    if cid == "normal_all":
        return {"id": "normal_all", "label": "综合全部", "mode": "normal", "adult": False, "categories": [], "only_fav": False, "parent_id": None}
    if cid == "adult_all":
        return {"id": "adult_all", "label": "成人全部", "mode": "adult", "adult": True, "categories": [], "only_fav": False, "parent_id": None}
    if cid == "fav_normal":
        return {"id": "fav_normal", "label": "综合收藏", "mode": "normal", "adult": False, "categories": [], "only_fav": True, "parent_id": None}
    if cid == "fav_adult":
        return {"id": "fav_adult", "label": "成人收藏", "mode": "adult", "adult": True, "categories": [], "only_fav": True, "parent_id": None}

    node = conn.execute("SELECT * FROM cat_tree WHERE id = ?", (cid,)).fetchone()
    if not node:
        raise ValueError(f"未知分类：{cat_id}")

    mode = node["mode"]
    adult = mode == "adult"
    if node["parent_id"]:
        # 二级子分类
        return {
            "id": cid,
            "label": node["name"],
            "mode": mode,
            "adult": adult,
            "categories": [cid],
            "only_fav": False,
            "parent_id": node["parent_id"],
        }
    # 一级父分类：聚合其下所有子分类 ID
    children = conn.execute(
        "SELECT id FROM cat_tree WHERE parent_id = ? ORDER BY sort_order ASC, CAST(id AS INTEGER) ASC",
        (cid,),
    ).fetchall()
    leaf_ids = [r["id"] for r in children] or [cid]
    return {
        "id": cid,
        "label": node["name"],
        "mode": mode,
        "adult": adult,
        "categories": leaf_ids,
        "only_fav": False,
        "parent_id": None,
    }


def _spec_where_clause(spec: dict) -> tuple[str, list]:
    clauses = ["deleted = 0", "mode = ?"]
    params: list = [spec["mode"]]
    if spec.get("only_fav"):
        clauses.append("is_fav = 1")
    cats = spec.get("categories") or []
    if cats:
        placeholders = ",".join("?" for _ in cats)
        clauses.append(f"category_id IN ({placeholders})")
        params.extend(cats)
    return " AND ".join(clauses), params


def _parse_ts(val) -> float:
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


def _parse_torrent_row(
    row: dict,
    mode: str,
    now: float,
    sub_info_fn=None,
    cat_name_map: dict[str, str] | None = None,
    force_fav: bool = False,
) -> dict | None:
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
    if cat_name_map and cid in cat_name_map:
        if adult:
            adult_tag = adult_tag or cat_name_map[cid]
        else:
            cat_label = cat_name_map[cid]

    st = row.get("status") or {}
    if not isinstance(st, dict):
        st = {}

    discount = str(st.get("discount") or "").strip()
    discount_end_ts = _parse_ts(st.get("discountEndTime"))
    promo = st.get("promotionRule") or {}
    if isinstance(promo, dict) and promo.get("discount"):
        discount = str(promo.get("discount") or "").strip()
        promo_end = _parse_ts(promo.get("endTime") or promo.get("endDate"))
        if promo_end > 0:
            discount_end_ts = promo_end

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
    # 接口行有时会带 collection=True 与 imdb 编号/链接
    is_fav = 1 if (force_fav or bool(row.get("collection"))) else -1  # -1 表示不覆盖库里已有 is_fav
    raw_imdb = str(row.get("imdb") or "").strip()
    m_imdb = re.search(r"(tt\d{5,10})", raw_imdb, re.I)
    imdb = m_imdb.group(1).lower() if m_imdb else raw_imdb[:32]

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
        "is_fav": is_fav,
        "imdb": imdb,
    }


def _upsert_rows(conn: sqlite3.Connection, parsed_rows: list[dict]) -> int:
    if not parsed_rows:
        return 0
    sql = """
        INSERT INTO torrents (
            tid, mode, category_id, cat_key, cat_label, adult_tag,
            name, small_descr, size_bytes, seeders, leechers, created_ts,
            discount, discount_end_ts, mall_free_end_ts, topping_level,
            sub_zh, sub_label, labels_json, res, fetched_at, deleted, is_fav, imdb
        ) VALUES (
            :tid, :mode, :category_id, :cat_key, :cat_label, :adult_tag,
            :name, :small_descr, :size_bytes, :seeders, :leechers, :created_ts,
            :discount, :discount_end_ts, :mall_free_end_ts, :topping_level,
            :sub_zh, :sub_label, :labels_json, :res, :fetched_at, :deleted,
            CASE WHEN :is_fav = 1 THEN 1 ELSE 0 END, :imdb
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
            deleted=0,
            is_fav=CASE WHEN :is_fav >= 0 THEN :is_fav ELSE torrents.is_fav END,
            imdb=CASE WHEN excluded.imdb != '' THEN excluded.imdb ELSE torrents.imdb END
    """
    conn.executemany(sql, parsed_rows)
    return len(parsed_rows)


def _effective_discount(discount: str, discount_end_ts: float, mall_free_end_ts: float, now: float) -> tuple[str, bool]:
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
        "is_fav": bool(row["is_fav"]),
        "imdb": row["imdb"] or "",
        "url": "mteam:" + tid,
        "page": f"https://kp.m-team.cc/detail/{tid}",
        "source": "馒头·成人" if adult else "馒头",
    }


def list_categories(state_dir: str, include_adult: bool = True) -> list[dict]:
    """返回两级分类树（含「综合全部」「成人全部」「⭐ 收藏」与动态一级/二级分类），附带本地缓存计数。"""
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            _ensure_tree_seeded(conn)
            prog_rows = {
                r["cat_id"]: dict(r)
                for r in conn.execute("SELECT * FROM cat_progress").fetchall()
            }
            # 一次性统计各 (mode, category_id) 本地缓存条数
            leaf_counts: dict[tuple[str, str], int] = {}
            mode_totals: dict[str, int] = {"normal": 0, "adult": 0}
            for r in conn.execute(
                "SELECT mode, category_id, COUNT(1) AS cnt FROM torrents WHERE deleted = 0 GROUP BY mode, category_id"
            ).fetchall():
                m = r["mode"]
                c = int(r["cnt"] or 0)
                leaf_counts[(m, r["category_id"])] = c
                mode_totals[m] = mode_totals.get(m, 0) + c

            fav_counts: dict[str, int] = {"normal": 0, "adult": 0}
            for r in conn.execute(
                "SELECT mode, COUNT(1) AS cnt FROM torrents WHERE deleted = 0 AND is_fav = 1 GROUP BY mode"
            ).fetchall():
                fav_counts[r["mode"]] = int(r["cnt"] or 0)

            tree_rows = conn.execute(
                "SELECT * FROM cat_tree ORDER BY sort_order ASC, CAST(id AS INTEGER) ASC"
            ).fetchall()

            parents_by_mode: dict[str, list[sqlite3.Row]] = {"normal": [], "adult": []}
            children_by_parent: dict[str, list[sqlite3.Row]] = {}
            for r in tree_rows:
                if r["parent_id"]:
                    children_by_parent.setdefault(r["parent_id"], []).append(r)
                else:
                    parents_by_mode.setdefault(r["mode"], []).append(r)

            def _build_entry(cid: str, label: str, mode: str, adult: bool, cached: int,
                             cats: list[str], *, only_fav: bool = False,
                             children: list[dict] | None = None) -> dict:
                prog = prog_rows.get(cid) or {}
                return {
                    "id": cid,
                    "label": label,
                    "mode": mode,
                    "adult": adult,
                    "only_fav": only_fav,
                    "categories": cats,
                    "children": children or [],
                    "cached_count": cached,
                    "loaded_pages": int(prog.get("loaded_pages") or 0),
                    "total_pages": int(prog.get("total_pages") or 0),
                    "total_count": int(prog.get("total_count") or 0),
                    "last_sync_at": float(prog.get("last_sync_at") or 0),
                }

            out: list[dict] = []
            # 综合收藏 + 综合全部
            out.append(_build_entry("fav_normal", "综合收藏", "normal", False, fav_counts.get("normal", 0), [], only_fav=True))
            out.append(_build_entry("normal_all", "综合全部", "normal", False, mode_totals.get("normal", 0), []))

            # 综合区动态一级大类 + 二级子分类
            for p in parents_by_mode.get("normal", []):
                pid = p["id"]
                ch_rows = children_by_parent.get(pid, [])
                child_items = []
                leaf_ids = []
                total_cached = 0
                for ch in ch_rows:
                    chid = ch["id"]
                    leaf_ids.append(chid)
                    c_cnt = leaf_counts.get(("normal", chid), 0)
                    total_cached += c_cnt
                    child_items.append(
                        _build_entry(
                            chid,
                            _clean_short_label(ch["name"], p["name"]),
                            "normal",
                            False,
                            c_cnt,
                            [chid],
                        )
                    )
                if not leaf_ids:
                    leaf_ids = [pid]
                    total_cached = leaf_counts.get(("normal", pid), 0)
                out.append(_build_entry(pid, p["name"], "normal", False, total_cached, leaf_ids, children=child_items))

            if include_adult:
                out.append(_build_entry("fav_adult", "成人收藏", "adult", True, fav_counts.get("adult", 0), [], only_fav=True))
                out.append(_build_entry("adult_all", "成人全部", "adult", True, mode_totals.get("adult", 0), []))
                for p in parents_by_mode.get("adult", []):
                    pid = p["id"]
                    ch_rows = children_by_parent.get(pid, [])
                    child_items = []
                    leaf_ids = []
                    total_cached = 0
                    for ch in ch_rows:
                        chid = ch["id"]
                        leaf_ids.append(chid)
                        c_cnt = leaf_counts.get(("adult", chid), 0)
                        total_cached += c_cnt
                        child_items.append(
                            _build_entry(
                                chid,
                                _clean_short_label(ch["name"], p["name"]),
                                "adult",
                                True,
                                c_cnt,
                                [chid],
                            )
                        )
                    if not leaf_ids:
                        leaf_ids = [pid]
                        total_cached = leaf_counts.get(("adult", pid), 0)
                    out.append(_build_entry(pid, p["name"], "adult", True, total_cached, leaf_ids, children=child_items))

            return out
        finally:
            conn.close()


def is_adult_category(state_dir: str, cat_id: str) -> bool:
    """判断任意分类 ID（含动态子分类/收藏/旧别名）是否属于成人区。"""
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            spec = _resolve_category_spec(conn, cat_id)
            return bool(spec["adult"])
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
    """按需拉取指定分类（含二级子分类、我的收藏）的一页（200 条）并 UPSERT 进本地 SQLite。"""
    if not callable(mteam_call_fn):
        raise RuntimeError("未提供 M-Team 请求函数")

    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            spec = _resolve_category_spec(conn, cat_id)
            norm_id = spec["id"]
            prog = conn.execute(
                "SELECT * FROM cat_progress WHERE cat_id = ?", (norm_id,)
            ).fetchone()
            loaded_pages = int(prog["loaded_pages"]) if prog else 0
            prev_total_pages = int(prog["total_pages"]) if prog else 0
            prev_total_count = int(prog["total_count"]) if prog else 0
            cat_name_map = {
                r["id"]: r["name"]
                for r in conn.execute("SELECT id, name FROM cat_tree WHERE is_leaf = 1").fetchall()
            }
        finally:
            conn.close()

    act = str(action or "latest").strip().lower()
    if act == "next":
        page_num = max(1, loaded_pages + 1)
    else:
        act = "latest"
        page_num = 1

    payload: dict = {
        "keyword": "",
        "categories": list(spec["categories"]),
        "pageNumber": page_num,
        "pageSize": int(page_size or DEFAULT_PAGE_SIZE),
        "visible": 1,
        "mode": spec["mode"],
        "sortField": "CREATED_DATE",
        "sortDirection": "DESC",
    }
    if spec.get("only_fav"):
        payload["onlyFav"] = 1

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
        item = _parse_torrent_row(
            raw,
            spec["mode"],
            now,
            sub_info_fn=sub_info_fn,
            cat_name_map=cat_name_map,
            force_fav=bool(spec.get("only_fav")),
        )
        if item:
            parsed.append(item)

    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            with conn:
                # 收藏列表单页全量刷新时，把已取消收藏的旧记录清理掉 is_fav=0
                if spec.get("only_fav") and act == "latest" and total_pages <= 1:
                    conn.execute("UPDATE torrents SET is_fav = 0 WHERE mode = ?", (spec["mode"],))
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
                    (norm_id, spec["mode"], new_loaded, total_pages, total_count, now),
                )
            where_sql, params = _spec_where_clause(spec)
            cached_count = int(
                conn.execute(f"SELECT COUNT(1) FROM torrents WHERE {where_sql}", params).fetchone()[0] or 0
            )
            return {
                "ok": True,
                "cat_id": norm_id,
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


def toggle_favorite(
    state_dir: str,
    tid: str,
    make: bool,
    *,
    mteam_call_fn=None,
) -> dict:
    """在馒头站内收藏 / 取消收藏指定种子，并同步更新本地 SQLite 缓存。"""
    tid_s = str(tid or "").strip()
    if not tid_s or not tid_s.isdigit():
        raise ValueError("无效的种子 ID")
    if not callable(mteam_call_fn):
        raise RuntimeError("未提供 M-Team 请求函数")

    mteam_call_fn(
        "/api/torrent/collection",
        form={"id": tid_s, "make": "true" if make else "false"},
        timeout=15,
        tries=2,
        budget=25,
    )
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            with conn:
                conn.execute(
                    "UPDATE torrents SET is_fav = ? WHERE tid = ?",
                    (1 if make else 0, tid_s),
                )
        finally:
            conn.close()
    return {
        "ok": True,
        "tid": tid_s,
        "is_fav": bool(make),
        "msg": "已加入馒头收藏" if make else "已取消馒头收藏",
    }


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
    """毫秒级查询本地分类缓存（支持动态一级/二级分类与收藏），实时判定促销过期。"""
    now = float(now_fn()) if callable(now_fn) else time.time()

    conn = _connect(state_dir)
    try:
        spec = _resolve_category_spec(conn, cat_id)
        if spec["adult"] and not include_adult:
            raise PermissionError("当前处于纯净模式，无法访问成人分类")

        norm_id = spec["id"]
        where_sql, params = _spec_where_clause(spec)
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
            clauses.append(
                "((mall_free_end_ts = -1 OR mall_free_end_ts >= ?) "
                "OR (discount IN ('FREE', '_2X_FREE') AND (discount_end_ts = 0 OR discount_end_ts >= ?)))"
            )
            params.extend([now, now])

        if only_undownloaded and qb_tids:
            tid_list = [str(t) for t in qb_tids if t]
            if len(tid_list) <= 500:
                ph = ",".join("?" for _ in tid_list)
                clauses.append(f"tid NOT IN ({ph})")
                params.extend(tid_list)
            else:
                conn.execute("CREATE TEMP TABLE IF NOT EXISTS _excl_tids (tid TEXT PRIMARY KEY)")
                conn.execute("DELETE FROM _excl_tids")
                conn.executemany("INSERT OR IGNORE INTO _excl_tids (tid) VALUES (?)", [(t,) for t in tid_list])
                clauses.append("tid NOT IN (SELECT tid FROM _excl_tids)")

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

        prog = conn.execute(
            "SELECT * FROM cat_progress WHERE cat_id = ?", (norm_id,)
        ).fetchone()
        base_where, base_params = _spec_where_clause(spec)
        cached_count = int(
            conn.execute(f"SELECT COUNT(1) FROM torrents WHERE {base_where}", base_params).fetchone()[0] or 0
        )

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
            "cat_id": norm_id,
            "parent_id": spec.get("parent_id"),
            "only_fav": bool(spec.get("only_fav")),
            "label": spec["label"],
            "mode": spec["mode"],
            "adult": spec["adult"],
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
            cat_name_map = {
                r["id"]: r["name"]
                for r in conn.execute("SELECT id, name FROM cat_tree WHERE is_leaf = 1").fetchall()
            }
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

    det_mode = str(detail.get("mode") or existing_mode or "normal").lower()
    if det_mode not in ("normal", "adult"):
        det_mode = existing_mode
    parsed = _parse_torrent_row(detail, det_mode, now, sub_info_fn=sub_info_fn, cat_name_map=cat_name_map)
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


def ingest_raw_rows(
    state_dir: str,
    rows: list,
    *,
    mode: str = "normal",
    sub_info_fn=None,
    now_fn=None,
) -> int:
    """单向顺路喂库：将刷流 / 订阅 / 全站搜索已拉回的 M-Team 原始行原位 UPSERT 进本地 SQLite。

    不改动 cat_progress（避免干扰分类库翻页进度），零额外网络请求。
    """
    if not rows or not isinstance(rows, list) or not state_dir:
        return 0
    now = float(now_fn()) if callable(now_fn) else time.time()
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            _ensure_tree_seeded(conn)
            cat_name_map = {
                r["id"]: r["name"]
                for r in conn.execute("SELECT id, name FROM cat_tree WHERE is_leaf = 1").fetchall()
            }
            parsed = []
            for raw in rows:
                item = _parse_torrent_row(
                    raw, mode, now, sub_info_fn=sub_info_fn, cat_name_map=cat_name_map
                )
                if item:
                    parsed.append(item)
            if not parsed:
                return 0
            with conn:
                return _upsert_rows(conn, parsed)
        finally:
            conn.close()


def ingest_raw_rows_async(
    state_dir: str,
    rows: list,
    *,
    mode: str = "normal",
    sub_info_fn=None,
) -> None:
    """后台非阻塞顺路喂库：绝不拖慢刷流 / 订阅 / 全站搜索主链路，失败静默忽略。"""
    if not rows or not isinstance(rows, list) or not state_dir:
        return
    snapshot = list(rows)

    def _run():
        try:
            ingest_raw_rows(state_dir, snapshot, mode=mode, sub_info_fn=sub_info_fn)
        except Exception:  # noqa: BLE001
            pass

    try:
        _INGEST_POOL.submit(_run)
    except Exception:  # noqa: BLE001
        pass


def search_local_rows(
    state_dir: str,
    keyword: str,
    *,
    include_adult: bool = False,
    imdb: str = "",
    limit: int = 40,
    cat_path_fn=None,
    now_fn=None,
) -> list[dict]:
    """全站搜索 5ms 本地首屏秒出：从本地 SQLite 命中已知馒头种子（含实时促销过期判定与 L1/L2 隔离）。"""
    kw = str(keyword or "").strip()
    imdb_clean = str(imdb or "").strip().lower()
    if (not kw or len(kw) < 2) and not imdb_clean:
        return []
    dbp = db_path_for(state_dir)
    if not os.path.isfile(dbp):
        return []

    now = float(now_fn()) if callable(now_fn) else time.time()
    clauses = ["deleted = 0"]
    params: list = []
    if not include_adult:
        clauses.append("mode = 'normal'")

    match_parts = []
    if imdb_clean:
        match_parts.append("imdb = ?")
        params.append(imdb_clean)
    if kw and len(kw) >= 2:
        like = f"%{kw}%"
        match_parts.append("(name LIKE ? OR small_descr LIKE ?)")
        params.extend([like, like])
    if not match_parts:
        return []
    clauses.append("(" + " OR ".join(match_parts) + ")")

    lim = max(1, min(100, int(limit or 40)))
    where_sql = " AND ".join(clauses)

    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            rows = conn.execute(
                f"SELECT * FROM torrents WHERE {where_sql} ORDER BY seeders DESC, created_ts DESC LIMIT ?",
                params + [lim],
            ).fetchall()
            return [_format_item(r, now, cat_path_fn=cat_path_fn) for r in rows]
        finally:
            conn.close()
