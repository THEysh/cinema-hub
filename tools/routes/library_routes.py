# -*- coding: utf-8 -*-
"""片库与媒体服务器（/api/library/*、/api/jf/*、/jf、/api/owned/map、/api/media/play-ticket）路由处理器。"""

from __future__ import annotations

import http.client
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import media_server as _ms
import tier_guard


def handle_get(handler, path, qs, srv) -> bool:
    """处理片库与媒体服务器相关的 GET 请求；命中返回 True，否则 False。"""
    if path == "/api/jf/sync":
        # 只读：查后台同步的进度。触发在 POST（见 handle_post 同名分支）。
        src = (qs.get("src", [""])[0] or "").strip()
        if not src:
            handler._json({"ok": False, "error": "缺少 src"}, 400)
            return True
        rec = srv.organizer.get_entry(src) or {}
        target = rec.get("target") or ""
        if not target:
            handler._json({"ok": False, "error": "这条记录没有入库路径（还没入库？）"}, 404)
            return True
        st = srv.organizer.jf_sync_status(target)
        st["target"] = target
        handler._json(st)
        return True

    if path == "/jf":
        # 入库页 / 成人浏览「▶」的统一出口：302 直达 Jellyfin / Emby 的影片/视频详情页。
        jf_direct_id = (qs.get("id") or [""])[0].strip()
        t = (qs.get("t") or [""])[0].strip()
        y = (qs.get("y") or [""])[0].strip()
        tmdb = (qs.get("tmdb") or [""])[0].strip()
        kind = (qs.get("kind") or [""])[0].strip()
        mpath = (qs.get("path") or [""])[0].strip()

        raw_host = (handler.headers.get("Host") or "").strip()
        scope = srv.client_scope(handler)
        base_root = (srv.JELLYFIN_PUBLIC_URL or "").strip().rstrip("/")
        if not base_root and scope == "wan":
            proto = srv._forwarded_proto(handler)
            base_root = (srv.public_from_host(raw_host, proto) or "").rstrip("/")
        if not base_root:
            host = raw_host
            if ":" in raw_host and not raw_host.startswith("["):
                hh, _, pp = raw_host.partition(":")
                host = hh if pp.isdigit() else ""
            if not re.match(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,62})$", host or ""):
                host = "127.0.0.1"
            base_root = "http://%s:%s" % (host, srv.HOST_PORT_JELLYFIN)

        _mc = srv._media_client()
        sid = srv.jf_server_id()
        iid = jf_direct_id if _ms.is_valid_item_id(jf_direct_id) else ""
        if not iid:
            iid = srv.jf_find_item_smart(title=t, year=y, tmdb_id=tmdb, kind=kind, media_path=mpath)
        if not iid and t:
            try:
                guess = (srv.parse_release(t).get("title") or "").strip()
            except Exception:  # noqa: BLE001
                guess = ""
            if guess and guess != t:
                iid = srv.jf_find_item(guess, y)
                if iid:
                    t = guess
        if iid:
            url = _mc.web_item_url(base_root, iid, sid)
        elif t:
            url = _mc.web_search_url(base_root, t, sid)
        else:
            url = _mc.web_home_url(base_root)
        handler.send_response(302)
        handler.send_header("Location", url)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return True

    if path == "/api/library":
        # 入库页：记录聚成卡片（见 library_payload）。
        # adult=0 或 L1 纯净模式时不发成人条目 —— 「隐藏成人」是数据层隐藏，不是 CSS。
        try:
            adult = (qs.get("adult") or ["1"])[0] not in ("0", "false", "no")
            adult = adult and tier_guard.adult_allowed_for_handler(handler)
            handler._json(srv.library_payload(include_adult=adult))
        except Exception as exc:  # noqa: BLE001
            handler._json(
                {
                    "ok": False,
                    "groups": [],
                    "total": 0,
                    "records": 0,
                    "error": f"{type(exc).__name__}: {exc}",
                },
                500,
            )
        return True

    if path.startswith("/api/jf/sub/"):
        # 外挂字幕短时直链：供 Infuse / VLC / VidHub / SenPlayer 通过 sub= 参数加载最新外挂字幕。
        pt = (qs.get("pt") or [""])[0].strip()
        sub_path = ""
        now = time.time()
        with srv._PLAY_TICKET_LOCK:
            rec = srv._PLAY_TICKETS.get(pt)
            if rec and rec[0] == "sub" and rec[2] > now:
                sub_path = rec[1]
        if not sub_path or not os.path.isfile(sub_path):
            handler._send(404, "找不到字幕文件", "text/plain; charset=utf-8", cache="no-store")
            return True
        ext_l = os.path.splitext(sub_path)[1].lower()
        ct = {
            ".srt": "application/x-subrip; charset=utf-8",
            ".ass": "text/x-ssa; charset=utf-8",
            ".ssa": "text/x-ssa; charset=utf-8",
            ".vtt": "text/vtt; charset=utf-8",
        }.get(ext_l, "text/plain; charset=utf-8")
        try:
            with open(sub_path, "rb") as fh:
                data = fh.read()
        except OSError:
            handler._send(404, "读取字幕失败", "text/plain; charset=utf-8", cache="no-store")
            return True
        handler.send_response(200)
        handler.send_header("Content-Type", ct)
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Cache-Control", "private, no-store")
        handler.end_headers()
        if not getattr(handler, "_head", False):
            try:
                handler.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
        return True

    if path == "/api/jf/stream" or path.startswith("/api/jf/stream/"):
        # 原画直连流代理：供外部播放器通过短时票据直拉原画，完整透传 Range / 206。
        jid = (qs.get("id") or [""])[0].strip()
        url_fname = ""
        if path.startswith("/api/jf/stream/"):
            rest_parts = path[len("/api/jf/stream/"):].strip("/").split("/", 1)
            if not jid and rest_parts:
                jid = rest_parts[0].strip()
            if len(rest_parts) > 1:
                url_fname = urllib.parse.unquote(rest_parts[1]).strip()
        if not _ms.is_valid_item_id(jid) or not srv.organizer.JF_KEY:
            handler._send(404, "找不到视频", "text/plain; charset=utf-8", cache="no-store")
            return True
        quality = (qs.get("q") or [""])[0].strip().lower()
        is_transcode = quality in _ms.STREAM_QUALITY_PROFILES
        _mc = srv._media_client()
        u = urllib.parse.urlparse(srv.organizer.JF_URL)
        jhost = u.hostname or "jellyfin"
        jport = u.port or (443 if u.scheme == "https" else 8096)
        method = "HEAD" if getattr(handler, "_head", False) else "GET"
        hdrs = _mc.auth_headers()
        if not is_transcode:
            for k in ("Range", "If-Range", "If-None-Match", "If-Modified-Since"):
                v = handler.headers.get(k)
                if v:
                    hdrs[k] = v
        try:
            handler.connection.settimeout(srv.STREAM_PROXY_TIMEOUT)
        except OSError:
            pass
        conn = (
            http.client.HTTPSConnection(jhost, jport, timeout=srv.STREAM_PROXY_TIMEOUT)
            if u.scheme == "https"
            else http.client.HTTPConnection(jhost, jport, timeout=srv.STREAM_PROXY_TIMEOUT)
        )
        headers_sent = False
        try:
            conn.request(method, _mc.stream_path(jid, quality=quality), headers=hdrs)
            r = conn.getresponse()
            handler.send_response(r.status, r.reason)
            ct = (r.getheader("Content-Type") or "").strip()
            if (not ct or ct.lower() == "application/octet-stream") and is_transcode:
                ct = "video/mp4"
            elif (not ct or ct.lower() == "application/octet-stream") and url_fname:
                ext_l = os.path.splitext(url_fname)[1].lower()
                ct = {
                    ".mkv": "video/x-matroska",
                    ".mp4": "video/mp4",
                    ".m4v": "video/mp4",
                    ".mov": "video/quicktime",
                    ".webm": "video/webm",
                    ".ts": "video/mp2t",
                    ".m2ts": "video/mp2t",
                    ".avi": "video/x-msvideo",
                    ".wmv": "video/x-ms-wmv",
                }.get(ext_l, ct or "application/octet-stream")
            if ct:
                handler.send_header("Content-Type", ct)
            has_accept_ranges = False
            for hname in (
                "Content-Length",
                "Content-Range",
                "Accept-Ranges",
                "Content-Disposition",
                "ETag",
                "Last-Modified",
            ):
                hv = r.getheader(hname)
                if hv:
                    if hname == "Accept-Ranges":
                        has_accept_ranges = True
                    handler.send_header(hname, hv)
            if not has_accept_ranges:
                handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Cache-Control", "private, no-store")
            handler.send_header("Connection", "close")
            handler.end_headers()
            headers_sent = True
            if method != "HEAD":
                while True:
                    chunk = r.read(srv.STREAM_PROXY_CHUNK)
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            handler.close_connection = True
        except Exception as exc:  # noqa: BLE001
            if not headers_sent:
                handler._send(
                    502,
                    f"Jellyfin 流媒体代理失败：{type(exc).__name__}",
                    "text/plain; charset=utf-8",
                    cache="no-store",
                )
            else:
                handler.close_connection = True
        finally:
            try:
                conn.close()
            except Exception:
                pass
        return True

    if path == "/api/jf/poster":
        # 兜底海报：对 Jellyfin / Emby 中没有 TMDB ID 的电影/剧集，直接代理媒体服务器自身主海报
        jid = (qs.get("id") or [""])[0].strip()
        if not _ms.is_valid_item_id(jid) or not srv.organizer.JF_KEY:
            handler._send(404, "没有海报", "text/plain; charset=utf-8", cache="no-store")
            return True
        try:
            _mc = srv._media_client()
            req = urllib.request.Request(
                _mc.poster_url(jid, width=400, quality=88),
                headers=_mc.auth_headers(),
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                data = r.read()
                ct = r.headers.get("Content-Type") or "image/jpeg"
            handler._send(200, data, ct, cache="public, max-age=86400")
        except Exception:  # noqa: BLE001
            handler._send(404, "没取到图", "text/plain; charset=utf-8", cache="no-store")
        return True

    if path == "/api/library/poster":
        # 卡片海报：按 tmdb_id 现查海报路径，再走 /api/poster 那套转发 + 落盘缓存；无图回落 Jellyfin 海报
        k = (qs.get("k") or [""])[0]
        tid = (qs.get("id") or [""])[0]
        s = (qs.get("s") or ["w342"])[0]
        jf_fb = (qs.get("jf_id") or [""])[0].strip()
        if k not in ("movie", "tv") or not tid.isdigit():
            handler._send(400, "参数不对", "text/plain; charset=utf-8")
            return True
        if s not in ("w185", "w342", "w500", "w780"):
            s = "w342"

        def _try_jf_fallback():
            if not (jf_fb and srv.organizer.JF_URL and srv.organizer.JF_KEY):
                return False
            try:
                _mc = srv._media_client()
                jreq = urllib.request.Request(
                    _mc.poster_url(jf_fb, width=420, quality=88),
                    headers=_mc.auth_headers(),
                )
                with urllib.request.urlopen(jreq, timeout=5) as jr:
                    jdata = jr.read()
                    jct = jr.headers.get("Content-Type") or "image/jpeg"
                if jdata:
                    handler._send(200, jdata, jct, cache="public, max-age=3600")
                    return True
            except Exception:  # noqa: BLE001
                return False
            return False

        try:
            p = srv.lib_poster_path(k, tid)
            if not p:
                if _try_jf_fallback():
                    return True
                handler._send(404, "没有海报", "text/plain; charset=utf-8", cache="no-store")
                return True
            data, _, ctype, ok = srv.poster_proxy(f"https://image.tmdb.org/t/p/{s}{p}")
            cache = "public, max-age=604800, immutable" if ok else "no-store"
            if not ok:
                if _try_jf_fallback():
                    return True
                handler._send(404, "没取到图", "text/plain; charset=utf-8", cache=cache)
                return True
            handler._send(200, data, ctype, cache=cache)
        except Exception as exc:  # noqa: BLE001
            if _try_jf_fallback():
                return True
            handler._send(500, f"{type(exc).__name__}: {exc}", "text/plain; charset=utf-8")
        return True

    if path == "/api/owned/map":
        seeding = []
        try:
            ledger = srv.resource_ledger.get_default_ledger()
            for it in (ledger.list_resources(status="all", include_ignored=True).get("items") or []):
                if int(it.get("qb_exists") or 0) == 1 and float(it.get("qb_progress") or 0.0) >= 0.9999:
                    seeding.append({
                        "hash": str(it.get("info_hash") or "").strip().lower(),
                        "name": str(it.get("name") or ""),
                        "display_name": str(it.get("display_name") or ""),
                        "size_bytes": int(it.get("total_size") or 0),
                        "state": str(it.get("qb_state") or "uploading"),
                    })
        except Exception:
            pass
        handler._json({"ok": True, "map": srv._torrent_map_load(), "seeding": seeding})
        return True

    if path == "/api/library/detail":
        # 入库弹层里那一小段简介/评分/风格（按 tmdb_id 直查，不走片名搜索）
        k = (qs.get("k") or [""])[0]
        tid = (qs.get("id") or [""])[0]
        if k not in ("movie", "tv") or not tid.isdigit():
            handler._json({"error": "参数不对"}, 400)
            return True
        try:
            handler._json(srv.lib_detail(k, tid) or {})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    return False


def handle_post(handler, parsed, payload, srv) -> bool:
    """处理片库与媒体服务器相关的 POST 请求；命中返回 True，否则 False。"""
    path = parsed.path

    if path == "/api/library/subtitle":
        try:
            src = (payload.get("src") or "").strip()
            action = (payload.get("action") or "status").strip()
            if not src:
                handler._json({"ok": False, "error": "缺少 src"}, 200)
                return True
            if action not in ("status", "search", "refresh", "files", "candidates", "download"):
                handler._json({"ok": False, "error": "未知 action"}, 200)
                return True
            import subtitle_fetch as _sf

            rec = None
            for r in (srv.organizer.snapshot(limit=srv._LIB_MAX_ROWS, slim=False).get("recent") or []):
                if r.get("src") == src:
                    rec = r
                    break
            if not rec:
                handler._json({"ok": False, "error": "找不到该条目的入库记录"}, 200)
                return True
            files = srv._record_video_files(rec)
            if action == "status":
                handler._json(srv._subtitle_status(files, nocache=bool(payload.get("nocache")), rec=rec))
                return True
            if action == "refresh":
                handler._json(srv._subtitle_refresh(files))
                return True
            if action == "files":
                flist = []
                for fp in files:
                    p = Path(fp)
                    m_se = re.search(r"S(\d{1,2})E(\d{1,3})", p.stem, re.I)
                    ep_lbl = f"S{int(m_se.group(1)):02d}E{int(m_se.group(2)):02d}" if m_se else ""
                    sc = bool(_sf.sidecar_zh(p, is_bdmv=(p / "BDMV").is_dir()))
                    flist.append({"path": fp, "name": p.name, "ep": ep_lbl, "has_sidecar": sc})
                handler._json({"ok": True, "files": flist})
                return True
            if action == "candidates":
                target_file = str(payload.get("file") or (files[0] if files else "")).strip()
                if not target_file or target_file not in files:
                    handler._json({"ok": False, "error": "无效的视频文件路径"}, 200)
                    return True
                q_custom = str(payload.get("query") or "").strip()
                res = _sf.search_candidates(
                    target_file,
                    query=q_custom,
                    jf_base=srv.organizer.JF_URL,
                    jf_token=srv.organizer.JF_KEY,
                    force=bool(payload.get("force")),
                )
                handler._json(res)
                return True
            if action == "download":
                target_file = str(payload.get("file") or (files[0] if files else "")).strip()
                fid = payload.get("file_id")
                dl_url = str(payload.get("url") or "").strip()
                ext = str(payload.get("ext") or "srt").strip()
                lang = str(payload.get("lang") or "zh").strip()
                if not target_file or target_file not in files or (not fid and not dl_url):
                    handler._json({"ok": False, "error": "缺少目标文件或字幕下载参数"}, 200)
                    return True
                res = _sf.download_candidate(
                    target_file,
                    file_id=int(fid) if fid else None,
                    lang=lang,
                    url=dl_url,
                    ext=ext,
                )
                if res.get("ok"):
                    srv._sub_jf_cache_clear()
                    threading.Thread(
                        target=lambda: srv.organizer.notify_jellyfin(force=True),
                        daemon=True,
                    ).start()
                handler._json(res)
                return True
            if not files:
                handler._json({"ok": False, "error": "该条目没有可处理的视频文件"}, 200)
                return True
            if payload.get("async"):
                job = srv._job_start(
                    "subtitle",
                    "搜索字幕",
                    lambda jid: srv._subtitle_search_job(srv._JobResponder(jid), files),
                )
                handler._json({"ok": True, "async": True, "job": job})
                return True
            srv._subtitle_search_job(handler, files)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/library/scrub-files":
        try:
            if payload.get("async"):
                job = srv._job_start(
                    "scrub-files",
                    "清理记录里的非库内行",
                    lambda jid: handler._scrub_files_route(srv._JobResponder(jid), payload),
                )
                handler._json({"ok": True, "async": True, "job": job})
                return True
            handler._json(handler._scrub_files_route(handler, payload))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/library/dedupe-files":
        try:
            _apply2 = bool(payload.get("apply"))
            _r2 = srv.organizer.dedupe_all_files(dry_run=not _apply2)
            _r2["ok"] = True
            _r2["applied"] = _apply2
            handler._json(_r2)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/library/match":
        src = (payload.get("src") or "").strip()
        tid = str(payload.get("tmdb_id") or "").strip()
        kind = (payload.get("kind") or "").strip()
        if not src or not tid:
            handler._json({"ok": False, "error": "缺少 src 或 tmdb_id"}, 400)
            return True
        try:
            res = srv.organizer.manual_match(src, tid, kind)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        print(
            f"[find-helper] 手动识别 {src} → tmdb:{tid}："
            + (
                f"{res.get('old_target') or '(无)'} → {res.get('new_target')}"
                if res.get("ok")
                else f"失败（{res.get('error')}）"
            )
        )
        if res.get("ok"):
            srv.jf_forget()
            jf = res.get("jellyfin") or {}
            if jf:
                print(
                    "[find-helper]   Jellyfin "
                    + (
                        "已跟上（tmdb %s）" % jf.get("tmdb_id")
                        if jf.get("synced")
                        else "还没跟上（%s）"
                        % (
                            "扫描未完成"
                            if not jf.get("found")
                            else "条目在但 id 仍是 %s" % (jf.get("tmdb_id") or "空")
                        )
                    )
                )
        handler._json(res, 200 if res.get("ok") else 422)
        return True

    if path == "/api/jf/sync":
        q = dict(urllib.parse.parse_qsl(parsed.query or ""))
        src = (payload.get("src") or q.get("src") or "").strip()
        if not src:
            handler._json({"ok": False, "error": "缺少 src"}, 400)
            return True
        rec = srv.organizer.get_entry(src) or {}
        target = rec.get("target") or ""
        if not target:
            handler._json({"ok": False, "error": "这条记录没有入库路径（还没入库？）"}, 404)
            return True
        if q.get("status") in ("1", "true"):
            st = srv.organizer.jf_sync_status(target)
            st["target"] = target
            handler._json(st)
            return True
        try:
            if str(payload.get("sync") or q.get("sync") or "") in ("1", "true"):
                res = srv.organizer.jf_sync_meta(target, rec.get("meta") or {})
                print(
                    f"[find-helper] 同步 Jellyfin {src}："
                    + (
                        f"已一致（tmdb {res.get('tmdb_id')}）"
                        if res.get("synced")
                        else f"未跟上（found={res.get('found')}，id={res.get('tmdb_id') or '空'}）"
                    )
                )
            else:
                res = srv.organizer.jf_sync_meta_async(target, rec.get("meta") or {})
                print(f"[find-helper] 同步 Jellyfin {src}：已排队（后台核对）")
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 502)
            return True
        res["target"] = target
        handler._json(res, 200 if res.get("ok") else 502)
        return True

    if path == "/api/jf/purge":
        prev = srv.organizer.jf_ghost_preview(fresh=True)
        if not prev.get("ok"):
            handler._json({"ok": False, "error": prev.get("error") or "读不到 Jellyfin"}, 503)
            return True
        want = int(prev.get("total") or 0)
        if not want:
            handler._json({"ok": True, "deleted": 0, "total": 0, "msg": "Jellyfin 里没有幽灵条目"})
            return True
        confirm = payload.get("confirm")
        try:
            confirm = int(confirm) if confirm not in (None, "") else None
        except (TypeError, ValueError):
            handler._json({"ok": False, "error": "confirm 必须是数字", "total": want}, 400)
            return True
        if confirm != want:
            handler._json(
                {
                    "ok": False,
                    "total": want,
                    "error": f"待清理的数量变了（现在 {want} 个），再点一次看最新的",
                },
                409,
            )
            return True
        res = srv.organizer.jf_purge_missing()
        if res.get("aborted"):
            handler._json({"ok": False, "error": res.get("error") or "已放弃"}, 409)
            return True
        done, bad = len(res.get("deleted") or []), len(res.get("failed") or [])
        print(f"[find-helper] 清理 Jellyfin 幽灵条目 {done} 个" + (f"，{bad} 个失败" if bad else ""))
        handler._json(
            {
                "ok": True,
                "deleted": done,
                "failed": bad,
                "total": want,
                "msg": f"已清理 {done} 个幽灵条目" + (f"，{bad} 个失败" if bad else ""),
            }
        )
        return True

    if path == "/api/media/play-ticket":
        kind = str(payload.get("kind") or "").strip().lower()
        if kind == "adult":
            if not tier_guard.adult_allowed_for_handler(handler):
                handler._json({"ok": False, "error": "当前处于纯净模式"}, 403)
                return True
            rel = str(payload.get("rel") or "").strip()
            fpath = srv._adult_resolve_file(rel)
            if not rel or not fpath:
                handler._json({"ok": False, "error": "视频文件不存在"}, 404)
                return True
            tok = srv._issue_play_ticket("adult", rel)
            ext = os.path.splitext(fpath)[1].lower() or ".mp4"
            safe_fn = urllib.parse.quote(f"video{ext}", safe=".")
            url = "/api/adult/file/%s?rel=%s&pt=%s" % (safe_fn, urllib.parse.quote(rel, safe="/"), tok)
            resp = {"ok": True, "ticket": tok, "url": url}
            sub_p = srv._find_sidecar_sub_for_video(fpath)
            if sub_p:
                sub_ext = os.path.splitext(sub_p)[1].lower() or ".srt"
                sub_tok = srv._issue_play_ticket("sub", sub_p)
                resp["sub_url"] = "/api/jf/sub/adult/sub%s?pt=%s" % (sub_ext, sub_tok)
            handler._json(resp)
            return True
        if kind == "jf":
            jid = str(payload.get("id") or "").strip()
            if not _ms.is_valid_item_id(jid):
                handler._json({"ok": False, "error": "无效的媒体服务器条目 ID"}, 400)
                return True
            season_arg = payload.get("season")
            episode_arg = payload.get("episode")
            if season_arg is not None and episode_arg is not None:
                try:
                    s_want = int(season_arg)
                    e_want = int(episode_arg)
                except (TypeError, ValueError):
                    handler._json({"ok": False, "error": "无效的季/集号"}, 400)
                    return True
                resolved_ep = ""
                try:
                    for it in (srv._jf_library_snapshot() or []):
                        if str(it.get("jf_id") or "") == jid:
                            for s_obj in (it.get("seasons") or []):
                                if int(s_obj.get("season", -1)) == s_want:
                                    resolved_ep = str((s_obj.get("ep_ids") or {}).get(str(e_want)) or "")
                                    break
                            break
                except Exception:  # noqa: BLE001
                    pass
                if not resolved_ep:
                    try:
                        eqs = urllib.parse.urlencode({
                            "Season": str(s_want),
                            "Fields": "Path,ParentIndexNumber,IndexNumber",
                        })
                        ed = srv._jf_api_get(f"/Shows/{urllib.parse.quote(jid)}/Episodes?{eqs}", timeout=6)
                        for ep in (ed or {}).get("Items") or []:
                            if ep.get("IndexNumber") == e_want:
                                resolved_ep = str(ep.get("Id") or "").strip()
                                ep_p = str(ep.get("Path") or "")
                                e0 = os.path.splitext(ep_p)[1].lower()
                                if resolved_ep and e0 in (
                                    ".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".m2ts", ".avi", ".wmv"
                                ):
                                    srv._JF_EP_EXT_CACHE[resolved_ep] = e0
                                break
                    except Exception:  # noqa: BLE001
                        pass
                if not resolved_ep:
                    handler._json(
                        {"ok": False, "error": f"Jellyfin 尚未索引 S{s_want:02d}E{e_want:02d}，请先刷新媒体库"},
                        404,
                    )
                    return True
                jid = resolved_ep

            ext = srv._JF_EP_EXT_CACHE.get(jid) or ""
            local_p = srv._JF_EP_PATH_CACHE.get(jid) or ""
            if not ext or not local_p:
                try:
                    for it in (srv._jf_library_snapshot() or []):
                        if str(it.get("jf_id") or "") == jid:
                            p0 = str(it.get("local_path") or "")
                            if p0:
                                local_p = p0
                                srv._JF_EP_PATH_CACHE[jid] = p0
                            e0 = os.path.splitext(p0)[1].lower()
                            if e0 in (
                                ".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".m2ts", ".avi", ".wmv"
                            ):
                                ext = e0
                                srv._JF_EP_EXT_CACHE[jid] = e0
                            break
                except Exception:  # noqa: BLE001
                    pass
            if not ext or not local_p:
                try:
                    it_d = srv._jf_api_get(f"/Items?Ids={urllib.parse.quote(jid)}&Fields=Path", timeout=4)
                    it0 = ((it_d or {}).get("Items") or [{}])[0]
                    jf_p0 = str(it0.get("Path") or "")
                    if jf_p0 and not local_p:
                        lp0 = srv.organizer._jf_path_to_local(jf_p0)
                        if lp0:
                            local_p = lp0
                            srv._JF_EP_PATH_CACHE[jid] = lp0
                    e0 = os.path.splitext(jf_p0)[1].lower()
                    if e0 in (
                        ".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".m2ts", ".avi", ".wmv"
                    ):
                        ext = e0
                        srv._JF_EP_EXT_CACHE[jid] = e0
                except Exception:  # noqa: BLE001
                    pass
            if not ext:
                ext = ".mkv"
            tok = srv._issue_play_ticket("jf", jid)
            url = "/api/jf/stream/%s/video%s?pt=%s" % (urllib.parse.quote(jid), ext, tok)
            resp = {"ok": True, "ticket": tok, "url": url, "ep_id": jid}
            sub_p = srv._find_sidecar_sub_for_video(local_p)
            if sub_p:
                sub_ext = os.path.splitext(sub_p)[1].lower() or ".srt"
                sub_tok = srv._issue_play_ticket("sub", sub_p)
                resp["sub_url"] = "/api/jf/sub/%s/sub%s?pt=%s" % (urllib.parse.quote(jid), sub_ext, sub_tok)
            handler._json(resp)
            return True
        handler._json({"ok": False, "error": "不支持的播放源类型"}, 400)
        return True

    if path == "/api/library/rebuild-links":
        def _rebuild(responder, pay):
            dry = pay.get("dry_run")
            dry = True if dry is None else bool(dry)
            keys = pay.get("keys") or None
            if keys is not None and not isinstance(keys, list):
                responder._json({"ok": False, "error": "keys 必须是数组"}, 400)
                return
            responder._progress("正在核对库内链接（大库要几分钟）…")
            res = srv.organizer.rebuild_links(keys=keys, dry_run=dry)
            res["ok"] = not res.get("errors")
            responder._json(res)

        if payload.get("async"):
            jid = srv._job_start(
                "rebuild-links",
                "重建库内链接",
                lambda j: _rebuild(srv._JobResponder(j), payload),
            )
            handler._json({"ok": True, "async": True, "job": jid})
        else:
            _rebuild(handler, payload)
        return True

    if path == "/api/library/prune-dead":
        def _prune(responder, pay):
            dry = pay.get("dry_run")
            dry = True if dry is None else bool(dry)
            srcs = pay.get("srcs")
            if not isinstance(srcs, list) or not srcs:
                one = pay.get("src") or pay.get("key")
                if not one:
                    responder._json({"ok": False, "error": "缺少 src 或 srcs"}, 400)
                    return
                srcs = [one]
            responder._progress("正在核对空账（大盘要几分钟）…")
            total, left, errs, done = 0, 0, [], 0
            for s in srcs:
                r = srv.organizer.prune_dead_files(str(s), dry_run=dry)
                if r.get("ok"):
                    total += int(r.get("pruned") or 0)
                    left += int(r.get("left") or 0)
                    done += 1
                else:
                    errs.append({"src": str(s), "error": r.get("error") or "失败"})
            body = {
                "ok": not errs or bool(done),
                "dry_run": dry,
                "pruned": total,
                "left": left,
                "records": done,
                "errors": errs,
            }
            if dry:
                body["msg"] = "可摘 %d 条空账（还没动）" % total
            else:
                body["msg"] = "已摘 %d 条空账" % total
            responder._json(body)

        if payload.get("async"):
            jid = srv._job_start(
                "prune-dead",
                "摘掉空账",
                lambda j: _prune(srv._JobResponder(j), payload),
            )
            handler._json({"ok": True, "async": True, "job": jid})
        else:
            _prune(handler, payload)
        return True

    return False
