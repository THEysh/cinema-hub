# -*- coding: utf-8 -*-
"""刷流中心（/api/brush/*）HTTP GET & POST 路由处理器。"""

import tier_guard


def _is_adult_brush_row(row) -> bool:
    if not isinstance(row, dict):
        return False
    return str(row.get("mode") or "").lower() == "adult" or str(row.get("cat") or row.get("keep_cat") or "").lower() == "adult"


def handle_get(handler, path, qs, srv) -> bool:
    """处理 /api/brush/* 的 GET 请求；命中返回 True，否则 False。"""
    if path == "/api/brush/netcheck":
        try:
            _force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            handler._json(srv.brush.netcheck(force=_force))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/brush/qb-tune":
        try:
            handler._json(srv.brush.qb_tune_inspect())
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/brush/status":
        try:
            st = srv.brush.status()
            try:
                st["mteam_req"] = srv.mteam_req_stats()
            except Exception:  # noqa: BLE001
                pass
            try:
                st["mteam_login"] = srv.mteam_login.status()
            except Exception:  # noqa: BLE001
                pass
            if not tier_guard.adult_allowed_for_handler(handler):
                st = dict(st)
                if isinstance(st.get("items"), list):
                    st["items"] = [r for r in st["items"] if not _is_adult_brush_row(r)]
                if isinstance(st.get("keeps"), list):
                    st["keeps"] = [r for r in st["keeps"] if not _is_adult_brush_row(r)]
            handler._json(st)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/brush/candidates":
        try:
            _force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            _all = (qs.get("all") or [""])[0] in ("1", "true", "yes")
            rows = srv.brush.candidates(force=_force, include_all=_all)
            if not tier_guard.adult_allowed_for_handler(handler):
                rows = [r for r in rows if not _is_adult_brush_row(r)]
            left, level = srv.mteam_throttle_state()
            if left > 0 and not rows:
                handler._json(
                    {
                        "rows": [],
                        "error": "馒头限流中",
                        "retry_after": int(round(left)),
                        "level": level,
                    },
                    429,
                )
                return True
            strict_cnt = sum(1 for r in rows if r.get("strict", True))
            handler._json(
                {
                    "rows": rows,
                    "count": len(rows),
                    "strict_count": strict_cnt,
                    "pages": srv.brush.pages_loaded(),
                }
            )
        except srv.MteamThrottled as exc:
            left, level = srv.mteam_throttle_state()
            handler._json(
                {
                    "rows": [],
                    "error": str(exc),
                    "retry_after": int(round(left)),
                    "level": level,
                },
                429,
            )
        except Exception as exc:  # noqa: BLE001
            handler._json({"rows": [], "error": f"{type(exc).__name__}: {exc}"}, 502)
        return True

    return False


def handle_post(handler, path, payload, srv) -> bool:
    """处理 /api/brush/* 的 POST 请求；命中返回 True，否则 False。"""
    if path == "/api/brush/candidates/more":
        mode = (payload.get("mode") or "normal").strip()
        if mode == "adult" and not tier_guard.adult_allowed_for_handler(handler):
            handler._json({"ok": False, "error": "当前处于纯净模式"}, 403)
            return True
        res = srv.brush.candidates_more(mode)
        handler._json(res, 200 if res.get("ok") else 400)
        return True

    if path == "/api/brush/netcheck":
        try:
            handler._json(srv.brush.netcheck(force=True))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/brush/qb-tune":
        try:
            keys = payload.get("keys") if isinstance(payload.get("keys"), list) else None
            handler._json(srv.brush.qb_tune_apply(keys=keys))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/brush/config":
        patch = payload.get("config") if isinstance(payload.get("config"), dict) else payload
        handler._json(srv.brush.set_config(patch))
        return True

    if path == "/api/brush/add":
        ok, msg = srv.brush.add(
            str(payload.get("tid") or "").strip(),
            by="manual",
            disk=payload.get("disk"),
            subdir=str(payload.get("subdir") or ""),
        )
        handler._json({"ok": ok, "msg": msg, "error": "" if ok else msg}, 200 if ok else 400)
        return True

    if path == "/api/brush/drop":
        ok, msg = srv.brush.drop(str(payload.get("hash") or "").strip())
        handler._json({"ok": ok, "msg": msg, "error": "" if ok else msg}, 200 if ok else 400)
        return True

    if path == "/api/brush/keep":
        h = str(payload.get("hash") or "").strip()
        if payload.get("off"):
            code, out = srv.brush.keep_unmark(h)
        else:
            code, out = srv.brush.keep_mark(h, payload.get("cat"))
        handler._json(out, code)
        return True

    if path == "/api/brush/clean":
        try:
            n = srv.brush.clean()
            handler._json({"ok": True, "acted": n, "status": srv.brush.status()})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/brush/gc":
        try:
            rep = srv.brush.gc(dry=bool(payload.get("dry", True)))
            handler._json(dict(rep, ok=not rep.get("error")))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    return False
