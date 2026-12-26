# -*- coding: utf-8 -*-
"""streamerlib.tier —— 边下边播容器侧 L1/L2 内容分级锁与三重成人任务判定。

与主站 `tools/tier_guard.py` 共享同一套 Cookie 签名算法（`mpj_adult_l2`）与
共享挂载目录 `/state/settings.json` + `/state/resource_ledger.db`：
  - 同主机下浏览器会自动携带主站签发的 `mpj_adult_l2` Cookie，无需二次输 PIN；
  - 即使绕过主站直连 streamer 端口（如 `:8900`）或直接访问 `/play/<hash>`、
    `/hls/<hash>`、`/s/<hash>`、`/b/<hash>`，L1 纯净模式下也会返回 403 硬拦截。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time

COOKIE_NAME = "mpj_adult_l2"
_PIN_RE = re.compile(r"^\d{6}$")

# 常见番号/成人站/国产写真套图特征兜底正则（仅在 ledger 与路径未命中时作为兜底防线）
_ADULT_NAME_RE = re.compile(
    r"(?:"
    r"(?:^|[^a-z0-9])(?:abw|abf|ssis|snis|ssni|ipx|ipzz|midv|mide|miaa|mida|pred|pppd|pppe|"
    r"jul|jux|jur|roe|meyd|venx|stars|start|sdde|sdnm|sdab|sdmu|dldss|fsdss|fpre|sone|sonn|"
    r"ebod|ebwh|hmn|cawd|kawd|kavr|wanz|adn|rbk|shkd|atid|ngod|nsfs|mond|nfdm|ure|vema|vec|"
    r"hnd|hndb|dasd|dass|cjod|cead|blk|bf|bgn|mird|mimk|mudr|mcsr|mtall|mvg|nacr|nima|"
    r"fc2[-_\s]?ppv|heyzo|carib|caribbeancom|1pondo|1pon|pacopacomama|10musume|tokyo[-_\s]?hot|"
    r"nyoshin|kin8tengoku|c0930|h0930|h4610|siro|200gana|259luxu|300maan|300mium|300ntk|"
    r"420hoi|261ara|230ore)[-_]?\d{2,6}(?:$|[^a-z0-9])"
    r"|(?:uncensored|censored|jav|avop|pornhub|onlyfans|fansly|hentai|h-anime|里番|无码|有码|流出|破解版|歩兵)"
    r"|(?:[\[\(【]\s*\d{1,5}\s*P\s*[\+&/＋]?\s*\d{1,4}\s*V\s*[\]\)】])"
    r"|(?:福利姬|私房写真|写真合集|套图合集|麻豆传媒|糖心vlog|91制片|果冻传媒|天美传媒|推特网红)"
    r"|489155\.com@|hhd800\.com@"
    r")",
    re.I,
)

_ADULT_PATH_RE = re.compile(r"(?:^|/)(?:adult|av|jav|成人)(?:/|$)", re.I)

_SETTINGS_LOCK = threading.Lock()
_SETTINGS_CACHE: dict = {"ts": 0.0, "pin": "", "pass": ""}
_SETTINGS_TTL = 3.0

_LEDGER_LOCK = threading.Lock()
_LEDGER_CACHE: dict = {"ts": 0.0, "map": {}}
_LEDGER_TTL = 10.0


def _state_dir(override: str | None = None) -> str:
    return (override or os.environ.get("STATE_DIR") or "/state").strip() or "/state"


def _load_pin_and_salt(state_dir: str | None = None) -> tuple[str, str]:
    """读取最新 ADULT_PIN 与 FINDER_PASS（优先 settings.json，回退环境变量，带 3s 缓存）。"""
    now = time.time()
    sd = _state_dir(state_dir)
    if state_dir is None:
        with _SETTINGS_LOCK:
            if now - _SETTINGS_CACHE["ts"] < _SETTINGS_TTL:
                return _SETTINGS_CACHE["pin"], _SETTINGS_CACHE["pass"]

    pin = (os.environ.get("ADULT_PIN") or "").strip()
    fpass = (os.environ.get("FINDER_PASS") or "").strip()
    spath = os.path.join(sd, "settings.json")
    try:
        if os.path.isfile(spath):
            with open(spath, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
            vals = raw.get("values") if isinstance(raw, dict) and isinstance(raw.get("values"), dict) else raw
            if isinstance(vals, dict):
                if "adult_pin" in vals:
                    pin = str(vals.get("adult_pin") or "").strip()
                if "finder_pass" in vals and vals.get("finder_pass"):
                    fpass = str(vals.get("finder_pass") or "").strip()
    except (OSError, ValueError, TypeError):
        pass

    valid_pin = pin if _PIN_RE.match(pin) else ""
    if state_dir is None:
        with _SETTINGS_LOCK:
            _SETTINGS_CACHE.update({"ts": now, "pin": valid_pin, "pass": fpass})
    return valid_pin, fpass


def verify_unlock_cookie(val: str, state_dir: str | None = None) -> bool:
    """校验 mpj_adult_l2 Cookie 是否有效；未开启 PIN 时默认放行 L2。"""
    pin, fpass = _load_pin_and_salt(state_dir)
    if not pin:
        return True
    if not val or not val.startswith("l2."):
        return False
    salt = fpass or "cinema-hub-tier-v1"
    key = hashlib.sha256(f"tier-l2|{salt}|{pin}".encode("utf-8")).digest()
    expected = "l2." + hmac.new(key, b"l2-unlocked", hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(val, expected)


def _extract_cookie(cookie_header: str) -> str:
    if not cookie_header:
        return ""
    for part in cookie_header.split(";"):
        k, _, v = part.partition("=")
        if k.strip() == COOKIE_NAME:
            return v.strip()
    return ""


def adult_allowed_for_handler(handler, state_dir: str | None = None) -> bool:
    """判断当前 HTTP 请求是否允许访问 L2 成人资源。"""
    hdrs = getattr(handler, "headers", None)
    raw_ck = hdrs.get("Cookie", "") if hdrs else ""
    return verify_unlock_cookie(_extract_cookie(raw_ck), state_dir=state_dir)


def ledger_cat_map(state_dir: str | None = None) -> dict[str, dict]:
    """从只读共享的 resource_ledger.db 读取 hash -> 分类/标题快照（10s 缓存）。"""
    now = time.time()
    sd = _state_dir(state_dir)
    if state_dir is None:
        with _LEDGER_LOCK:
            if now - _LEDGER_CACHE["ts"] < _LEDGER_TTL:
                return _LEDGER_CACHE["map"]

    out: dict[str, dict] = {}
    dbp = os.path.join(sd, "resource_ledger.db")
    if os.path.isfile(dbp):
        try:
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=3.0)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT qb_hash, title, cat_key, cat_path, media_kind, vault_path FROM resources"
                ).fetchall()
                for r in rows:
                    h = str(r["qb_hash"] or "").strip().lower()
                    if h:
                        out[h] = {
                            "title": str(r["title"] or ""),
                            "cat_key": str(r["cat_key"] or ""),
                            "cat_path": str(r["cat_path"] or ""),
                            "media_kind": str(r["media_kind"] or ""),
                            "vault_path": str(r["vault_path"] or ""),
                        }
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    if state_dir is None:
        with _LEDGER_LOCK:
            _LEDGER_CACHE.update({"ts": now, "map": out})
    return out


def is_adult_torrent(
    h: str = "",
    name: str = "",
    save_path: str = "",
    category: str = "",
    state_dir: str | None = None,
) -> bool:
    """三重判定某种子是否为成人资源（台账分类 + 路径/qB分类 + 标题番号特征）。"""
    hl = str(h or "").strip().lower()
    if hl:
        rec = ledger_cat_map(state_dir).get(hl)
        if rec:
            ck = (rec.get("cat_key") or "").lower()
            cp = (rec.get("cat_path") or "").lower()
            mk = (rec.get("media_kind") or "").lower()
            if ck == "adult" or cp.startswith("adult") or mk == "adult":
                return True
            if ck in ("movies", "tv", "anime", "music", "books"):
                # 台账明确标注为非成人影视，不误伤
                return False

    sp = str(save_path or "").replace("\\", "/")
    cat = str(category or "").strip().lower()
    if cat in ("adult", "av", "jav", "成人") or cat.startswith("adult/"):
        return True
    if sp and _ADULT_PATH_RE.search(sp):
        return True
    if name and _ADULT_NAME_RE.search(str(name)):
        return True
    return False
