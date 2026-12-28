# -*- coding: utf-8 -*-
"""搜片、发现、TMDB/JAV 元数据与推送下载（/api/search*、/api/discover、/api/hot、/api/tmdb/*、/api/meta*、/api/jav/*、/api/poster、/api/preview*、/api/add、/api/files）路由处理器。"""

from __future__ import annotations

import base64
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout

import tier_guard


def handle_get(handler, path, qs, srv) -> bool:
    """处理搜索、发现与元数据相关的 GET 请求；命中返回 True，否则 False。"""
    if path == "/api/meta":
        t = (qs.get("t") or [""])[0].strip()
        if not t:
            handler._json({"error": "缺少种子名"}, 400)
            return True
        want_jav = (qs.get("jav") or ["0"])[0].strip().lower() in ("1", "true", "yes")
        try:
            handler._json(srv.meta_lookup(t, jav=want_jav))
        except Exception as exc:
            handler._err(exc)
        return True

    if path == "/api/discover":
        def _dq(name, default=""):
            return (qs.get(name) or [default])[0].strip()

        try:
            dvote = float(_dq("vote", "0") or 0)
        except ValueError:
            dvote = 0.0
        try:
            dpage = int(_dq("page", "1") or 1)
        except ValueError:
            dpage = 1
        try:
            dcount = int(_dq("count", "20") or 20)
        except ValueError:
            dcount = 20
        try:
            data = srv.organizer.tmdb_discover(
                kind=_dq("kind", "movie"),
                mode=_dq("mode", "discover"),
                sort=_dq("sort", "popularity"),
                genre=_dq("genre", ""),
                lang=_dq("lang", ""),
                vote=dvote,
                page=dpage,
                query=_dq("q", ""),
                count=dcount,
            )
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        if data.get("error"):
            if data.get("bad"):
                handler._json(data, 400)
            elif "未配置" in str(data.get("error")):
                handler._json(
                    {"error": "还没配置 TMDB API key（.env 里的 TMDB_API_KEY），这一页取不到内容"},
                    503,
                )
            else:
                handler._json(data, 502)
        else:
            handler._json(data)
            try:
                srv._warm_posters(data.get("items"))
            except Exception:  # noqa: BLE001
                pass
        return True

    if path == "/api/tmdb/search":
        q_str = (qs.get("q") or [""])[0].strip()
        k_str = (qs.get("kind") or ["movie"])[0].strip().lower()
        mt = "tv" if k_str in ("tv", "anime", "series") else "movie"
        if not q_str:
            handler._json({"ok": True, "items": []})
            return True
        try:
            raw_res = srv.organizer._tmdb_search(q_str, "zh-CN", mt) or []
            if not raw_res:
                raw_res = srv.organizer._tmdb_search(q_str, "en-US", mt) or []
            items = []
            for it in raw_res[:12]:
                if not isinstance(it, dict) or not it.get("id"):
                    continue
                title = it.get("name") or it.get("title") or ""
                orig = it.get("original_name") or it.get("original_title") or ""
                d0 = it.get("first_air_date") or it.get("release_date") or ""
                poster = it.get("poster_path") or ""
                items.append({
                    "tmdb_id": str(it["id"]),
                    "kind": mt,
                    "title": title,
                    "original": orig if orig != title else "",
                    "year": d0[:4] if d0 else "",
                    "poster": (
                        f"/api/poster?u={urllib.parse.quote('https://image.tmdb.org/t/p/w185' + poster, safe='')}"
                        if poster
                        else ""
                    ),
                    "vote": round(float(it.get("vote_average") or 0), 1),
                    "overview": (it.get("overview") or "")[:180],
                })
            handler._json({"ok": True, "items": items})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/tmdb/detail":
        tid = (qs.get("id") or [""])[0].strip()
        kind = (qs.get("kind") or ["movie"])[0].strip()
        if not tid:
            handler._json({"error": "缺少 id"}, 400)
            return True
        try:
            data = srv.organizer.tmdb_detail(tid, kind)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        if data.get("error"):
            if data.get("bad"):
                handler._json(data, 400)
            elif "未配置" in str(data.get("error")):
                handler._json(
                    {"error": "还没配置 TMDB API key（.env 里的 TMDB_API_KEY），这一页取不到内容"},
                    503,
                )
            else:
                handler._json(data, 502)
        else:
            handler._json(data)
        return True

    if path == "/api/hot":
        board = (qs.get("board") or [""])[0].strip()
        page = (qs.get("page") or ["1"])[0].strip()
        if not board:
            handler._json({"error": "缺少 board"}, 400)
            return True
        if board not in srv.organizer.HOT_BOARDS:
            handler._json({"error": "未知榜单：" + board}, 400)
            return True
        try:
            data = srv.organizer.tmdb_hot_board(board, page)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        if data.get("error"):
            if data.get("bad"):
                handler._json(data, 400)
            elif "未配置" in str(data.get("error")):
                handler._json(
                    {"error": "还没配置 TMDB API key（.env 里的 TMDB_API_KEY），这一页取不到内容"},
                    503,
                )
            else:
                handler._json(data, 502)
        else:
            handler._json(data)
            try:
                srv._warm_posters(data.get("items"))
            except Exception:  # noqa: BLE001
                pass
        return True

    if path == "/api/tmdb/season":
        tid = (qs.get("id") or [""])[0].strip()
        sn = (qs.get("n") or [""])[0].strip()
        if not tid or not sn:
            handler._json({"error": "缺少 id 或 n"}, 400)
            return True
        try:
            sn = int(sn)
        except ValueError:
            handler._json({"error": "n 必须是整数季号"}, 400)
            return True
        try:
            data = srv.organizer.tmdb_season(tid, sn)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        if data.get("error"):
            if data.get("bad"):
                handler._json(data, 400)
            elif "未配置" in str(data.get("error")):
                handler._json(
                    {"error": "还没配置 TMDB API key（.env 里的 TMDB_API_KEY），这一页取不到内容"},
                    503,
                )
            else:
                handler._json(data, 502)
        else:
            handler._json(data)
        return True

    if path == "/api/tmdb/details":
        raw = ",".join(qs.get("ids") or [])
        pairs, seen = [], set()
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            kind, _, tid = part.partition(":")
            kind = "tv" if kind.strip().lower() in ("tv", "tvshows", "series") else "movie"
            tid = tid.strip()
            if not tid.isdigit() or (kind, tid) in seen:
                continue
            seen.add((kind, tid))
            pairs.append((kind, tid))
            if len(pairs) >= srv._DETAIL_BATCH_MAX:
                break
        if not pairs:
            handler._json({"error": "缺少 ids"}, 400)
            return True
        _c = threading.Event()
        handler._ndjson(srv.detail_stream(pairs, cancel=_c), cancel=_c)
        return True

    if path == "/api/meta/batch":
        ts = []
        for v in (qs.get("t") or []):
            v = (v or "").strip()[:200]
            if v and v not in ts:
                ts.append(v)
            if len(ts) >= srv._META_BATCH_MAX:
                break
        if not ts:
            handler._json({"error": "缺少 t"}, 400)
            return True
        want_jav = (qs.get("jav") or ["1"])[0].strip().lower() not in ("0", "false", "no")
        _c = threading.Event()
        handler._ndjson(srv.meta_batch_stream(ts, cancel=_c, jav=want_jav), cancel=_c)
        return True

    if path == "/api/jav/detail":
        raw_code = (qs.get("code") or [""])[0].strip().upper()
        norm_code = srv.jav_meta.extract_code(raw_code)
        if not norm_code:
            handler._json({"ok": False, "error": "番号格式不对"}, 400)
            return True
        try:
            jm = srv.jav_meta.get_meta(norm_code)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        if not jm or not jm.get("title"):
            handler._json({"ok": False, "error": f"未找到番号 {norm_code}"}, 404)
            return True
        qcode = urllib.parse.quote(norm_code)
        samples = [
            f"/api/jav/sample?code={qcode}&i={i}"
            for i in range(min(len(jm.get("samples") or []), 12))
        ]
        in_lib = False
        lib_actress = ""
        lib_rel = ""
        try:
            for it in (srv.adult_movies_list().get("items") or []):
                if (it.get("code") or "").upper() == norm_code:
                    in_lib = True
                    acts0 = it.get("actresses") or []
                    lib_actress = acts0[0] if acts0 else "未知"
                    lib_rel = it.get("rel") or ""
                    break
        except Exception:
            pass
        handler._json({
            "ok": True,
            "code": norm_code,
            "title": jm.get("title") or norm_code,
            "title_full": jm.get("title_full") or "",
            "date": jm.get("date") or "",
            "length": jm.get("length") or "",
            "director": jm.get("director") or "",
            "maker": jm.get("maker") or "",
            "label": jm.get("label") or "",
            "series": jm.get("series") or "",
            "actresses": jm.get("actresses") or [],
            "genres": jm.get("genres") or [],
            "poster_url": f"/api/jav/poster?code={qcode}",
            "fanart_url": f"/api/jav/fanart?code={qcode}",
            "samples": samples,
            "in_lib": in_lib,
            "lib_actress": lib_actress,
            "lib_rel": lib_rel,
        })
        return True

    if path == "/api/jav/fanart":
        raw_code = (qs.get("code") or [""])[0].strip().upper()
        norm_code = srv.jav_meta.extract_code(raw_code)
        if not norm_code:
            handler._send(400, "番号不对", "text/plain; charset=utf-8", cache="no-store")
            return True
        try:
            p = srv.jav_meta.get_fanart_path(norm_code)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        if not p:
            handler._send(404, "没有封面", "text/plain; charset=utf-8", cache="no-store")
            return True
        try:
            with open(p, "rb") as fh:
                data = fh.read()
        except OSError:
            handler._send(404, "读不到封面", "text/plain; charset=utf-8", cache="no-store")
            return True
        handler._send(200, data, srv._sniff_image_type(data), cache="public, max-age=604800, immutable")
        return True

    if path == "/api/jav/sample":
        raw_code = (qs.get("code") or [""])[0].strip().upper()
        norm_code = srv.jav_meta.extract_code(raw_code)
        try:
            idx = int((qs.get("i") or ["0"])[0])
        except (TypeError, ValueError):
            idx = -1
        quality = (qs.get("q") or ["thumb"])[0].strip().lower()
        if quality not in ("thumb", "full"):
            quality = "thumb"
        if not norm_code or idx < 0 or idx > 20:
            handler._send(400, "参数不对", "text/plain; charset=utf-8", cache="no-store")
            return True
        try:
            p = srv.jav_meta.get_sample_path(norm_code, idx, quality=quality)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        if not p:
            handler._send(404, "没有剧照", "text/plain; charset=utf-8", cache="no-store")
            return True
        try:
            with open(p, "rb") as fh:
                data = fh.read()
        except OSError:
            handler._send(404, "读不到剧照", "text/plain; charset=utf-8", cache="no-store")
            return True
        handler._send(200, data, srv._sniff_image_type(data), cache="public, max-age=604800, immutable")
        return True

    if path == "/api/jav/poster":
        raw_code = (qs.get("code") or [""])[0].strip().upper()
        norm_code = srv.jav_meta.extract_code(raw_code)
        if not norm_code:
            handler._send(400, "番号不对", "text/plain; charset=utf-8", cache="no-store")
            return True
        want_refresh = (qs.get("refresh") or ["0"])[0].strip().lower() in ("1", "true", "yes")
        try:
            p = srv.jav_meta.get_poster_path(norm_code, refresh=want_refresh)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        if not p:
            handler._send(404, "没有封面", "text/plain; charset=utf-8", cache="no-store")
            return True
        try:
            with open(p, "rb") as fh:
                data = fh.read()
        except OSError:
            handler._send(404, "读不到封面", "text/plain; charset=utf-8", cache="no-store")
            return True
        cache_hdr = "no-store" if want_refresh else "public, max-age=604800, immutable"
        handler._send(200, data, srv._sniff_image_type(data), cache=cache_hdr)
        return True

    if path == "/api/preview/status":
        handler._json(srv.preview_status((qs.get("task") or [""])[0]))
        return True

    if path == "/api/preview/img":
        code, ctype, out = srv.preview_image((qs.get("task") or [""])[0])
        if ctype:
            handler._send(code, out, ctype, cache="no-store")
        else:
            handler._json(out, code)
        return True

    if path == "/api/poster":
        u = (qs.get("u") or [""])[0].strip()
        if not u.startswith("https://image.tmdb.org/"):
            handler._send(400, "只允许 image.tmdb.org", "text/plain; charset=utf-8")
            return True
        try:
            data, _, ctype, ok = srv.poster_proxy(u)
            cache = "public, max-age=604800, immutable" if ok else "no-store"
            handler._send(200, data, ctype, cache=cache)
        except Exception as exc:
            handler._send(500, f"{type(exc).__name__}: {exc}", "text/plain; charset=utf-8")
        return True

    if path == "/api/search":
        q = (qs.get("q") or [""])[0].strip()
        if not q:
            handler._json({"error": "缺少关键词"}, 400)
            return True
        try:
            pool = ThreadPoolExecutor(max_workers=1)
            try:
                fut = pool.submit(srv.search_all, q)
                try:
                    results, errors, resolved = fut.result(timeout=srv.SEARCH_DEADLINE)
                except FuturesTimeout:
                    handler._json(
                        {
                            "query": q,
                            "count": 0,
                            "results": [],
                            "errors": [
                                "检索超过 %d 秒仍未返回，请改用流式接口 /api/search/stream"
                                % srv.SEARCH_DEADLINE
                            ],
                            "resolved": None,
                            "sources": [s["name"] for s in srv.PT_REGISTRY.list_sources()],
                        },
                        504,
                    )
                    return True
            finally:
                pool.shutdown(wait=False)
            if not tier_guard.adult_allowed_for_handler(handler):
                results = [
                    r
                    for r in results
                    if not r.get("adult") and str(r.get("cat_key") or "").lower() != "adult"
                ]
            handler._json({
                "query": q,
                "count": len(results),
                "results": results,
                "errors": errors,
                "resolved": resolved,
                "sources": [s["name"] for s in srv.PT_REGISTRY.list_sources()],
            })
        except Exception as exc:
            handler._json({"error": f"检索失败：{type(exc).__name__}"}, 502)
        return True

    if path == "/api/search/stream":
        q = (qs.get("q") or [""])[0].strip()
        if not q:
            handler._json({"error": "缺少关键词"}, 400)
            return True
        raw_src = (qs.get("src") or [""])[0].strip()
        only = None
        if raw_src and raw_src != "all":
            only = [x for x in raw_src.split(",") if x.strip()]
        if not tier_guard.adult_allowed_for_handler(handler) and only:
            only = [x for x in only if "adult" not in x.lower()]
            if not only:
                only = None
        tmdb_id = (qs.get("tmdb_id") or qs.get("tmdb") or [""])[0].strip() or None
        kind = (qs.get("kind") or [""])[0].strip() or None
        handler._stream_search(q, only, tmdb_id=tmdb_id, kind=kind)
        return True

    return False


