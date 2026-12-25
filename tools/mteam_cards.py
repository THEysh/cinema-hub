#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M-Team（馒头）卡片实时查价与快捷交易模块（复用现有 M-Team x-api-key，零额外配置）。

设计边界：
  1. 复用系统设置中已配置的 MTEAM_API_KEY 与三入口自动容错（api.m-team.cc / api.m-team.io / api2.m-team.cc）；
  2. 只做「查价 / 看盘口 / 人工确认下单 / 节流串行批量挂卖」，绝不做毫秒级无人值守抢卡机器人；
  3. 批量挂卖采用后台串行队列（默认 2.0 秒/笔），遇站方限流或异常立即熔断停止，保护账号安全；
  4. 读接口内置短缓存（10~20s），避免多标签页打开放大站方请求。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from pt_sites.http_client import create_tls_context

_DEFAULT_HOSTS: Tuple[str, ...] = ("api.m-team.cc", "api.m-team.io", "api2.m-team.cc")
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_LOCK = threading.RLock()
_API_PACE_LOCK = threading.Lock()
_CACHE: Dict[str, Tuple[float, Any]] = {}
_LAST_API_TS = 0.0
_API_MIN_GAP_SEC = 1.1       # 全局卡市请求最小间隔（匀速发出，避免并发突发撞 M-Team 频控）
_COOLDOWN_UNTIL = 0.0        # 触发限流后的全局冷却截止时间戳
_LAST_WRITE_TS = 0.0
_WRITE_MIN_GAP_SEC = 2.0
_BATCH_DELAY_SEC = 3.5       # 批量挂卖每笔间隔（3.5s 稳态节奏，大幅降低触发写接口限流概率）
_BATCH_RETRY_DELAYS: Tuple[float, ...] = (10.0, 20.0)  # 批量卖遇偶发限流自动退避等待秒数（最多重试 2 次）
_BATCH_MAX_ITEMS = 60

_BATCH_JOB: Dict[str, Any] = {
    "state": "idle",       # idle | running | done | stopped | error
    "total": 0,
    "done": 0,
    "ok_count": 0,
    "fail_count": 0,
    "current": "",
    "results": [],         # [{cardId, name, netPrice, ok, error}]
    "stop_requested": False,
    "started_at": 0,
    "updated_at": 0,
    "error": "",
}

# 外部依赖注入（可选：未注入时自动回落读取 settings_store）
_KEY_GETTER = None
_HOSTS_GETTER = None


def configure(key_getter=None, hosts_getter=None) -> None:
    global _KEY_GETTER, _HOSTS_GETTER
    _KEY_GETTER = key_getter
    _HOSTS_GETTER = hosts_getter


