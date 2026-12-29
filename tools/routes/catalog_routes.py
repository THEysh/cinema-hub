# -*- coding: utf-8 -*-
"""馒头分类库（/api/mteam/catalog/*）HTTP GET & POST 路由处理器。"""

from __future__ import annotations

import threading

import mteam_catalog
import tier_guard
from mteam_api import MteamThrottled

_TREE_BG_LOCK = threading.Lock()
_TREE_BG_RUNNING = False


def _trigger_tree_sync_bg(state_dir: str, mteam_call) -> None:
    global _TREE_BG_RUNNING
    with _TREE_BG_LOCK:
        if _TREE_BG_RUNNING:
            return
        _TREE_BG_RUNNING = True

    def _run():
        global _TREE_BG_RUNNING
        try:
            mteam_catalog.sync_category_tree(state_dir, mteam_call, force=False)
        except Exception:  # noqa: BLE001
            pass
        finally:
            with _TREE_BG_LOCK:
                _TREE_BG_RUNNING = False

    threading.Thread(target=_run, name="mteam-tree-sync", daemon=True).start()


def _make_cat_path_fn(srv):
    def _fn(adult: bool, title: str, cat_key: str, adult_hint: str) -> str:
        if adult:
            leaf = srv.organizer.classify_adult_leaf(title, adult_hint)
            return f"adult/{leaf}" if leaf else "adult"
        return srv.organizer.leaf_of(cat_key, None)
    return _fn


def _known_mteam_tids(srv) -> set[str]:
    """从本地 resource_ledger 与 torrent_map 快取已通过 Cinema Hub 下载过的馒头 tid（零网络耗时）。"""
    out: set[str] = set()
    try:
        rl_mod = getattr(srv, "resource_ledger", None)
        if rl_mod is not None:
            ledger = (
                rl_mod.get_default_ledger()
                if hasattr(rl_mod, "get_default_ledger")
                else rl_mod
            )
            if ledger is not None and hasattr(ledger, "list_resources"):
                res = ledger.list_resources(status="all", include_ignored=True, limit=10000)
                rows = res.get("items") if isinstance(res, dict) else res
                for r in (rows or []):
                    if not isinstance(r, dict):
                        continue
                    src = str(r.get("source_url") or r.get("url") or "")
                    if src.startswith("mteam:"):
                        tid = src[6:].strip()
                        if tid:
                            out.add(tid)
                    mtid = str(r.get("mteam_tid") or r.get("tid") or r.get("site_tid") or "").strip()
                    if mtid.isdigit():
                        out.add(mtid)
    except Exception:  # noqa: BLE001
        pass
    try:
        tmap = srv._torrent_map_load() if hasattr(srv, "_torrent_map_load") else {}
        if isinstance(tmap, dict):
            for k in tmap.keys():
                ks = str(k or "").strip()
                if ks.startswith("mt:"):
                    tid = ks[3:].strip()
                    if tid:
                        out.add(tid)
    except Exception:  # noqa: BLE001
        pass
    return out