def handle_post(handler, path, payload, srv) -> bool:
    """处理推送下载、种子文件解析与 JAV 查重相关的 POST 请求；命中返回 True，否则 False。"""
    if path == "/api/add":
        url = (payload.get("url") or "").strip()
        raw_tor = b""
        tor_hash = ""
        b64 = payload.get("torrent_b64")
        if b64:
            try:
                raw_tor = base64.b64decode(str(b64), validate=True)
            except Exception:  # noqa: BLE001
                handler._json({"ok": False, "error": "种子内容不是合法的 base64"}, 400)
                return True
            good, info = srv.torrent_check(raw_tor)
            if not good:
                handler._json({"ok": False, "error": info}, 400)
                return True
            tor_hash = info
            if not url:
                url = "torrent:" + info
        if not url:
            handler._json({"ok": False, "error": "缺少链接"}, 400)
            return True
        bad = srv.link_problem(url)
        if bad:
            handler._json({"ok": False, "error": bad}, 400)
            return True
        cat_key = (payload.get("cat_key") or "other").strip()
        if cat_key not in srv.cat_keys():
            cat_key = "other"
        meta = payload.get("meta") or {}
        name_hint = (payload.get("name") or "").strip()
        if not name_hint and raw_tor:
            name_hint = srv.torrent_name(raw_tor)
        cls_name = name_hint if cat_key == "adult" else (meta.get("title") or "").strip()
        if not cls_name and name_hint:
            try:
                cls_name = (srv.episode_info(name_hint).get("show") or "").strip() or name_hint
            except Exception:  # noqa: BLE001
                cls_name = name_hint
        target = srv.organizer.dl_target(cat_key, payload.get("cat_path"), cls_name)
        disk_id = (payload.get("disk") or "").strip() or None
        try:
            if raw_tor:
                if tor_hash:
                    srv._preview_clear_hash(tor_hash)
                fname = (
                    (payload.get("filename") or "").strip()
                    or (srv.torrent_name(raw_tor) or "finder") + ".torrent"
                )
                if not fname.lower().endswith(".torrent"):
                    fname += ".torrent"
                ok = srv.QB_CLIENT.add_file(raw_tor, fname, target, info_hash=tor_hash, disk_id=disk_id)
            elif url.startswith("mteam:"):
                tid = url[len("mteam:"):]
                blocked = srv._check_mteam_ratio_guard(tid, is_free_hint=payload.get("free"))
                if blocked:
                    handler._json(blocked, 200)
                    return True
                try:
                    mt = srv.mteam_torrent(tid)
                    srv._preview_clear_hash(mt["info_hash"])
                    ok = srv.QB_CLIENT.add_file(
                        mt["raw"],
                        mt["name"] + ".torrent",
                        target,
                        info_hash=mt["info_hash"],
                        disk_id=disk_id,
                    )
                except srv.MteamBizError as exc:
                    print(f"[find-helper] 馒头取种业务拒绝 tid={tid}：{exc}", flush=True)
                    handler._json({"ok": False, "error": f"馒头接口限流/拒绝：{exc}"}, 200)
                    return True
                except Exception as exc:  # noqa: BLE001
                    print(
                        f"[find-helper] 馒头取种失败，降级交给 qB 抓：{type(exc).__name__}: {exc}",
                        flush=True,
                    )
                    ok = srv.QB_CLIENT.add(srv.mteam_dl_url(tid), target, disk_id=disk_id)
            else:
                _ih0 = srv.btih_of(url)
                if _ih0:
                    srv._preview_clear_hash(_ih0)
                ok = srv.QB_CLIENT.add(url, target, disk_id=disk_id)
            if ok and meta.get("title"):
                srv.organizer.set_pending_meta(
                    name_hint,
                    {
                        "title": meta.get("title"),
                        "year": meta.get("year") or "",
                        "tmdb_id": meta.get("tmdb_id"),
                        "season": meta.get("season"),
                        "episode": meta.get("episode"),
                        "kind": meta.get("kind") or "movie",
                    },
                )
            handler._json({
                "ok": bool(ok),
                "cat_key": target,
                "message": (f"已加入下载队列 → {target}/" if ok else "qBittorrent 拒绝了任务"),
            })
        except Exception as exc:
            handler._err(exc)
        return True

    if path == "/api/preview":
        code, out = srv.preview_start(payload.get("url"), payload.get("index"))
        handler._json(out, code)
        return True

    if path == "/api/files":
        mode = (payload.get("mode") or "list").strip()
        try:
            _url0 = (payload.get("url") or "").strip()
            if _url0.startswith("qbtorrent:"):
                h0 = _url0[len("qbtorrent:"):]
                if mode == "list":
                    code, data = srv.qb_files_list(h0)
                else:
                    code, data = srv.qb_files_pick(h0, payload.get("indices"))
                handler._json(data, code)
                return True

            if mode == "list":
                url = (payload.get("url") or "").strip()
                if not url:
                    handler._json({"ok": False, "error": "缺少链接"}, 400)
                    return True
                if url.startswith("mteam:"):
                    try:
                        meta = srv.mteam_torrent(url[len("mteam:"):])
                    except srv.MteamBizError as exc:  # noqa: BLE001
                        handler._json({
                            "ok": False,
                            "biz": True,
                            "error": f"馒头：{exc}",
                            "hint": (
                                "同一资源当天最多取种 10 次。"
                                "已经加过的种子不需要重新解析 —— "
                                "直接在「入库记录」里点「⧉ 集」管理集数。"
                            ),
                        })
                        return True
                    except Exception as exc:  # noqa: BLE001
                        handler._json({"ok": False, "error": f"取种失败：{exc}"}, 502)
                        return True
                    _ih = meta["info_hash"]
                    _inq = srv._in_qb_formal(_ih)
                    _files = srv._merge_qb_state(meta["files"], _ih) if _inq else meta["files"]
                    handler._json({
                        "ok": True,
                        "name": meta["name"],
                        "files": _files,
                        "infohash": _ih,
                        "in_qb": _inq,
                        "pending": not _files,
                    })
                    return True
                name, files, ih = srv.QB_CLIENT.fetch_metadata(url)
                for _ in range(10):
                    if files:
                        break
                    time.sleep(0.5)
                    name, files, ih = srv.QB_CLIENT.fetch_metadata(url)
                if not files:
                    handler._json({
                        "ok": True,
                        "name": name or "",
                        "files": [],
                        "pending": True,
                        "hint": "元数据暂未就绪，请稍后重试",
                    })
                    return True
                _inq = srv._in_qb_formal(ih)
                _files = srv._merge_qb_state(files, ih) if _inq else files
                handler._json({
                    "ok": True,
                    "name": name or "",
                    "files": _files,
                    "infohash": ih,
                    "pending": False,
                    "in_qb": _inq,
                })
                return True

            if mode == "pick":
                url = (payload.get("url") or "").strip()
                indices = payload.get("indices") or []
                cat_key = (payload.get("cat_key") or "other").strip()
                if cat_key not in srv.cat_keys():
                    cat_key = "other"
                if not url or not indices:
                    handler._json({"ok": False, "error": "缺少链接或文件选择"}, 400)
                    return True
                _meta = payload.get("meta") or {}
                _cls = (_meta.get("title") or "").strip()
                _nm = (payload.get("name") or "").strip()
                if not _cls and _nm:
                    try:
                        _cls = (srv.episode_info(_nm).get("show") or "").strip() or _nm
                    except Exception:  # noqa: BLE001
                        _cls = _nm
                target = srv.organizer.dl_target(cat_key, payload.get("cat_path"), _cls)
                known_ih = ""
                before = None
                if url.startswith("mteam:"):
                    mt = srv.mteam_torrent(url[len("mteam:"):])
                    known_ih = mt["info_hash"]
                    srv._preview_clear_hash(known_ih)
                    srv.QB_CLIENT.add_file(
                        mt["raw"], mt["name"] + ".torrent", target, paused=True, info_hash=known_ih
                    )
                    want_ih = known_ih
                else:
                    want_ih = srv.btih_of(url)
                    if want_ih:
                        srv._preview_clear_hash(want_ih)
                    if not want_ih:
                        try:
                            before = srv.QB_CLIENT.all_hashes()
                        except Exception:  # noqa: BLE001
                            before = None
                    srv.QB_CLIENT.add(url, target, paused=True)
                h = None
                for _ in range(12):
                    if known_ih:
                        h = known_ih if srv.QB_CLIENT.has_torrent(known_ih) else None
                    elif want_ih:
                        h, _ = srv.QB_CLIENT.find_torrent_by_url(url)
                    elif before is not None:
                        try:
                            new = srv.QB_CLIENT.all_hashes() - before
                        except Exception:  # noqa: BLE001
                            new = set()
                        if new:
                            h = new.pop()
                    if h:
                        break
                    time.sleep(0.5)
                if not h:
                    handler._json(
                        {
                            "ok": False,
                            "error": (
                                "已加入 qB，但还没拿到种子信息（DHT 还在拉元数据）。"
                                "稍等几秒再点一次；这一次加入的那个可以在任务行删掉"
                            ),
                        },
                        409,
                    )
                    return True
                files = []
                for _ in range(20):
                    files = srv.QB_CLIENT.files(h)
                    if files:
                        break
                    time.sleep(0.5)
                if not files:
                    try:
                        srv.QB_CLIENT.pause(h)
                    except Exception:  # noqa: BLE001
                        pass
                    handler._json(
                        {
                            "ok": False,
                            "error": (
                                "种子加进来了，但元数据一直没到位（文件列表还没拉下来）。"
                                "这一次没有开始下载，任务已暂停 —— 过几秒再点一次；"
                                "不想等了可以在任务行删掉它"
                            ),
                        },
                        409,
                    )
                    return True
                ok = srv.QB_CLIENT.set_file_prio(h, indices)
                name_hint = (payload.get("name") or "").strip()
                meta = payload.get("meta") or {}
                if ok and meta.get("title"):
                    srv.organizer.set_pending_meta(
                        name_hint,
                        {
                            "title": meta.get("title"),
                            "year": meta.get("year") or "",
                            "tmdb_id": meta.get("tmdb_id"),
                            "season": meta.get("season"),
                            "episode": meta.get("episode"),
                            "kind": meta.get("kind") or "movie",
                        },
                    )
                handler._json({"ok": bool(ok), "message": ("已开始下载选中文件" if ok else "qB 拒绝了任务")})
                return True
            handler._json({"ok": False, "error": "未知 mode"}, 400)
        except Exception as exc:
            handler._err(exc)
        return True

    if path == "/api/jav/check-exists":
        titles = payload.get("titles") or []
        if not isinstance(titles, list):
            titles = []
        title_to_code = {}
        wanted_codes = set()
        for t in titles[:200]:
            ts = str(t or "").strip()
            if not ts:
                continue
            code = srv.jav_meta.extract_code(ts) if srv.jav_meta else None
            if code:
                cu = code.upper()
                title_to_code[ts] = cu
                wanted_codes.add(cu)
        if not wanted_codes:
            handler._json({"ok": True, "matches": {}})
            return True

        lib_by_code = {}
        try:
            am = srv.adult_movies_list()
            for it in (am.get("items") or []):
                c = str(it.get("code") or "").strip().upper()
                if c in wanted_codes:
                    vids = [
                        {"name": str(v.get("name") or ""), "size": int(v.get("size") or 0)}
                        for v in (it.get("videos") or [])
                    ]
                    lib_by_code[c] = {
                        "actor": ((it.get("actresses") or [""])[0] or "").strip(),
                        "files": vids,
                    }
        except Exception:  # noqa: BLE001
            pass

        qb_by_code = {}
        try:
            for j in (srv.QB_CLIENT.jobs() or []):
                jn = str(j.get("name") or "").strip()
                if not jn:
                    continue
                jc = srv.jav_meta.extract_code(jn) if srv.jav_meta else None
                if jc and jc.upper() in wanted_codes:
                    qb_by_code.setdefault(jc.upper(), []).append(jn)
        except Exception:  # noqa: BLE001
            pass

        matches = {}
        for ts, cu in title_to_code.items():
            lib_hit = lib_by_code.get(cu)
            qb_hits = qb_by_code.get(cu) or []
            if lib_hit or qb_hits:
                matches[ts] = {
                    "code": cu,
                    "in_library": bool(lib_hit),
                    "in_qb": bool(qb_hits),
                    "actor": (lib_hit or {}).get("actor") or "",
                    "files": (lib_hit or {}).get("files") or [],
                    "qb_names": qb_hits[:3],
                }
        handler._json({"ok": True, "matches": matches})
        return True

    return False
