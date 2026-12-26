# -*- coding: utf-8 -*-
"""边下边播聚合路由（/api/stream/*）：聚焦未入库实时资源（下载中 + 刷流临时）、五态可播性探测与一键顺序下载。"""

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
_TS_EXTS = {".m2ts", ".mts", ".ts", ".mpg", ".mpeg"}
_RE_4K = re.compile(r"(?:2160p|4k|uhd)", re.I)
_RE_1080P = re.compile(r"1080[pi]", re.I)
_RE_720P = re.compile(r"720p", re.I)
_RE_HDR = re.compile(r"(?:hdr10\+?|hdr|dolby[\s._-]?vision|\bdv\b)", re.I)
_HEX40 = re.compile(r"^[0-9a-f]{40}$", re.I)
_NORM_RE = re.compile(r"[^0-9a-z\u3400-\u9fff]+", re.I)


def _norm_key(s: str) -> str:
    return _NORM_RE.sub("", str(s or "").lower())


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


def _qb_seq_map(srv) -> dict[str, tuple[bool, bool]]:
    """补充读取 qB 的 seq_dl / f_l_piece_prio 状态（兼容旧版 streamer 镜像未透出该字段的情况）。"""
    out: dict[str, tuple[bool, bool]] = {}
    qb = getattr(srv, "qb", None)
    if qb is None or not hasattr(qb, "call"):
        return out
    try:
        rows = qb.call("/api/v2/torrents/info?filter=downloading") or []
        if isinstance(rows, list):
            for t in rows:
                if not isinstance(t, dict):
                    continue
                h = str(t.get("hash") or "").strip().lower()
                if h:
                    out[h] = (bool(t.get("seq_dl")), bool(t.get("f_l_piece_prio")))
    except Exception:  # noqa: BLE001
        pass
    return out


def _library_index(srv, allow_adult: bool) -> tuple[dict[str, dict], dict[str, dict], list[tuple[str, dict]], int]:
    """从片库 SWR 缓存（<10ms）建立快速索引，并返回片库总片数。"""
    by_src: dict[str, dict] = {}
    by_title: dict[str, dict] = {}
    title_list: list[tuple[str, dict]] = []
    lib_fn = getattr(srv, "library_payload", None)
    if not callable(lib_fn):
        return by_src, by_title, title_list, 0
    try:
        payload = lib_fn(include_adult=allow_adult) or {}
        groups = payload.get("groups") or []
    except Exception:  # noqa: BLE001
        return by_src, by_title, title_list, 0

    for g in groups:
        if not isinstance(g, dict):
            continue
        title = str(g.get("title") or "").strip()
        poster = str(g.get("poster") or g.get("cover") or "").strip()
        info = {
            "display_title": title,
            "year": str(g.get("year") or "").strip(),
            "rating": g.get("vote"),
            "overview": str(g.get("overview") or "").strip(),
            "poster": poster,
            "tmdb_id": str(g.get("tmdb_id") or "").strip(),
            "media_kind": str(g.get("tmk") or ("tv" if g.get("kind") == "tv" else "movie")),
            "jf_id": str(g.get("jf_id") or "").strip(),
            "lib_kind": str(g.get("kind") or ""),
        }
        nt = _norm_key(title)
        if nt:
            by_title[nt] = info
            if len(nt) >= 2:
                title_list.append((nt, info))
        for ent in (g.get("items") or []):
            if not isinstance(ent, dict):
                continue
            for field in ("src", "target"):
                val = str(ent.get(field) or "").strip()
                if not val:
                    continue
                base = os.path.basename(val.replace("\\", "/").rstrip("/"))
                nb = _norm_key(base)
                if nb:
                    by_src[nb] = info
                parent = os.path.basename(os.path.dirname(val.replace("\\", "/").rstrip("/")))
                np = _norm_key(parent)
                if np and len(np) >= 4:
                    by_src.setdefault(np, info)
    title_list.sort(key=lambda x: -len(x[0]))
    return by_src, by_title, title_list, len(groups)


def _match_library(
    raw_name: str,
    clean_title: str,
    by_src: dict[str, dict],
    by_title: dict[str, dict],
    title_list: list[tuple[str, dict]],
) -> dict:
    n_raw = _norm_key(raw_name)
    if n_raw and n_raw in by_src:
        return by_src[n_raw]
    n_clean = _norm_key(clean_title)
    if n_clean:
        if n_clean in by_title:
            return by_title[n_clean]
        if n_clean in by_src:
            return by_src[n_clean]
    if n_raw:
        for nt, info in title_list:
            if len(nt) >= 3 and nt in n_raw:
                return info
            if len(nt) == 2 and any("\u4e00" <= ch <= "\u9fff" for ch in nt) and n_raw.startswith(nt):
                return info
    return {}