def handle_get(handler, path, qs, srv) -> bool:
    """处理 /api/mteam/catalog/* 的 GET 请求；命中返回 True，否则 False。"""
    if path == "/api/mteam/catalog/categories":
        try:
            allow_adult = tier_guard.adult_allowed_for_handler(handler)
            configured = bool(getattr(srv, "MTEAM_API_KEY", ""))
            force_tree = (qs.get("refresh_tree") or [""])[0] in ("1", "true", "yes")
            tree_synced = False
            if configured:
                if force_tree:
                    try:
                        res_tree = mteam_catalog.sync_category_tree(
                            srv.STATE_DIR, srv._mteam_call, force=True
                        )
                        tree_synced = bool(res_tree.get("ok"))
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    # SWR：立即返回本地缓存/兜底分类树，后台异步刷新过期树（避免阻塞请求 25s）
                    _trigger_tree_sync_bg(srv.STATE_DIR, srv._mteam_call)
            cats = mteam_catalog.list_categories(srv.STATE_DIR, include_adult=allow_adult)
            handler._json({
                "ok": True,
                "configured": configured,
                "adult_allowed": allow_adult,
                "tree_synced": tree_synced,
                "categories": cats,
            })
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 500)
        return True

    if path == "/api/mteam/catalog/items":
        try:
            allow_adult = tier_guard.adult_allowed_for_handler(handler)
            cat_id = (qs.get("cat") or ["normal_all"])[0].strip() or "normal_all"
            only_free = (qs.get("free") or [""])[0] in ("1", "true", "yes")
            only_4k = (qs.get("4k") or [""])[0] in ("1", "true", "yes")
            only_1080p = (qs.get("1080p") or [""])[0] in ("1", "true", "yes")
            only_sub = (qs.get("sub") or [""])[0] in ("1", "true", "yes")
            only_undl = (qs.get("undl") or [""])[0] in ("1", "true", "yes")
            keyword = (qs.get("q") or [""])[0]
            sort = (qs.get("sort") or ["newest"])[0]
            limit = int((qs.get("limit") or ["60"])[0] or 60)
            offset = int((qs.get("offset") or ["0"])[0] or 0)
            res = mteam_catalog.query_items(
                srv.STATE_DIR,
                cat_id,
                include_adult=allow_adult,
                only_free=only_free,
                only_4k=only_4k,
                only_1080p=only_1080p,
                only_sub=only_sub,
                only_undownloaded=only_undl,
                keyword=keyword,
                sort=sort,
                limit=limit,
                offset=offset,
                qb_tids=_known_mteam_tids(srv),
                cat_path_fn=_make_cat_path_fn(srv),
            )
            res["configured"] = bool(getattr(srv, "MTEAM_API_KEY", ""))
            handler._json(res)
        except PermissionError as exc:
            handler._json({"ok": False, "error": str(exc)}, 403)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 500)
        return True

    return False


def handle_post(handler, path, payload, srv) -> bool:
    """处理 /api/mteam/catalog/* 的 POST 请求；命中返回 True，否则 False。"""
    if path == "/api/mteam/catalog/sync":
        if not getattr(srv, "MTEAM_API_KEY", ""):
            handler._json({"ok": False, "error": "请先在「系统设置」中配置 M-Team API Key"}, 400)
            return True
        cat_id = str((payload or {}).get("cat") or "normal_all").strip() or "normal_all"
        action = str((payload or {}).get("action") or "latest").strip().lower()
        try:
            if mteam_catalog.is_adult_category(srv.STATE_DIR, cat_id) and not tier_guard.adult_allowed_for_handler(handler):
                handler._json({"ok": False, "error": "当前处于纯净模式，无法同步成人分类"}, 403)
                return True
            res = mteam_catalog.sync_page(
                srv.STATE_DIR,
                cat_id,
                action=action,
                mteam_call_fn=srv._mteam_call,
                sub_info_fn=srv.sub_info,
            )
            handler._json(res)
        except MteamThrottled as exc:
            handler._json({"ok": False, "error": str(exc), "throttled": True}, 429)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/mteam/catalog/favorite":
        if not getattr(srv, "MTEAM_API_KEY", ""):
            handler._json({"ok": False, "error": "请先在「系统设置」中配置 M-Team API Key"}, 400)
            return True
        tid = str((payload or {}).get("tid") or "").strip()
        make = bool((payload or {}).get("make", True))
        try:
            res = mteam_catalog.toggle_favorite(
                srv.STATE_DIR, tid, make, mteam_call_fn=srv._mteam_call
            )
            handler._json(res)
        except MteamThrottled as exc:
            handler._json({"ok": False, "error": str(exc), "throttled": True}, 429)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    if path == "/api/mteam/catalog/refresh-item":
        if not getattr(srv, "MTEAM_API_KEY", ""):
            handler._json({"ok": False, "error": "请先在「系统设置」中配置 M-Team API Key"}, 400)
            return True
        tid = str((payload or {}).get("tid") or "").strip()
        try:
            res = mteam_catalog.refresh_item(
                srv.STATE_DIR,
                tid,
                detail_fn=srv.mteam_torrent_detail,
                sub_info_fn=srv.sub_info,
                cat_path_fn=_make_cat_path_fn(srv),
            )
            if not res.get("deleted") and (res.get("item") or {}).get("adult"):
                if not tier_guard.adult_allowed_for_handler(handler):
                    handler._json({"ok": False, "error": "当前处于纯净模式"}, 403)
                    return True
            handler._json(res)
        except MteamThrottled as exc:
            handler._json({"ok": False, "error": str(exc), "throttled": True}, 429)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": str(exc)}, 502)
        return True

    return False