def _get_api_key() -> str:
    if callable(_KEY_GETTER):
        try:
            k = str(_KEY_GETTER() or "").strip()
            if k:
                return k
        except Exception:  # noqa: BLE001
            pass
    env_k = (os.environ.get("MTEAM_API_KEY") or "").strip()
    if env_k:
        return env_k
    try:
        import settings_store as ss
        vals, _, _ = ss.effective_values()
        return str(vals.get("mteam_api_key") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _get_hosts() -> List[str]:
    hosts: List[str] = []
    if callable(_HOSTS_GETTER):
        try:
            for h in (_HOSTS_GETTER() or []):
                hs = str(h or "").strip().replace("https://", "").replace("http://", "").split("/", 1)[0]
                if hs and hs not in hosts:
                    hosts.append(hs)
        except Exception:  # noqa: BLE001
            pass
    for d in _DEFAULT_HOSTS:
        if d not in hosts:
            hosts.append(d)
    return hosts


_SWR_INFLIGHT: set = set()


def _cache_get(key: str, ttl: float) -> Any:
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and (now - hit[0]) < ttl:
            return hit[1]
    return None


def _cache_get_any(key: str) -> Any:
    """无视 TTL 取缓存旧值（供 Stale-While-Revalidate 秒回）。"""
    with _LOCK:
        hit = _CACHE.get(key)
        if hit:
            return hit[1]
    return None


def _swr_kick(key: str, fn) -> None:
    """后台单飞异步刷新，避免并发重复打站方接口。"""
    with _LOCK:
        if key in _SWR_INFLIGHT:
            return
        _SWR_INFLIGHT.add(key)

    def _run():
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass
        finally:
            with _LOCK:
                _SWR_INFLIGHT.discard(key)

    threading.Thread(target=_run, name=f"card-swr-{key[:16]}", daemon=True).start()


def _cache_set(key: str, val: Any) -> None:
    with _LOCK:
        if len(_CACHE) > 200:
            _CACHE.clear()
        _CACHE[key] = (time.time(), val)


def _cache_invalidate_prefix(*prefixes: str) -> None:
    with _LOCK:
        for k in list(_CACHE.keys()):
            if any(k.startswith(p) for p in prefixes):
                _CACHE.pop(k, None)


def _is_rate_limit_err(msg: str) -> bool:
    s = str(msg or "")
    return any(k in s for k in ("限流", "频繁", "頻繁", "429", "too many", "rate limit"))


def _pace_api_request() -> None:
    """全局匀速节流：确保发往 M-Team /api/pt-card/* 的所有读写请求串行间隔 >= _API_MIN_GAP_SEC。"""
    global _LAST_API_TS
    if _API_MIN_GAP_SEC <= 0:
        return
    with _API_PACE_LOCK:
        now = time.time()
        wait = max(0.0, _LAST_API_TS + _API_MIN_GAP_SEC - now)
        if _COOLDOWN_UNTIL > now:
            wait = max(wait, min(15.0, _COOLDOWN_UNTIL - now))
        if wait > 0:
            time.sleep(wait)
        _LAST_API_TS = time.time()


def _post_card_api(path: str, payload: Optional[Dict[str, Any]] = None, timeout: float = 12.0) -> Dict[str, Any]:
    """统一调用 M-Team /api/pt-card/* JSON 接口（全局匀速节流 + 三入口自动容错）。"""
    global _COOLDOWN_UNTIL
    api_key = _get_api_key()
    if not api_key:
        raise RuntimeError("尚未配置 M-Team API Key，请先在「系统设置 → M-Team 馒头 PT」填写并保存")

    _pace_api_request()
    raw_body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    ctx = create_tls_context()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": _UA,
        "x-api-key": api_key,
    }
    last_err = ""
    for host in _get_hosts():
        url = f"https://{host}/api{path}"
        req = urllib.request.Request(url, data=raw_body, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as he:
            body_txt = ""
            try:
                body_txt = he.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                pass
            if he.code == 401:
                raise RuntimeError("M-Team API Key 无效或已过期（HTTP 401）") from he
            if he.code == 429:
                with _API_PACE_LOCK:
                    _COOLDOWN_UNTIL = max(_COOLDOWN_UNTIL, time.time() + 8.0)
                raise RuntimeError("馒头接口触发限流（HTTP 429 请求过于频繁），请稍等片刻再试") from he
            if he.code == 403 and ("<html" in body_txt.lower() or "forbidden" in body_txt.lower()):
                last_err = f"{host} 返回地区/WAF 403"
                continue
            last_err = f"{host} HTTP {he.code}"
            continue
        except Exception as exc:  # noqa: BLE001
            last_err = f"{host} {type(exc).__name__}: {exc}"
            continue

        code = str(data.get("code", ""))
        if code != "0":
            msg = str(data.get("message") or f"code={code}")
            if "頻繁" in msg or "频繁" in msg:
                with _API_PACE_LOCK:
                    _COOLDOWN_UNTIL = max(_COOLDOWN_UNTIL, time.time() + 8.0)
                raise RuntimeError("馒头接口触发限流（请求过于频繁），请稍等片刻再试")
            raise RuntimeError(msg)
        return data

    raise RuntimeError(f"无法连接馒头卡片接口：{last_err or '所有入口均不可达'}")


def _to_int(v: Any, default: int = 0) -> int:
    try:
        if v is None or v == "":
            return default
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _to_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None or v == "":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- 查价与看板（只读）

def get_overview(force: bool = False) -> Dict[str, Any]:
    """返回魔力/宝石余额 + 市场全局统计（缓存过期时 SWR 秒回旧值 + 后台静默刷新）。"""
    ck = "overview"
    if not force:
        hit = _cache_get(ck, 20.0)
        if hit is not None:
            return hit
        stale = _cache_get_any(ck)
        if stale is not None:
            _swr_kick(ck, lambda: get_overview(force=True))
            return {**stale, "batch": get_batch_status()}

    bal_resp = _post_card_api("/pt-card/gem/balance", {})
    bal_data = bal_resp.get("data") or {}
    stats_data: Dict[str, Any] = {}
    try:
        st_resp = _post_card_api("/pt-card/market/stats", {})
        stats_data = st_resp.get("data") or {}
    except Exception:  # noqa: BLE001
        stats_data = {}

    out = {
        "ok": True,
        "balance": _to_int(bal_data.get("balance"), 0),
        "stats": {
            "open_orders": _to_int(stats_data.get("openOrders"), 0),
            "active_variants": _to_int(stats_data.get("activeVariants"), 0),
            "vol_24h": _to_int(stats_data.get("vol24h"), 0),
            "vol_24h_amount": _to_int(stats_data.get("vol24hAmount"), 0),
            "fee_burned_24h": _to_int(stats_data.get("feeBurned24h"), 0),
        },
        "batch": get_batch_status(),
    }
    _cache_set(ck, out)
    return out


def get_market(
    page: int = 1,
    size: int = 50,
    rarity: str = "",
    keyword: str = "",
    sort: str = "",
    side: str = "",
    force: bool = False,
) -> Dict[str, Any]:
    """按稀有度（N/R/SR/SSR）与关键词查询市场实时价格列表。"""
    page = max(1, int(page or 1))
    size = max(1, min(100, int(size or 50)))
    rarity_u = str(rarity or "").strip().upper()
    kw = str(keyword or "").strip()
    sort_s = str(sort or "").strip()
    side_s = str(side or "").strip()

    ck = f"market:{page}:{size}:{rarity_u}:{kw}:{sort_s}:{side_s}"
    if not force:
        hit = _cache_get(ck, 20.0)
        if hit is not None:
            return hit

    body: Dict[str, Any] = {"pageNumber": page, "pageSize": size}
    if rarity_u:
        body["rarity"] = rarity_u
    if kw:
        body["keyword"] = kw
    if sort_s:
        body["sort"] = sort_s
    if side_s:
        body["side"] = side_s

    resp = _post_card_api("/pt-card/market/list", body)
    d = resp.get("data") or {}
    rows_raw = d.get("data") or []
    rows = []
    asks_valid: List[int] = []
    for r in rows_raw:
        if not isinstance(r, dict):
            continue
        var = r.get("variant") if isinstance(r.get("variant"), dict) else {}
        low_ask = _to_int(r.get("lowestAsk"), 0)
        hi_bid = _to_int(r.get("highestBid"), 0)
        last_p = _to_int(r.get("last"), 0)
        if low_ask > 0:
            asks_valid.append(low_ask)
        rows.append({
            "filmId": str(var.get("filmId") or r.get("filmId") or ""),
            "rarity": str(var.get("rarity") or r.get("rarity") or "").upper(),
            "provenance": str(var.get("provenance") or r.get("provenance") or "real"),
            "filmName": str(r.get("filmName") or ""),
            "title": str(r.get("title") or ""),
            "year": str(r.get("year") or ""),
            "poster": str(r.get("poster") or ""),
            "lowestAsk": low_ask if low_ask > 0 else None,
            "highestBid": hi_bid if hi_bid > 0 else None,
            "last": last_p if last_p > 0 else None,
            "chg24h": _to_float(r.get("chg24h"), 0.0),
            "vol24h": _to_int(r.get("vol24h"), 0),
            "spark7d": [_to_float(x, 0.0) for x in (r.get("spark7d") or [])],
        })

    out = {
        "ok": True,
        "page": _to_int(d.get("pageNumber"), page),
        "size": _to_int(d.get("pageSize"), size),
        "total": _to_int(d.get("total"), len(rows)),
        "totalPages": _to_int(d.get("totalPages"), 1),
        "summary": {
            "minAsk": min(asks_valid) if asks_valid else None,
            "maxAsk": max(asks_valid) if asks_valid else None,
            "avgAsk": int(round(sum(asks_valid) / len(asks_valid))) if asks_valid else None,
            "pricedCount": len(asks_valid),
        },
        "rows": rows,
    }
    _cache_set(ck, out)
    return out


def get_inventory(
    page: int = 1,
    size: int = 50,
    rarity: str = "",
    keyword: str = "",
    only_tradeable: bool = False,
    force: bool = False,
) -> Dict[str, Any]:
    """查询用户背包卡片，支持按稀有度与关键词筛选。"""
    page = max(1, int(page or 1))
    size = max(1, min(100, int(size or 50)))
    rarity_u = str(rarity or "").strip().upper()
    kw = str(keyword or "").strip()

    ck = f"inv:{page}:{size}:{rarity_u}:{kw}:{int(bool(only_tradeable))}"
    if not force:
        hit = _cache_get(ck, 10.0)
        if hit is not None:
            return hit

    body: Dict[str, Any] = {"pageNumber": page, "pageSize": size}
    if rarity_u:
        body["rarity"] = rarity_u
    if kw:
        body["keyword"] = kw
    if only_tradeable:
        body["onlyTradeable"] = True

    resp = _post_card_api("/pt-card/inventory", body)
    d = resp.get("data") or {}
    rows_raw = d.get("data") or []
    from datetime import datetime, timedelta, timezone
    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for r in rows_raw:
        if not isinstance(r, dict):
            continue
        lock_until = str(r.get("tradeLockUntil") or "").strip()
        lock_norm = lock_until.replace("T", " ").replace("/", "-")[:19]
        locked = bool(len(lock_norm) >= 10 and lock_norm > now_str)
        rows.append({
            "cardId": _to_int(r.get("id"), 0),
            "filmId": str(r.get("filmId") or ""),
            "filmName": str(r.get("filmName") or ""),
            "title": str(r.get("title") or ""),
            "year": str(r.get("year") or ""),
            "rarity": str(r.get("rarity") or "").upper(),
            "provenance": str(r.get("provenance") or "real"),
            "serial": str(r.get("serial") or ""),
            "poster": str(r.get("poster") or ""),
            "torrentId": str(r.get("torrentId") or ""),
            "currentSeeders": _to_int(r.get("currentSeeders"), 0),
            "createdDate": str(r.get("createdDate") or ""),
            "tradeLockUntil": lock_until,
            "locked": locked,
        })

    out = {
        "ok": True,
        "page": _to_int(d.get("pageNumber"), page),
        "size": _to_int(d.get("pageSize"), size),
        "total": _to_int(d.get("total"), len(rows)),
        "totalPages": _to_int(d.get("totalPages"), 1),
        "rows": rows,
    }
    _cache_set(ck, out)
    return out


def get_orderbook(film_id: str, rarity: str, provenance: str = "real", force: bool = False) -> Dict[str, Any]:
    """查询单张卡片的实时盘口（卖一~卖五、买一~买五、近期成交）。"""
    fid = str(film_id or "").strip()
    rar = str(rarity or "").strip().upper()
    prov = str(provenance or "real").strip() or "real"
    if not fid or not rar:
        raise ValueError("缺少 filmId 或 rarity 参数")

    ck = f"ob:{fid}:{rar}:{prov}"
    if not force:
        hit = _cache_get(ck, 10.0)
        if hit is not None:
            return hit

    resp = _post_card_api("/pt-card/market/orderbook", {
        "filmId": fid,
        "rarity": rar,
        "provenance": prov,
    })
    d = resp.get("data") or {}

    def _norm_levels(arr: Any) -> List[Dict[str, int]]:
        res = []
        for x in (arr or []):
            if not isinstance(x, dict):
                continue
            res.append({
                "price": _to_int(x.get("price"), 0),
                "qty": _to_int(x.get("qty"), 0),
                "orderCount": _to_int(x.get("orderCount"), 0),
            })
        return res

    asks = _norm_levels(d.get("asks"))
    bids = _norm_levels(d.get("bids"))
    trades = []
    for t in (d.get("recentTrades") or [])[:20]:
        if isinstance(t, dict):
            trades.append({
                "price": _to_int(t.get("price"), 0),
                "qty": _to_int(t.get("qty"), 1),
                "time": str(t.get("createdDate") or t.get("time") or ""),
            })

    out = {
        "ok": True,
        "filmId": fid,
        "rarity": rar,
        "provenance": prov,
        "lowestAsk": asks[0]["price"] if asks else None,
        "highestBid": bids[0]["price"] if bids else None,
        "asks": asks,
        "bids": bids,
        "recentTrades": trades,
    }
    _cache_set(ck, out)
    return out


def get_my_orders(page: int = 1, size: int = 50, force: bool = False) -> Dict[str, Any]:
    """查询我的当前挂单与历史订单。"""
    page = max(1, int(page or 1))
    size = max(1, min(100, int(size or 50)))
    ck = f"myo:{page}:{size}"
    if not force:
        hit = _cache_get(ck, 10.0)
        if hit is not None:
            return hit

    resp = _post_card_api("/pt-card/market/myorders", {"pageNumber": page, "pageSize": size})
    d = resp.get("data") or {}
    rows = []
    for r in (d.get("data") or []):
        if not isinstance(r, dict):
            continue
        rows.append({
            "orderId": _to_int(r.get("id"), 0),
            "cardId": _to_int(r.get("cardId"), 0),
            "filmId": str(r.get("filmId") or ""),
            "filmName": str(r.get("filmName") or ""),
            "title": str(r.get("title") or ""),
            "year": str(r.get("year") or ""),
            "rarity": str(r.get("rarity") or "").upper(),
            "provenance": str(r.get("provenance") or "real"),
            "price": _to_int(r.get("price"), 0),
            "qty": _to_int(r.get("qty"), 1),
            "side": str(r.get("side") or ""),
            "status": str(r.get("status") or ""),
            "poster": str(r.get("poster") or ""),
            "createdDate": str(r.get("createdDate") or ""),
            "filledAt": str(r.get("filledAt") or ""),
            "cancelledAt": str(r.get("cancelledAt") or ""),
        })

    out = {
        "ok": True,
        "page": _to_int(d.get("pageNumber"), page),
        "size": _to_int(d.get("pageSize"), size),
        "total": _to_int(d.get("total"), len(rows)),
        "totalPages": _to_int(d.get("totalPages"), 1),
        "rows": rows,
    }
    _cache_set(ck, out)
    return out


# ---------------------------------------------------------------- 智能定价（同稀有度近 5 笔均价 / 本卡最近成交最低价）

_DEFAULT_RARITIES: Tuple[str, ...] = ("N", "R", "SR", "SSR", "UR")


def get_rarity_floors(
    rarities: Optional[List[str]] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """查询各稀有度当前市场在售最低价（floorAsk，来自 /pt-card/market/list sort=PRICE_ASC）。

    ★ 按「单个稀有度」独立缓存 120s：页面刚加载过全量 5 个稀有度后，
      批量卖卡按单稀有度查询 100% 命中缓存，零额外站方请求。
    """
    want = [str(r or "").strip().upper() for r in (rarities or list(_DEFAULT_RARITIES)) if str(r or "").strip()]
    if not want:
        want = list(_DEFAULT_RARITIES)

    out_map: Dict[str, Any] = {}
    for rar in want:
        f_ck = f"rfloor:{rar}"
        if not force:
            f_hit = _cache_get(f_ck, 180.0)
            if f_hit is not None:
                out_map[rar] = {
                    "rarity": rar,
                    "floorAsk": f_hit.get("floorAsk"),
                    "floorFilm": str(f_hit.get("floorFilm") or ""),
                }
                continue
            f_stale = _cache_get_any(f_ck)
            if f_stale is not None:
                _swr_kick(f_ck, lambda _r=rar: get_rarity_floors([_r], force=True))
                out_map[rar] = {
                    "rarity": rar,
                    "floorAsk": f_stale.get("floorAsk"),
                    "floorFilm": str(f_stale.get("floorFilm") or ""),
                }
                continue

        floor_ask: Optional[int] = None
        floor_film = ""
        err_msg = ""
        try:
            m_resp = _post_card_api("/pt-card/market/list", {
                "rarity": rar,
                "pageNumber": 1,
                "pageSize": 5,
                "sort": "PRICE_ASC",
            })
            m_rows = (m_resp.get("data") or {}).get("data") or []
            for mr in m_rows:
                if not isinstance(mr, dict):
                    continue
                la = _to_int(mr.get("lowestAsk"), 0)
                if la > 0 and (floor_ask is None or la < floor_ask):
                    floor_ask = la
                    floor_film = str(mr.get("filmName") or "")
            _cache_set(f_ck, {"floorAsk": floor_ask, "floorFilm": floor_film})
        except Exception as exc:  # noqa: BLE001
            floor_ask = None
            err_msg = str(exc)

        item: Dict[str, Any] = {
            "rarity": rar,
            "floorAsk": floor_ask,
            "floorFilm": floor_film,
        }
        if err_msg:
            item["error"] = err_msg
        out_map[rar] = item

    return {"ok": True, "rarities": out_map}


# ---------------------------------------------------------------- 快捷买卖与撤单（写操作）

# 馒头卡市挂卖接口 /pt-card/market/sell 接收的是「卖家到手净价 netPrice」，
# 站方会在此基础上加收 5% 交易手续费作为市场挂牌标价（lowestAsk / myorders.price = ceil(netPrice * 1.05)）。
_MARKET_FEE_NUM = 105
_MARKET_FEE_DEN = 100


def ask_to_net_price(target_ask: int) -> int:
    """将期望的市场挂牌标价（含 5% 手续费）反推为 /market/sell 所需的卖家净价 netPrice。"""
    ask = _to_int(target_ask, 0)
    if ask <= 1:
        return 1
    return max(1, (ask * _MARKET_FEE_DEN) // _MARKET_FEE_NUM)


def _guard_write_rate() -> None:
    global _LAST_WRITE_TS
    with _LOCK:
        now = time.time()
        gap = now - _LAST_WRITE_TS
        if gap < _WRITE_MIN_GAP_SEC:
            raise RuntimeError(f"操作过快，请等待 {max(1, int(round(_WRITE_MIN_GAP_SEC - gap)))} 秒后再试")
        _LAST_WRITE_TS = now


def sell_card(card_id: int, net_price: int, bypass_cooldown: bool = False) -> Dict[str, Any]:
    """按用户指定净价挂卖单张卡片。"""
    cid = _to_int(card_id, 0)
    price = _to_int(net_price, 0)
    if cid <= 0:
        raise ValueError("cardId 无效")
    if price < 1 or price > 100_000_000:
        raise ValueError("售价必须为正整数（1 ~ 100,000,000）")
    if not bypass_cooldown:
        _guard_write_rate()
    resp = _post_card_api("/pt-card/market/sell", {"cardId": cid, "netPrice": price})
    _cache_invalidate_prefix("inv:", "myo:", "overview", "ob:", "market:", "rfloor:")
    return {
        "ok": True,
        "cardId": cid,
        "netPrice": price,
        "data": resp.get("data"),
        "msg": f"挂卖成功（卡片 #{cid}，净价 {price}）",
    }


def buy_card(film_id: str, rarity: str, price: int, provenance: str = "real", order_id: int = 0) -> Dict[str, Any]:
    """按指定价格快速买入市场在售卡片。"""
    fid = str(film_id or "").strip()
    rar = str(rarity or "").strip().upper()
    prov = str(provenance or "real").strip() or "real"
    p = _to_int(price, 0)
    if not fid or not rar:
        raise ValueError("缺少 filmId 或 rarity")
    if p < 1 or p > 100_000_000:
        raise ValueError("买入价格必须为正整数")
    _guard_write_rate()
    body: Dict[str, Any] = {"filmId": fid, "rarity": rar, "provenance": prov, "price": p}
    if _to_int(order_id, 0) > 0:
        body["orderId"] = _to_int(order_id, 0)
    resp = _post_card_api("/pt-card/market/buy", body)
    _cache_invalidate_prefix("inv:", "myo:", "overview", "ob:", "market:")
    return {
        "ok": True,
        "data": resp.get("data"),
        "msg": f"买入成功（{rar} · {p}）",
    }


def cancel_order(order_id: int, bypass_cooldown: bool = False) -> Dict[str, Any]:
    """撤销我的挂单。"""
    oid = _to_int(order_id, 0)
    if oid <= 0:
        raise ValueError("orderId 无效")
    if not bypass_cooldown:
        _guard_write_rate()
    resp = _post_card_api("/pt-card/market/cancel", {"orderId": oid})
    _cache_invalidate_prefix("inv:", "myo:", "overview", "ob:", "market:", "rfloor:")
    return {
        "ok": True,
        "orderId": oid,
        "data": resp.get("data"),
        "msg": f"已撤销挂单 #{oid}",
    }


# ---------------------------------------------------------------- 安全节流串行批量挂卖

def get_batch_status() -> Dict[str, Any]:
    with _LOCK:
        snap = dict(_BATCH_JOB)
        snap["results"] = list(_BATCH_JOB["results"])[-50:]
        return snap


def stop_batch_sell() -> Dict[str, Any]:
    with _LOCK:
        if _BATCH_JOB["state"] == "running":
            _BATCH_JOB["stop_requested"] = True
            _BATCH_JOB["updated_at"] = int(time.time())
            return {"ok": True, "msg": "已请求停止剩余批量挂卖任务"}
    return {"ok": True, "msg": "当前没有运行中的批量挂卖任务"}


def _batch_sell_worker(items: List[Dict[str, Any]]) -> None:
    rarity_avg_cache: Dict[str, Optional[int]] = {}
    for idx, it in enumerate(items):
        with _LOCK:
            if _BATCH_JOB["stop_requested"]:
                _BATCH_JOB["state"] = "stopped"
                _BATCH_JOB["current"] = ""
                _BATCH_JOB["updated_at"] = int(time.time())
                return
            _BATCH_JOB["current"] = str(it.get("name") or f"卡片 #{it['cardId']}")
            _BATCH_JOB["updated_at"] = int(time.time())
        price = _to_int(it.get("netPrice"), 0)
        mode = str(it.get("pricingMode") or "fixed").strip().lower()
        undercut = max(0, _to_int(it.get("undercut"), 0))
        max_attempts = 1 + len(_BATCH_RETRY_DELAYS)
        for attempt in range(max_attempts):
            try:
                if price < 1:
                    if mode == "rarity_floor":
                        rar = str(it.get("rarity") or "").upper()
                        if rar not in rarity_avg_cache:
                            r_res = get_rarity_floors([rar], force=False)
                            rarity_avg_cache[rar] = (r_res.get("rarities") or {}).get(rar, {}).get("floorAsk")
                        floor_p = _to_int(rarity_avg_cache.get(rar), 0)
                        if floor_p < 1:
                            raise ValueError(f"{rar} 卡当前市场无在售挂单，无法取最低价，已跳过")
                        target_ask = max(1, floor_p - undercut)
                        price = ask_to_net_price(target_ask)
                    else:
                        raise ValueError("未指定有效售价")

                sell_card(it["cardId"], price, bypass_cooldown=True)
                entry = {
                    "cardId": it["cardId"],
                    "name": str(it.get("name") or ""),
                    "netPrice": price,
                    "ok": True,
                    "error": "",
                }
                with _LOCK:
                    _BATCH_JOB["ok_count"] += 1
                    _BATCH_JOB["done"] += 1
                    _BATCH_JOB["results"].append(entry)
                    _BATCH_JOB["updated_at"] = int(time.time())
                break
            except Exception as exc:  # noqa: BLE001
                err_s = str(exc)
                # 偶发触发站方限流时，自动退避等待后重试（最多 2 次），避免刚卖 1~2 张就整批熔断
                if _is_rate_limit_err(err_s) and attempt < len(_BATCH_RETRY_DELAYS):
                    wait_s = _BATCH_RETRY_DELAYS[attempt]
                    card_label = str(it.get("name") or f"卡片 #{it['cardId']}")
                    with _LOCK:
                        _BATCH_JOB["current"] = f"{card_label}（触发限流，{int(wait_s)}s 后自动重试）"
                        _BATCH_JOB["updated_at"] = int(time.time())
                    # 分段 sleep 以便用户点击「停止」能及时响应
                    slept = 0.0
                    while slept < wait_s:
                        with _LOCK:
                            if _BATCH_JOB["stop_requested"]:
                                _BATCH_JOB["state"] = "stopped"
                                _BATCH_JOB["current"] = ""
                                _BATCH_JOB["updated_at"] = int(time.time())
                                return
                        step = min(0.5, wait_s - slept)
                        time.sleep(step)
                        slept += step
                    continue

                entry = {
                    "cardId": it["cardId"],
                    "name": str(it.get("name") or ""),
                    "netPrice": price,
                    "ok": False,
                    "error": err_s,
                }
                with _LOCK:
                    _BATCH_JOB["fail_count"] += 1
                    _BATCH_JOB["done"] += 1
                    _BATCH_JOB["results"].append(entry)
                    _BATCH_JOB["updated_at"] = int(time.time())
                    # 连续退避重试仍限流，或遇到鉴权失效/WAF/服务端异常时，安全熔断停止
                    low_err = err_s.lower()
                    if (
                        _is_rate_limit_err(err_s)
                        or any(k in low_err for k in ("401", "403", "502", "503", "waf", "turnstile"))
                    ):
                        _BATCH_JOB["state"] = "error"
                        _BATCH_JOB["error"] = f"已自动熔断停止：{err_s}"
                        _BATCH_JOB["current"] = ""
                        return
                break
        if idx + 1 < len(items):
            slept = 0.0
            while slept < _BATCH_DELAY_SEC:
                with _LOCK:
                    if _BATCH_JOB["stop_requested"]:
                        _BATCH_JOB["state"] = "stopped"
                        _BATCH_JOB["current"] = ""
                        _BATCH_JOB["updated_at"] = int(time.time())
                        return
                step = min(0.5, _BATCH_DELAY_SEC - slept)
                time.sleep(step)
                slept += step

    with _LOCK:
        _BATCH_JOB["state"] = "done"
        _BATCH_JOB["current"] = ""
        _BATCH_JOB["updated_at"] = int(time.time())


def start_batch_sell(items: List[Dict[str, Any]], undercut: int = 0) -> Dict[str, Any]:
    """启动安全串行批量挂卖（每笔间隔 3.5s，最多单批 60 张，支持固定价/同类别当前最低价减 X 魔力）。"""
    global_undercut = max(0, _to_int(undercut, 0))
    clean: List[Dict[str, Any]] = []
    seen = set()
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        cid = _to_int(it.get("cardId"), 0)
        price = _to_int(it.get("netPrice"), 0)
        mode = str(it.get("pricingMode") or "fixed").strip().lower()
        it_undercut = max(0, _to_int(it.get("undercut"), global_undercut))
        if cid <= 0 or cid in seen:
            continue
        if mode == "fixed" and price < 1:
            continue
        if mode not in ("fixed", "rarity_floor"):
            mode = "fixed"
            if price < 1:
                continue
        seen.add(cid)
        clean.append({
            "cardId": cid,
            "netPrice": price,
            "pricingMode": mode,
            "undercut": it_undercut,
            "filmId": str(it.get("filmId") or ""),
            "rarity": str(it.get("rarity") or "").upper(),
            "provenance": str(it.get("provenance") or "real") or "real",
            "name": str(it.get("name") or "")[:60],
        })
    if not clean:
        raise ValueError("请至少选择 1 张有效卡片")
    if len(clean) > _BATCH_MAX_ITEMS:
        raise ValueError(f"单批最多挂卖 {_BATCH_MAX_ITEMS} 张卡片，请分批操作以防触发站方频控")

    now = int(time.time())
    with _LOCK:
        if _BATCH_JOB["state"] == "running":
            raise RuntimeError("已有批量任务正在执行，请等待完成或先点停止")
        _BATCH_JOB.update({
            "state": "running",
            "job_type": "sell",
            "total": len(clean),
            "done": 0,
            "ok_count": 0,
            "fail_count": 0,
            "current": clean[0]["name"] or f"卡片 #{clean[0]['cardId']}",
            "results": [],
            "stop_requested": False,
            "started_at": now,
            "updated_at": now,
            "error": "",
        })
    threading.Thread(target=_batch_sell_worker, args=(clean,), name="mteam-card-batch", daemon=True).start()
    return {
        "ok": True,
        "msg": f"已启动安全批量挂卖（共 {len(clean)} 张，每笔间隔 {_BATCH_DELAY_SEC:g} 秒）",
        "batch": get_batch_status(),
    }


_REPRICE_STEP_SEC = 1.5


def _sleep_interruptible(sec: float) -> bool:
    """可中断睡眠；若收到停止请求返回 False，正常睡完返回 True。"""
    slept = 0.0
    while slept < sec:
        with _LOCK:
            if _BATCH_JOB["stop_requested"]:
                _BATCH_JOB["state"] = "stopped"
                _BATCH_JOB["current"] = ""
                _BATCH_JOB["updated_at"] = int(time.time())
                return False
        step = min(0.4, sec - slept)
        time.sleep(step)
        slept += step
    return True


def _resolve_unlocked_card_id(film_id: str, rarity: str) -> int:
    """撤单后若订单对象不含 cardId，回查背包找到同 filmId+rarity 的可交易卡片 ID。"""
    try:
        inv = get_inventory(page=1, size=50, rarity=rarity, force=True)
        for r in (inv.get("rows") or []):
            if not r.get("locked") and str(r.get("filmId") or "") == str(film_id or ""):
                cid = _to_int(r.get("cardId"), 0)
                if cid > 0:
                    return cid
    except Exception:  # noqa: BLE001
        pass
    return 0


def _batch_reprice_worker(orders: List[Dict[str, Any]], undercut: int = 0) -> None:
    """串行安全降价：先查各稀有度最新地板价 → 撤单 → 短暂停顿 → 按 max(1, 地板价 - undercut) 重挂。"""
    floor_cache: Dict[str, Optional[int]] = {}
    for idx, od in enumerate(orders):
        with _LOCK:
            if _BATCH_JOB["stop_requested"]:
                _BATCH_JOB["state"] = "stopped"
                _BATCH_JOB["current"] = ""
                _BATCH_JOB["updated_at"] = int(time.time())
                return
            label = str(od.get("name") or f"挂单 #{od['orderId']}")
            _BATCH_JOB["current"] = label
            _BATCH_JOB["updated_at"] = int(time.time())

        oid = _to_int(od.get("orderId"), 0)
        cid = _to_int(od.get("cardId"), 0)
        rar = str(od.get("rarity") or "").upper()
        fid = str(od.get("filmId") or "")
        cur_price = _to_int(od.get("price"), 0)
        target_ask = _to_int(od.get("targetPrice"), 0)
        cancelled = False

        max_attempts = 1 + len(_BATCH_RETRY_DELAYS)
        for attempt in range(max_attempts):
            try:
                if target_ask < 1:
                    if rar not in floor_cache:
                        r_res = get_rarity_floors([rar], force=True)
                        floor_cache[rar] = (r_res.get("rarities") or {}).get(rar, {}).get("floorAsk")
                    floor_p = _to_int(floor_cache.get(rar), 0)
                    if floor_p < 1:
                        raise ValueError(f"{rar} 卡当前市场无在售挂单，无法取最低价")
                    target_ask = max(1, floor_p - max(0, undercut))

                if cur_price > 0 and cur_price <= target_ask and not cancelled:
                    entry = {
                        "cardId": cid,
                        "orderId": oid,
                        "name": label,
                        "netPrice": ask_to_net_price(cur_price),
                        "listedPrice": cur_price,
                        "ok": True,
                        "error": f"当前标价 {cur_price} 已 ≤ 目标价 {target_ask}，无需降价",
                    }
                    with _LOCK:
                        _BATCH_JOB["ok_count"] += 1
                        _BATCH_JOB["done"] += 1
                        _BATCH_JOB["results"].append(entry)
                        _BATCH_JOB["updated_at"] = int(time.time())
                    break

                if not cancelled:
                    cancel_order(oid, bypass_cooldown=True)
                    cancelled = True
                    if not _sleep_interruptible(_REPRICE_STEP_SEC):
                        return

                if cid <= 0:
                    cid = _resolve_unlocked_card_id(fid, rar)
                if cid <= 0:
                    raise ValueError("已撤单，但未能自动匹配到对应卡片 ID，请在「我的背包」手动重挂")

                net_price = ask_to_net_price(target_ask)
                sell_card(cid, net_price, bypass_cooldown=True)
                entry = {
                    "cardId": cid,
                    "orderId": oid,
                    "name": label,
                    "netPrice": net_price,
                    "listedPrice": target_ask,
                    "ok": True,
                    "error": "",
                }
                with _LOCK:
                    _BATCH_JOB["ok_count"] += 1
                    _BATCH_JOB["done"] += 1
                    _BATCH_JOB["results"].append(entry)
                    _BATCH_JOB["updated_at"] = int(time.time())
                break
            except Exception as exc:  # noqa: BLE001
                err_s = str(exc)
                if _is_rate_limit_err(err_s) and attempt < len(_BATCH_RETRY_DELAYS):
                    wait_s = _BATCH_RETRY_DELAYS[attempt]
                    with _LOCK:
                        _BATCH_JOB["current"] = f"{label}（触发限流，{int(wait_s)}s 后自动重试）"
                        _BATCH_JOB["updated_at"] = int(time.time())
                    if not _sleep_interruptible(wait_s):
                        return
                    continue

                entry = {
                    "cardId": cid,
                    "orderId": oid,
                    "name": label,
                    "netPrice": ask_to_net_price(target_ask) if target_ask > 0 else 0,
                    "listedPrice": target_ask,
                    "ok": False,
                    "error": err_s,
                }
                with _LOCK:
                    _BATCH_JOB["fail_count"] += 1
                    _BATCH_JOB["done"] += 1
                    _BATCH_JOB["results"].append(entry)
                    _BATCH_JOB["updated_at"] = int(time.time())
                    low_err = err_s.lower()
                    if (
                        _is_rate_limit_err(err_s)
                        or any(k in low_err for k in ("401", "403", "502", "503", "waf", "turnstile"))
                    ):
                        _BATCH_JOB["state"] = "error"
                        _BATCH_JOB["error"] = f"已自动熔断停止：{err_s}"
                        _BATCH_JOB["current"] = ""
                        return
                break

        if idx + 1 < len(orders):
            if not _sleep_interruptible(_BATCH_DELAY_SEC):
                return

    with _LOCK:
        _BATCH_JOB["state"] = "done"
        _BATCH_JOB["current"] = ""
        _BATCH_JOB["updated_at"] = int(time.time())


def start_batch_reprice(orders: List[Dict[str, Any]], undercut: int = 0) -> Dict[str, Any]:
    """启动正在挂单卡片的一键降价任务（先撤单再按同类别最低价减 undercut 重挂）。"""
    und = max(0, _to_int(undercut, 0))
    clean: List[Dict[str, Any]] = []
    seen = set()
    for od in (orders or []):
        if not isinstance(od, dict):
            continue
        oid = _to_int(od.get("orderId"), 0)
        if oid <= 0 or oid in seen:
            continue
        seen.add(oid)
        clean.append({
            "orderId": oid,
            "cardId": _to_int(od.get("cardId"), 0),
            "filmId": str(od.get("filmId") or ""),
            "rarity": str(od.get("rarity") or "").upper(),
            "price": _to_int(od.get("price"), 0),
            "targetPrice": _to_int(od.get("targetPrice"), 0),
            "name": str(od.get("name") or od.get("filmName") or "")[:60],
        })
    if not clean:
        raise ValueError("没有可降价的有效挂单")
    if len(clean) > _BATCH_MAX_ITEMS:
        raise ValueError(f"单批最多降价 {_BATCH_MAX_ITEMS} 笔挂单，请分批操作以防触发站方频控")

    now = int(time.time())
    with _LOCK:
        if _BATCH_JOB["state"] == "running":
            raise RuntimeError("已有批量任务正在执行，请等待完成或先点停止")
        _BATCH_JOB.update({
            "state": "running",
            "job_type": "reprice",
            "total": len(clean),
            "done": 0,
            "ok_count": 0,
            "fail_count": 0,
            "current": clean[0]["name"] or f"挂单 #{clean[0]['orderId']}",
            "results": [],
            "stop_requested": False,
            "started_at": now,
            "updated_at": now,
            "error": "",
        })
    threading.Thread(
        target=_batch_reprice_worker, args=(clean, und), name="mteam-card-reprice", daemon=True
    ).start()
    desc = f"最低价 -{und} 魔力" if und > 0 else "同类别当前最低价"
    return {
        "ok": True,
        "msg": f"已启动一键降价（共 {len(clean)} 笔，按{desc}重挂）",
        "batch": get_batch_status(),
    }