def _meta_from_cache(srv, raw_title: str, clean_title: str = "", is_adult: bool = False) -> dict:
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
        parsed = srv.parse_release(clean_title or raw_title) if hasattr(srv, "parse_release") else {}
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
                    "rating": match.get("vote_average") or match.get("vote"),
                    "overview": str(match.get("overview") or "").strip(),
                    "poster": str(match.get("poster") or "").strip(),
                    "tmdb_id": str(match.get("tmdb_id") or match.get("id") or ""),
                    "media_kind": match.get("kind") or "movie",
                }
    except Exception:  # noqa: BLE001
        pass
    return {}


def _is_brush_torrent(t: dict) -> bool:
    sp = str(t.get("save_path") or "").replace("\\", "/").lower()
    cat = str(t.get("category") or "").strip().lower()
    return cat == "brush" or "/brush" in sp


def classify_playable_item(raw_item: dict, *, downloading: bool = False, head_bytes: int = 0) -> dict:
    """将 streamer /api/playable 单条结果归一化为五态可播性 DTO。

    五态：
      - direct    : 🟢 可直接播放
      - transcode : 🔵 边下边转
      - waiting   : 🟡 等待首片
      - bdmv_ts   : 🟠 原盘·需下完
      - no_media  : ⚫ 无可播视频
    """
    if not isinstance(raw_item, dict):
        return {"ok": False, "status": "waiting"}

    state = str(raw_item.get("state") or "").lower()
    ext = str(raw_item.get("ext") or "").lower()
    size = int(raw_item.get("size") or 0)
    try:
        prog = float(raw_item.get("progress") or 0)
    except (TypeError, ValueError):
        prog = 0.0
    nmedia = int(raw_item.get("nmedia") or 0)
    v = str(raw_item.get("v") or "").lower()
    pix = str(raw_item.get("pix") or "").lower()
    a = str(raw_item.get("a") or "").lower()
    dur = float(raw_item.get("dur") or 0)

    is_dl = downloading or (prog < 0.999)

    if state == "none" or (nmedia == 0 and state != "ok"):
        status = "no_media"
    elif ext in _TS_EXTS and is_dl:
        status = "bdmv_ts"
    elif state == "ok":
        is_direct = (
            v == "h264"
            and "10" not in pix
            and a in ("aac", "mp3", "opus", "")
            and ext in (".mp4", ".m4v", ".webm", ".mkv")
        )
        status = "direct" if is_direct else "transcode"
    else:
        status = "waiting"

    head_sec = 0
    if head_bytes > 0 and size > 0 and dur > 0:
        head_sec = int(min(dur, (head_bytes / float(size)) * dur))

    return {
        "ok": True,
        "status": status,
        "index": raw_item.get("index"),
        "ext": ext,
        "v": v,
        "a": a,
        "h": raw_item.get("h") or 0,
        "dur": dur,
        "progress": prog,
        "nmedia": nmedia,
        "head_bytes": head_bytes,
        "head_sec": head_sec,
    }


