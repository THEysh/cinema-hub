# -*- coding: utf-8 -*-
"""边下边播聚合路由（/api/stream/*）：融合 streamer 实时任务、续播记录、片库元数据与 L1/L2 分级隔离。"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

import tier_guard
from streamerlib.tier import is_adult_torrent

_MEDIA_EXTS = {
    ".mp4", ".mkv", ".mov", ".m4v", ".webm", ".ts", ".m2ts", ".mts",
    ".avi", ".wmv", ".flv", ".rmvb", ".rm", ".mpg", ".mpeg",
}
_RE_4K = re.compile(r"(?:2160p|4k|uhd)", re.I)
_RE_1080P = re.compile(r"1080[pi]", re.I)
_RE_720P = re.compile(r"720p", re.I)
_RE_HDR = re.compile(r"(?:hdr10\+?|hdr|dolby[\s._-]?vision|\bdv\b)", re.I)
_HEX40 = re.compile(r"^[0-9a-f]{40}$", re.I)


def _streamer_get_json(srv, path: str, cookie: str = "", timeout: float = 8.0):
    base = (getattr(srv, "STREAM_INTERNAL", "") or "http://streamer:8900").rstrip("/")
    url = base + path
    headers = {}
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw or "null")


def _detect_badges(name: str) -> tuple[str, bool]:
    s = str(name or "")
    res = ""
    if _RE_4K.search(s):
        res = "4K"
    elif _RE_1080P.search(s):
        res = "1080P"
    elif _RE_720P.search(s):
        res = "720P"
    hdr = bool(_RE_HDR.search(s))
    return res, hdr


def _ledger_map(srv) -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        ledger = getattr(srv, "resource_ledger", None)
        if ledger is not None and hasattr(ledger, "list_resources"):
            rows = ledger.list_resources(state_dir=srv.STATE_DIR) or []
            for r in rows:
                if not isinstance(r, dict):
                    continue
                h = str(r.get("qb_hash") or "").strip().lower()
                if h:
                    out[h] = r
    except Exception:  # noqa: BLE001
        pass
    return out


def _meta_from_cache(srv, raw_title: str, clean_title: str = "", is_adult: bool = False) -> dict:
    """零网络阻塞地从本地 _META_CACHE / jav_meta 缓存提取封面、中文片名、年份、评分与简介。"""
    if is_adult:
        try:
            jm = getattr(srv, "jav_meta", None)
            if jm is not None:
                code = jm.extract_code(raw_title) or jm.extract_code(clean_title)
                if code:
                    info = {"jav_code": code, "poster": "/api/jav/poster?code=" + urllib.parse.quote(code)}
                    cached = jm.get_cached(code) if hasattr(jm, "get_cached") else None
                    if isinstance(cached, dict) and cached.get("title"):
                        info["display_title"] = cached.get("title") or code
                        info["year"] = (cached.get("date") or "")[:4]
                        acts = cached.get("actresses") or []
                        if acts:
                            info["overview"] = "出演：" + " / ".join(acts[:5])
                    else:
                        info["display_title"] = code
                    return info
        except Exception:  # noqa: BLE001
            pass
        return {}

    try:
        parsed = srv.organizer.parse_title(clean_title or raw_title) if hasattr(srv, "organizer") else {}
        pt = (parsed.get("title") or clean_title or "").strip()
        py = str(parsed.get("year") or "").strip()
        if pt and hasattr(srv, "_meta_key") and hasattr(srv, "_meta_cached"):
            c = srv._meta_cached(srv._meta_key(pt, py)) or (
                srv._meta_cached(srv._meta_key(pt, "")) if py else None
            )
            match = (c or {}).get("match") if isinstance(c, dict) else None
            if isinstance(match, dict):
                return {
                    "display_title": match.get("zh") or match.get("en") or pt,
                    "year": str(match.get("year") or py),
                    "rating": match.get("rating"),
                    "overview": str(match.get("overview") or "").strip(),
                    "poster": str(match.get("poster") or "").strip(),
                    "tmdb_id": match.get("id"),
                    "media_kind": match.get("kind") or "",
                }
    except Exception:  # noqa: BLE001
        pass
    return {}


def _classify_item(t: dict, ledger_rec: dict | None, adult: bool) -> tuple[str, str]:
    """返回 (group, source_label)：group ∈ ('adult', 'brush', 'library', 'downloading')。"""
    if adult:
        return "adult", "成人区"
    sp = str(t.get("save_path") or "").replace("\\", "/").lower()
    cat = str(t.get("category") or "").strip().lower()
    if cat == "brush" or "/brush" in sp:
        return "brush", "刷流临时"
    if ledger_rec:
        ck = str(ledger_rec.get("cat_key") or "").lower()
        lbl_map = {"movies": "电影 · 已入库", "tv": "剧集 · 已入库", "anime": "动漫 · 已入库", "music": "音乐 · 已入库"}
        return "library", lbl_map.get(ck, "影视 · 已入库")
    if "/.seed_vault/" in sp:
        return "library", "保种入库"
    if float(t.get("progress") or 0) < 0.9999:
        return "downloading", "下载中"
    return "library", "已完成"


def build_overview(srv, raw_torrents: list, raw_resumes: dict, allow_adult: bool) -> dict:
    """将 streamer 原始任务 + 续播记录 + 台账/元数据缓存聚合为统一前端 DTO。"""
    lmap = _ledger_map(srv)
    items = []
    by_hash: dict[str, dict] = {}
    counts = {"all": 0, "downloading": 0, "library": 0, "brush": 0, "adult": 0}

    for t in raw_torrents or []:
        if not isinstance(t, dict):
            continue
        h = str(t.get("hash") or "").strip().lower()
        if not h:
            continue
        nm = str(t.get("name") or "").strip()
        sp = str(t.get("save_path") or "")
        cat = str(t.get("category") or "")
        lrec = lmap.get(h)

        adult = bool(t.get("is_adult")) or is_adult_torrent(
            h, name=nm, save_path=sp, category=cat, state_dir=srv.STATE_DIR
        )
        if adult and not allow_adult:
            continue

        group, source_label = _classify_item(t, lrec, adult)
        clean_title = str((lrec or {}).get("title") or "").strip()
        meta = _meta_from_cache(srv, nm, clean_title=clean_title, is_adult=adult)
        res, hdr = _detect_badges(nm)

        prog = float(t.get("progress") or 0)
        is_downloading = prog < 0.9999
        display_title = meta.get("display_title") or clean_title or nm

        entry = {
            "hash": h,
            "name": nm,
            "display_title": display_title,
            "progress": prog,
            "downloading": is_downloading,
            "state": str(t.get("state") or ""),
            "size": int(t.get("size") or 0),
            "dlspeed": int(t.get("dlspeed") or 0),
            "eta": int(t.get("eta") or 0),
            "group": group,
            "source_label": source_label,
            "is_adult": adult,
            "res": res,
            "hdr": hdr,
            "poster": meta.get("poster") or "",
            "year": meta.get("year") or "",
            "rating": meta.get("rating"),
            "overview": meta.get("overview") or "",
            "jav_code": meta.get("jav_code") or "",
            "play_url": f"/stream/play/{h}",
        }
        items.append(entry)
        by_hash[h] = entry
        counts["all"] += 1
        if is_downloading:
            counts["downloading"] += 1
        if group in counts:
            counts[group] += 1

    # 下载中优先，其次按标题排序
    items.sort(key=lambda x: (0 if x["downloading"] else 1, -x["dlspeed"], x["display_title"].lower()))

    # 构造「继续观看」列表（过滤掉已看完 >95% 或不足 5 秒的记录）
    resumes = []
    if isinstance(raw_resumes, dict):
        for k, rec in raw_resumes.items():
            if not isinstance(rec, dict) or ":" not in str(k):
                continue
            hp, _, ip = str(k).partition(":")
            hl = hp.strip().lower()
            item = by_hash.get(hl)
            if not item:
                continue
            try:
                idx = int(ip)
                t_pos = float(rec.get("t") or 0)
                dur = float(rec.get("dur") or 0)
                ts = float(rec.get("ts") or 0)
            except (TypeError, ValueError):
                continue
            if t_pos < 5:
                continue
            pct = (t_pos / dur) if dur > 0 else 0.0
            if pct >= 0.96:
                continue
            resumes.append({
                "hash": hl,
                "index": idx,
                "display_title": item["display_title"],
                "poster": item["poster"],
                "res": item["res"],
                "source_label": item["source_label"],
                "t": t_pos,
                "dur": dur,
                "pct": round(pct * 100, 1),
                "ts": ts,
                "play_url": f"/stream/play/{hl}/{idx}",
            })
        resumes.sort(key=lambda x: -x["ts"])

    return {
        "ok": True,
        "adult_allowed": allow_adult,
        "counts": counts,
        "items": items,
        "resumes": resumes[:10],
    }


def handle_get(handler, path, qs, srv) -> bool:
    """处理 /api/stream/* 的 GET 请求；命中返回 True，否则 False。"""
    if path == "/api/stream/overview":
        allow_adult = tier_guard.adult_allowed_for_handler(handler)
        cookie = handler.headers.get("Cookie", "") if getattr(handler, "headers", None) else ""
        try:
            raw_list = _streamer_get_json(srv, "/api/list", cookie=cookie, timeout=8.0) or []
            try:
                raw_resumes = _streamer_get_json(srv, "/api/resumes", cookie=cookie, timeout=5.0) or {}
            except Exception:  # noqa: BLE001
                raw_resumes = {}
            handler._json(build_overview(srv, raw_list, raw_resumes, allow_adult))
        except urllib.error.URLError as exc:
            handler._json({"ok": False, "error": f"边下边播服务未就绪（{exc.reason}）"}, 502)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/stream/files":
        allow_adult = tier_guard.adult_allowed_for_handler(handler)
        h = (qs.get("hash") or [""])[0].strip().lower()
        if not _HEX40.match(h):
            handler._json({"ok": False, "error": "hash 必须是 40 位十六进制"}, 400)
            return True
        if not allow_adult and is_adult_torrent(h, state_dir=srv.STATE_DIR):
            handler._json({"ok": False, "error": "当前处于纯净模式，无法访问成人资源"}, 403)
            return True
        cookie = handler.headers.get("Cookie", "") if getattr(handler, "headers", None) else ""
        try:
            raw_files = _streamer_get_json(srv, f"/api/files?hash={h}", cookie=cookie, timeout=8.0) or []
            try:
                raw_resumes = _streamer_get_json(srv, "/api/resumes", cookie=cookie, timeout=4.0) or {}
            except Exception:  # noqa: BLE001
                raw_resumes = {}
            media = []
            for f in raw_files:
                if not isinstance(f, dict):
                    continue
                nm = str(f.get("name") or "")
                ext = os.path.splitext(nm)[1].lower()
                sz = int(f.get("size") or 0)
                if ext not in _MEDIA_EXTS or sz <= 0:
                    continue
                idx = int(f.get("index") or 0)
                prog = float(f.get("progress") or 0)
                rec = raw_resumes.get(f"{h}:{idx}") if isinstance(raw_resumes, dict) else None
                media.append({
                    "index": idx,
                    "name": nm.split("/")[-1],
                    "full_name": nm,
                    "size": sz,
                    "progress": prog,
                    "ready": prog >= 0.01,
                    "resume_t": float((rec or {}).get("t") or 0),
                    "resume_dur": float((rec or {}).get("dur") or 0),
                    "play_url": f"/stream/play/{h}/{idx}",
                })
            media.sort(key=lambda x: x["full_name"])
            handler._json({"ok": True, "hash": h, "total_files": len(raw_files), "files": media})
        except urllib.error.HTTPError as exc:
            handler._json({"ok": False, "error": f"上游返回 HTTP {exc.code}"}, exc.code)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/stream/playable":
        allow_adult = tier_guard.adult_allowed_for_handler(handler)
        h = (qs.get("hash") or [""])[0].strip().lower()
        if not _HEX40.match(h):
            handler._json({"ok": False, "error": "hash 必须是 40 位十六进制"}, 400)
            return True
        if not allow_adult and is_adult_torrent(h, state_dir=srv.STATE_DIR):
            handler._json({"ok": False, "error": "当前处于纯净模式"}, 403)
            return True
        cookie = handler.headers.get("Cookie", "") if getattr(handler, "headers", None) else ""
        try:
            res = _streamer_get_json(srv, f"/api/playable?hash={h}", cookie=cookie, timeout=10.0)
            handler._json(res if isinstance(res, dict) else {"ok": False})
        except urllib.error.HTTPError as exc:
            handler._json({"ok": False, "error": f"HTTP {exc.code}"}, exc.code)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    return False