def build_overview(srv, raw_torrents: list, raw_resumes: dict, allow_adult: bool) -> dict:
    """聚焦未入库的实时资源（正在下载 + 刷流临时），已入库资源引导前往片库，零重复、零臃肿。"""
    lmap = _ledger_map(srv)
    seq_map = _qb_seq_map(srv)
    by_src, by_title, title_list, lib_total = _library_index(srv, allow_adult=allow_adult)

    items = []
    by_hash: dict[str, dict] = {}
    counts = {"all": 0, "downloading": 0, "brush": 0, "adult": 0, "library_total": lib_total}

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

        prog = float(t.get("progress") or 0)
        is_downloading = prog < 0.9999
        is_brush = _is_brush_torrent(t)

        # ★ 核心分工：已下载完成且非刷流临时的种子，均归「片库」统一聚合管理，不再在边下边播里重复堆叠
        if not is_downloading and not is_brush:
            continue

        clean_title = str((lrec or {}).get("title") or "").strip()
        lib_hit = {} if adult else _match_library(nm, clean_title, by_src, by_title, title_list)
        meta = lib_hit if lib_hit else _meta_from_cache(srv, nm, clean_title=clean_title, is_adult=adult)
        res, hdr = _detect_badges(nm)

        if adult:
            group = "adult"
            source_label = "成人 · 下载中" if is_downloading else "成人 · 刷流临时"
        elif is_brush:
            group = "brush"
            source_label = "刷流临时 · 下载中" if is_downloading else "刷流临时 · 已下完"
        else:
            group = "downloading"
            source_label = "新片下载中"

        # 优先取 streamer 返回的 seq_dl，兼容旧版 streamer 时回落主站 qB 快照
        if "seq_dl" in t:
            seq_dl = bool(t.get("seq_dl"))
            fl_prio = bool(t.get("f_l_piece_prio"))
        else:
            seq_dl, fl_prio = seq_map.get(h, (False, False))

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
            "seq_dl": seq_dl,
            "f_l_piece_prio": fl_prio,
            "group": group,
            "source_label": source_label,
            "is_adult": adult,
            "res": res,
            "hdr": hdr,
            "poster": meta.get("poster") or "",
            "year": meta.get("year") or "",
            "rating": meta.get("rating"),
            "overview": meta.get("overview") or "",
            "tmdb_id": meta.get("tmdb_id") or "",
            "media_kind": meta.get("media_kind") or "",
            "jf_id": meta.get("jf_id") or "",
            "jav_code": meta.get("jav_code") or "",
            "play_url": f"/stream/play/{h}",
        }
        items.append(entry)
        by_hash[h] = entry
        counts["all"] += 1
        if is_downloading:
            counts["downloading"] += 1
        if is_brush:
            counts["brush"] += 1
        if adult:
            counts["adult"] += 1

    items.sort(key=lambda x: (0 if x["downloading"] else 1, -x["dlspeed"], x["display_title"].lower()))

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
            raw_res = _streamer_get_json(srv, f"/api/playable?hash={h}", cookie=cookie, timeout=10.0)
            first = raw_res[0] if isinstance(raw_res, list) and raw_res else (raw_res if isinstance(raw_res, dict) else None)
            head_bytes = 0
            if isinstance(first, dict) and first.get("state") == "ok" and float(first.get("progress") or 0) < 0.999:
                idx = first.get("index")
                if idx is not None:
                    try:
                        hd = _streamer_get_json(srv, f"/api/head?hash={h}&index={int(idx)}", cookie=cookie, timeout=3.0)
                        if isinstance(hd, dict):
                            head_bytes = int(hd.get("head") or 0)
                    except Exception:  # noqa: BLE001
                        pass
            handler._json(classify_playable_item(first or {}, head_bytes=head_bytes))
        except urllib.error.HTTPError as exc:
            handler._json({"ok": False, "error": f"HTTP {exc.code}"}, exc.code)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    return False


def handle_post(handler, path, payload, srv) -> bool:
    """处理 /api/stream/* 的 POST 请求；命中返回 True，否则 False。"""
    if path == "/api/stream/sequential":
        allow_adult = tier_guard.adult_allowed_for_handler(handler)
        h = str((payload or {}).get("hash") or "").strip().lower()
        enable = bool((payload or {}).get("enable", True))
        if not _HEX40.match(h):
            handler._json({"ok": False, "error": "hash 必须是 40 位十六进制"}, 400)
            return True
        if not allow_adult and is_adult_torrent(h, state_dir=srv.STATE_DIR):
            handler._json({"ok": False, "error": "当前处于纯净模式"}, 403)
            return True
        try:
            # 直接通过主站 qB 客户端切换顺序下载与首尾片优先（无需依赖 streamer 容器版本）
            qb = getattr(srv, "qb", None)
            if qb is None or not hasattr(qb, "call"):
                handler._json({"ok": False, "error": "qB 客户端未就绪"}, 502)
                return True
            rows = qb.call(f"/api/v2/torrents/info?hashes={h}") or []
            target = rows[0] if isinstance(rows, list) and rows else None
            if not isinstance(target, dict):
                handler._json({"ok": False, "error": "qB 中未找到该任务"}, 404)
                return True
            if bool(target.get("seq_dl")) != enable:
                qb.call("/api/v2/torrents/toggleSequentialDownload", form={"hashes": h})
            if bool(target.get("f_l_piece_prio")) != enable:
                qb.call("/api/v2/torrents/toggleFirstLastPiecePrio", form={"hashes": h})
            handler._json({
                "ok": True,
                "hash": h,
                "seq_dl": enable,
                "f_l_piece_prio": enable,
                "msg": "已开启顺序下载与首尾片优先，正在预热片头…" if enable else "已恢复随机分片下载",
            })
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": f"切换顺序下载失败：{exc}"}, 502)
        return True

    return False
