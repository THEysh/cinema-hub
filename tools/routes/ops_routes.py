# -*- coding: utf-8 -*-
"""运维与任务控制（/api/qb/*、/api/subs*、/api/resources/*、/api/seed/*、/api/eps/*）路由处理器。"""

from __future__ import annotations

import json
import os
import time
import urllib.parse

import tier_guard


def handle_get(handler, path, qs, srv) -> bool:
    """处理 qB、订阅、资源账本与保种守护相关的 GET 请求；命中返回 True，否则 False。"""
    if path == "/api/qb/import/preview":
        try:
            rep = srv.qb_importer.preview(
                srv.QB_CLIENT,
                qb_url=srv.QB_URL,
                host_disk_roots=srv.HOST_DISK_ROOTS,
                to_host_path_fn=srv.to_host_path,
            )
            if isinstance(rep, dict) and not tier_guard.adult_allowed_for_handler(handler):
                if isinstance(rep.get("items"), list):
                    rep = dict(rep)
                    rep["items"] = [it for it in rep["items"] if str(it.get("suggested_cat") or "") != "adult"]
            handler._json(rep)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/qb/import/status":
        handler._json(srv.qb_importer.status())
        return True

    if path == "/api/qb/prefs":
        try:
            raw_p = srv.QB_CLIENT.call("/api/v2/app/preferences")
            prefs = json.loads(raw_p or "{}") if raw_p else {}
            raw_m = (srv.QB_CLIENT.call("/api/v2/transfer/speedLimitsMode") or "0").strip()

            def _to_mb(b):
                v = int(b or 0)
                return round(v / 1048576.0, 2) if v > 0 else 0

            handler._json({
                "ok": True,
                "prefs": {
                    "dl_limit_mbps": _to_mb(prefs.get("dl_limit")),
                    "up_limit_mbps": _to_mb(prefs.get("up_limit")),
                    "alt_dl_limit_mbps": _to_mb(prefs.get("alt_dl_limit")),
                    "alt_up_limit_mbps": _to_mb(prefs.get("alt_up_limit")),
                    "alt_speed_on": raw_m == "1",
                    "queueing_enabled": bool(prefs.get("queueing_enabled", True)),
                    "max_active_downloads": int(prefs.get("max_active_downloads") or 0),
                    "max_active_uploads": int(prefs.get("max_active_uploads") or 0),
                    "max_active_torrents": int(prefs.get("max_active_torrents") or 0),
                    "max_connec": int(prefs.get("max_connec") or 0),
                    "max_connec_per_torrent": int(prefs.get("max_connec_per_torrent") or 0),
                    "dht": bool(prefs.get("dht", False)),
                    "pex": bool(prefs.get("pex", False)),
                    "lsd": bool(prefs.get("lsd", False)),
                    "incomplete_files_ext": bool(prefs.get("incomplete_files_ext", False)),
                },
            })
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": f"读取 qB 配置失败：{type(exc).__name__}: {exc}"}, 502)
        return True

    if path == "/api/subs":
        subs_out = srv.subscribe.list_subs()
        if isinstance(subs_out, dict) and not tier_guard.adult_allowed_for_handler(handler):
            if isinstance(subs_out.get("items"), list):
                subs_out = dict(subs_out)
                subs_out["items"] = [
                    s
                    for s in subs_out["items"]
                    if not s.get("adult") and str(s.get("cat") or s.get("kind") or "").lower() != "adult"
                ]
        handler._json(subs_out)
        return True

    if path == "/api/subs/status":
        handler._json({"ok": True, **srv.subscribe.get_status_summary()})
        return True

    if path == "/api/subs/local":
        tid = (qs.get("tmdb_id") or [""])[0].strip()
        k = (qs.get("type") or qs.get("kind") or ["tv"])[0].strip()
        sn_raw = (qs.get("season") or [""])[0].strip()
        t_str = (qs.get("title") or [""])[0].strip()
        sn = None
        if sn_raw:
            try:
                sv = int(sn_raw)
                sn = sv if sv > 0 else None
            except ValueError:
                sn = None
        handler._json(srv.subscribe.query_local_owned(tmdb_id=tid or None, kind=k, season=sn, title=t_str))
        return True

    if path.startswith("/api/subs/"):
        rest = path[len("/api/subs/"):].strip("/")
        parts = [urllib.parse.unquote(p) for p in rest.split("/") if p]
        if len(parts) == 2 and parts[1] == "log":
            try:
                lim = int((qs.get("limit") or ["80"])[0] or 80)
            except ValueError:
                lim = 80
            out, code = srv.subscribe.get_logs(parts[0], limit=lim)
            handler._json(out, code)
            return True
        if len(parts) == 1:
            sub = srv.subscribe.get_sub(parts[0])
            if not sub:
                handler._json({"ok": False, "error": "订阅不存在"}, 404)
            else:
                handler._json({"ok": True, "item": sub})
            return True
        return False

    if path == "/api/resources/files":
        rid = (qs.get("id") or qs.get("resource_id") or [""])[0].strip()
        if not rid:
            handler._json({"ok": False, "error": "缺少 id"}, 400)
            return True
        try:
            ledger = srv.resource_ledger.get_default_ledger()
            item = ledger.get_resource(rid)
            if not item:
                handler._json({"ok": False, "error": "未找到该资源"}, 404)
                return True
            files = ledger.get_file_tracks(rid)
            handler._json({"ok": True, "item": item, "files": files})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/resources/delete-preview":
        rid = (qs.get("id") or [""])[0].strip()
        if not rid:
            handler._json({"ok": False, "error": "缺少资源 ID"}, 400)
            return True
        try:
            ledger = srv.resource_ledger.get_default_ledger()
            plan = srv.resource_sync.collect_delete_plan(ledger, rid, organizer_mod=srv.organizer)
            if not plan:
                handler._json({"ok": False, "error": "找不到该资源"}, 404)
                return True
            item = plan["item"]
            save_p = str(plan.get("save_path") or "")
            vault_p = str(plan.get("vault_path") or "")
            media_files = []
            media_dirs = set()
            for mf in (plan.get("media_files") or []):
                mp = str(mf.get("container_path") or "")
                if mp:
                    media_dirs.add(srv.to_host_path(os.path.dirname(mp)))
                    media_files.append({
                        "path": srv.to_host_path(mp),
                        "name": mf.get("name") or os.path.basename(mp),
                        "size": int(mf.get("size") or 0),
                        "exists": bool(mf.get("exists")),
                    })
            handler._json({
                "ok": True,
                "name": item.get("display_name") or item.get("name") or rid,
                "qb_exists": bool(int(item.get("qb_exists") or 0)),
                "qb_name": item.get("name") or "",
                "total_size": int(item.get("total_size") or 0),
                "save_path": srv.to_host_path(save_p) if save_p else "",
                "save_exists": bool(save_p and os.path.exists(save_p)),
                "vault_path": srv.to_host_path(vault_p) if vault_p else "",
                "vault_exists": bool(vault_p and os.path.exists(vault_p)),
                "media_dirs": sorted(media_dirs)[:20],
                "media_count": len(media_files),
                "media_files": media_files[:60],
            })
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/resources":
        st = (qs.get("status") or ["all"])[0]
        site = (qs.get("site") or ["all"])[0]
        kw = (qs.get("q") or [""])[0]
        inc_ign = (qs.get("include_ignored") or [""])[0] in ("1", "true", "yes")
        seed_st = (qs.get("seed") or [""])[0]
        try:
            ledger = srv.resource_ledger.get_default_ledger()
            res = ledger.list_resources(
                status=st,
                site=site,
                q=kw,
                include_ignored=inc_ign,
                seed_state=seed_st,
            )
            try:
                pending_h = [
                    str(x.get("hash") or "").lower()
                    for x in (srv.seedguard.pending_rechecks() or [])
                    if x.get("hash")
                ]
            except Exception:  # noqa: BLE001
                pending_h = []
            res["recheck_pending"] = pending_h
            handler._json(res)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/seed/recheck":
        try:
            handler._json(srv.seedguard.recheck_queue(srv.QB_CLIENT))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/seed/stranded":
        try:
            handler._json(
                srv.seedguard.resume_stranded(
                    srv.QB_CLIENT,
                    dry_run=True,
                    limit=int((qs.get("limit") or ["50"])[0] or 50),
                )
            )
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/seed/health":
        try:
            handler._json(srv.seedguard.health(fresh=(qs.get("fresh") or [""])[0] in ("1", "true", "yes")))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/seed/status":
        out = {"ok": True, "job": srv.seedguard.job_status()}
        try:
            out["bank"] = srv.seedguard.bank_status()
        except Exception as exc:  # noqa: BLE001
            out["bank"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        handler._json(out)
        return True

    return False


def handle_post(handler, path, payload, srv) -> bool:
    """处理 qB、订阅、资源账本、保种守护与分集管理相关的 POST 请求；命中返回 True，否则 False。"""
    if path == "/api/subs/dryrun":
        handler._json(srv.subscribe.dryrun_preview(payload))
        return True

    if path == "/api/subs/read":
        handler._json(srv.subscribe.mark_all_read())
        return True

    if path.startswith("/api/subs/"):
        rest = path[len("/api/subs/"):].strip("/")
        parts = [urllib.parse.unquote(p) for p in rest.split("/") if p]
        if len(parts) == 2 and parts[1] == "check":
            res = srv.subscribe.run_check_for_sub(parts[0], dryrun=False, channel="manual")
            handler._json(res, 200 if res.get("ok") else 400)
            return True
        if len(parts) == 2 and parts[1] == "dryrun":
            res = srv.subscribe.run_check_for_sub(parts[0], dryrun=True, channel="manual")
            handler._json(res, 200 if res.get("ok") else 400)
            return True
        return False

    if path == "/api/qb/prefs":
        try:
            qb_patch = {}
            for mb_key, qb_key in (
                ("dl_limit_mbps", "dl_limit"),
                ("up_limit_mbps", "up_limit"),
                ("alt_dl_limit_mbps", "alt_dl_limit"),
                ("alt_up_limit_mbps", "alt_up_limit"),
            ):
                if mb_key in payload and payload[mb_key] is not None:
                    val = max(0.0, float(payload[mb_key]))
                    qb_patch[qb_key] = int(round(val * 1048576)) if val > 0 else 0
            for int_key in (
                "max_active_downloads",
                "max_active_uploads",
                "max_active_torrents",
                "max_connec",
                "max_connec_per_torrent",
            ):
                if int_key in payload and payload[int_key] is not None:
                    qb_patch[int_key] = max(-1, int(payload[int_key]))
            for bool_key in ("queueing_enabled", "dht", "pex", "lsd", "incomplete_files_ext"):
                if bool_key in payload and payload[bool_key] is not None:
                    qb_patch[bool_key] = bool(payload[bool_key])
            if qb_patch:
                srv.QB_CLIENT.call("/api/v2/app/setPreferences", {"json": json.dumps(qb_patch)})
            if "alt_speed_on" in payload and payload["alt_speed_on"] is not None:
                want_alt = bool(payload["alt_speed_on"])
                cur_alt = (srv.QB_CLIENT.call("/api/v2/transfer/speedLimitsMode") or "0").strip() == "1"
                if want_alt != cur_alt:
                    srv.QB_CLIENT.call("/api/v2/transfer/toggleSpeedLimitsMode", {})
            handler._json({"ok": True, "msg": "qBittorrent 设置已更新并立即生效"})
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": f"更新 qB 配置失败：{type(exc).__name__}: {exc}"}, 502)
        return True

    if path == "/api/qb/fix_iface":
        try:
            handler._json(srv.brush.fix_qb_iface())
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/qb/import/run":
        try:
            items = payload.get("items") if isinstance(payload.get("items"), list) else []
            allow_relocate = bool(payload.get("allow_relocate", True))

            def _on_import_done():
                srv._sub_status_cache_clear()
                try:
                    srv.organizer.backfill_hashes()
                except Exception:  # noqa: BLE001
                    pass

            handler._json(
                srv.qb_importer.start_import(
                    srv.QB_CLIENT,
                    items,
                    allow_relocate=allow_relocate,
                    qb_url=srv.QB_URL,
                    host_disk_roots=srv.HOST_DISK_ROOTS,
                    to_host_path_fn=srv.to_host_path,
                    on_done_fn=_on_import_done,
                )
            )
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/seed/recheck":
        hs = payload.get("hashes")
        if isinstance(hs, str):
            hs = [hs]
        if not isinstance(hs, list) or not hs:
            one = payload.get("hash")
            if not one:
                handler._json({"ok": False, "error": "缺少 hash 或 hashes"}, 400)
                return True
            hs = [one]
        names = payload.get("names") if isinstance(payload.get("names"), dict) else {}
        try:
            res = srv.seedguard.enqueue_recheck(srv.QB_CLIENT, hs, names)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        res["queue"] = srv.seedguard.recheck_queue(srv.QB_CLIENT)
        handler._json(res)
        return True

    if path == "/api/seed/stranded":
        try:
            handler._json(srv.seedguard.resume_stranded(srv.QB_CLIENT, dry_run=not bool(payload.get("apply"))))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/seed/check":
        handler._json(srv.seedguard.start_check())
        return True

    if path == "/api/seed/fix":
        h = str(payload.get("hash") or "").strip().lower()
        act = str(payload.get("action") or "").strip()
        if not h or not act:
            handler._json({"ok": False, "error": "hash 和 action 都要给"}, 400)
            return True
        try:
            res = srv.seedguard.fix(h, act)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        print(f"[find-helper] 种子修复 {act} {h[:8]}：{res.get('msg') or res.get('error')}", flush=True)
        handler._json(res)
        return True

    if path == "/api/seed/bank":
        handler._json(srv.seedguard.bank_sync())
        return True

    if path == "/api/seed/readd":
        h = str(payload.get("hash") or "").strip()
        if not h:
            handler._json({"ok": False, "error": "缺少 hash"}, 400)
            return True
        try:
            handler._json(srv.seedguard.readd(h))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/eps/prio":
        src = (payload.get("src") or "").strip()

        def _ints(key):
            out = []
            for x in (payload.get(key) or []):
                try:
                    out.append(int(x))
                except (TypeError, ValueError):
                    pass
            return out

        add, drop = _ints("add"), _ints("drop")
        if not src or (not add and not drop):
            handler._json({"ok": False, "error": "缺少 src 或集选择"}, 400)
            return True
        rec = srv.organizer.get_entry(src) or {}
        hash_ = (rec.get("hash") or "").lower()
        if not hash_:
            handler._json({"ok": False, "error": "这条记录没有种子 hash（不是 finder 加的？），无法选集"}, 400)
            return True
        try:
            files = srv.QB_CLIENT.files(hash_)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "error": f"qBittorrent 未响应（{type(exc).__name__}），未做任何改动"}, 503)
            return True
        byidx = {f["index"]: f for f in files if f["index"] is not None}
        changed, skipped, added_names = 0, [], []
        failed = []
        missing = []
        for i in add:
            f = byidx.get(i)
            if not f:
                missing.append(i)
                continue
            added_names.append(os.path.basename(f["name"]))
            if (f["priority"] or 0) != 1:
                try:
                    srv.QB_CLIENT.call("/api/v2/torrents/filePrio", {"hash": hash_, "id": str(i), "priority": "1"})
                    changed += 1
                except Exception as exc:  # noqa: BLE001
                    failed.append("%s(%s)" % (os.path.basename(f["name"]), type(exc).__name__))
        for i in drop:
            f = byidx.get(i)
            if not f:
                if i not in missing:
                    missing.append(i)
                continue
            if f["progress"] >= 0.999:
                skipped.append(os.path.basename(f["name"]))
                continue
            if (f["priority"] or 0) != 0:
                try:
                    srv.QB_CLIENT.call("/api/v2/torrents/filePrio", {"hash": hash_, "id": str(i), "priority": "0"})
                    changed += 1
                except Exception as exc:  # noqa: BLE001
                    failed.append("%s(%s)" % (os.path.basename(f["name"]), type(exc).__name__))
        if add and not failed:
            try:
                srv.QB_CLIENT.resume(hash_)
            except Exception:  # noqa: BLE001
                pass
        restored = None
        if added_names:
            try:
                rr = srv.organizer.ep_restore(src, added_names)
                if rr.get("ok"):
                    restored = {"freed": rr.get("freed"), "relinked": rr.get("relinked")}
            except Exception as exc:  # noqa: BLE001
                print(f"[find-helper] 恢复补链失败 {src}: {exc}", flush=True)
        srv.paths_changed()
        _miss_msg = ""
        if missing:
            _miss_msg = (
                "有 %d 个集号在这颗种子里找不到（qB 的文件列表可能已经变了，刷新页面重新选一次）：%s"
                % (len(missing), "、".join(str(x) for x in missing[:5]))
            )
        handler._json({
            "ok": not failed,
            "changed": changed,
            "restored": restored,
            "skipped_done": skipped,
            "failed": failed,
            "missing": missing,
            "missing_msg": _miss_msg,
            "error": (
                "有 %d 个文件没能设置下载优先级（qB 未响应），已保持原状、未恢复下载：%s"
                % (len(failed), "、".join(failed[:3]))
            )
            if failed
            else "",
            "note": (
                "已下载完成的文件不会被取消（取消等于停掉做种），如需从库里移除请用「移出媒体库」"
            )
            if skipped
            else "",
        })
        return True

    if path == "/api/eps/remove":
        src = (payload.get("src") or "").strip()
        names = payload.get("names") or ([payload.get("name")] if payload.get("name") else [])
        names = [s for s in names if isinstance(s, str) and s.strip()]
        if not src or not names:
            handler._json({"ok": False, "error": "缺少 src 或要移除的集"}, 400)
            return True
        try:
            res = srv.organizer.ep_remove(src, names)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        stopped = 0
        if res.get("ok") and payload.get("stop"):
            hash_ = ((srv.organizer.get_entry(src) or {}).get("hash") or "").lower()
            if hash_:
                try:
                    want = {os.path.basename(n) for n in names}
                    for f in srv.QB_CLIENT.files(hash_):
                        if (
                            os.path.basename(f["name"]) in want
                            and f["progress"] < 0.999
                            and (f["priority"] or 0)
                        ):
                            srv.QB_CLIENT.call(
                                "/api/v2/torrents/filePrio",
                                {"hash": hash_, "id": str(f["index"]), "priority": "0"},
                            )
                            stopped += 1
                except Exception as exc:  # noqa: BLE001
                    print(f"[find-helper] 停止下载失败 {src}: {exc}", flush=True)
        res["stopped"] = stopped
        if res.get("ok"):
            srv.paths_changed()
            print(
                f"[find-helper] 集级删除 {len(res.get('removed') or [])} 个文件（{src}），种子保留",
                flush=True,
            )
        handler._json(res)
        return True

    if path == "/api/eps/prune":
        src = (payload.get("src") or "").strip()
        tos = payload.get("tos") or []
        tos = [s for s in tos if isinstance(s, str) and s.strip()]
        if not src or not tos:
            handler._json({"ok": False, "error": "缺少 src 或要摘的文件路径"}, 400)
            return True
        try:
            res = srv.organizer.ep_prune(src, tos)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
            return True
        if res.get("ok"):
            srv.paths_changed()
            print(
                f"[find-helper] 按路径清理 {len(res.get('removed') or [])} 个文件（{src}），记录剩余 {res.get('kept')} 个",
                flush=True,
            )
        handler._json(res)
        return True

    if path == "/api/eps/restore":
        src = (payload.get("src") or "").strip()
        names = payload.get("names") or ([payload.get("name")] if payload.get("name") else [])
        names = [s for s in names if isinstance(s, str) and s.strip()]
        if not src or not names:
            handler._json({"ok": False, "error": "缺少 src 或要恢复的集"}, 400)
            return True
        ready = []
        hash_ = ((srv.organizer.get_entry(src) or {}).get("hash") or "").lower()
        if hash_:
            try:
                want = {os.path.basename(n) for n in names}
                ready = [
                    os.path.basename(f["name"])
                    for f in srv.QB_CLIENT.files(hash_)
                    if os.path.basename(f["name"]) in want and f["progress"] >= 0.999
                ]
            except Exception:  # noqa: BLE001
                ready = []
        try:
            _res = srv.organizer.ep_restore(src, names, ready=ready)
            srv.paths_changed()
            handler._json(_res)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path in ("/api/resources/sync-qb", "/api/resources/scan-disk", "/api/resources/check-pt"):
        _which = path.rsplit("/", 1)[-1]
        _force = bool(payload.get("force"))
        if payload.get("async"):
            _lbl = {
                "sync-qb": "同步 qB 种子",
                "scan-disk": "核对磁盘文件",
                "check-pt": "检查 PT 做种",
                "scan-copies": "核对库内副本",
            }.get(_which, _which)
            job = srv._job_start(
                _which,
                _lbl,
                lambda jid, w=_which, f=_force: srv.Handler._ledger_layer(srv._JobResponder(jid), w, force=f),
            )
            handler._json({"ok": True, "async": True, "job": job})
            return True
        handler._ledger_layer(_which, force=_force)
        return True

    if path == "/api/resources/vault-migrate-all":
        def _do_vault_migrate_all(responder):
            try:
                ledger = srv.resource_ledger.get_default_ledger()
                res = srv.resource_sync.migrate_all_to_vault(
                    ledger,
                    qb_client=srv.QB_CLIENT,
                    organizer_mod=srv.organizer,
                    seedguard_mod=srv.seedguard,
                    progress_cb=lambda m: responder._progress(m),
                )
                responder._json(res, 200 if res.get("ok") else 500)
            except Exception as exc:  # noqa: BLE001
                responder._err(exc)

        if payload.get("async"):
            job = srv._job_start(
                "vault-migrate-all",
                "一键迁入做种锚点",
                lambda jid: _do_vault_migrate_all(srv._JobResponder(jid)),
            )
            handler._json({"ok": True, "async": True, "job": job})
            return True
        _do_vault_migrate_all(handler)
        return True

    if path == "/api/resources/relink-all":
        def _do_relink_all(responder):
            try:
                ledger = srv.resource_ledger.get_default_ledger()
                res = srv.resource_sync.relink_all(
                    ledger,
                    organizer_mod=srv.organizer,
                    progress_cb=lambda m: responder._progress(m),
                )
                responder._json(res, 200)
            except Exception as exc:  # noqa: BLE001
                responder._err(exc)

        if payload.get("async"):
            job = srv._job_start(
                "relink-all",
                "批量换链去重",
                lambda jid: _do_relink_all(srv._JobResponder(jid)),
            )
            handler._json({"ok": True, "async": True, "job": job})
            return True
        _do_relink_all(handler)
        return True

    if path == "/api/resources/sync-all":
        def _do_sync_all(responder):
            t0 = time.time()
            try:
                ledger = srv.resource_ledger.get_default_ledger()
                responder._progress("正在同步 qB 种子…")
                r1 = srv.resource_sync.sync_qb(
                    ledger,
                    srv.QB_CLIENT,
                    seedguard_mod=srv.seedguard,
                    force=bool(payload.get("force")),
                    organizer_mod=srv.organizer,
                )
                responder._progress("正在核对磁盘文件、文件身份与库内副本…")
                r2 = srv.resource_sync.scan_disk(
                    ledger,
                    organizer_mod=srv.organizer,
                    qb_client=srv.QB_CLIENT,
                    seedguard_mod=srv.seedguard,
                )
                dur = int((time.time() - t0) * 1000)
                ok = bool(r1.get("ok")) and bool(r2.get("ok"))
                err = r1.get("error") or r2.get("error") or ""
                responder._json(
                    {
                        "ok": ok,
                        "duration_ms": dur,
                        "qb": r1,
                        "disk": r2,
                        "error": err,
                        "msg": f"全量巡检完成（{dur / 1000:.1f}s）" if ok else err,
                    },
                    200 if ok else 500,
                )
            except Exception as exc:  # noqa: BLE001
                responder._err(exc)

        if payload.get("async"):
            job = srv._job_start(
                "sync-all",
                "一键全量巡检",
                lambda jid: _do_sync_all(srv._JobResponder(jid)),
            )
            handler._json({"ok": True, "async": True, "job": job})
            return True
        _do_sync_all(handler)
        return True

    if path == "/api/resources/act":
        def _do_act(responder, pay):
            try:
                ledger = srv.resource_ledger.get_default_ledger()
                code, body = srv.resource_sync.resource_act(
                    ledger,
                    pay,
                    qb_client=srv.QB_CLIENT,
                    seedguard_mod=srv.seedguard,
                    organizer_mod=srv.organizer,
                )
                responder._json(body, code)
            except Exception as exc:  # noqa: BLE001
                responder._err(exc)

        if payload.get("async"):
            _op_lbl = {
                "relink": "换链去重",
                "fill": "补齐文件",
                "recheck": "排队校验",
                "readd": "重加种子",
                "fix_seeding": "重建会话",
                "restore_files": "补齐缺失文件",
                "ignore_files": "更新忽略状态",
                "migrate_vault": "迁入做种锚点",
                "delete": "移除资源",
            }.get(str(payload.get("op") or ""), "执行资源操作")
            job = srv._job_start(
                "res-act",
                _op_lbl,
                lambda jid, p=dict(payload): _do_act(srv._JobResponder(jid), p),
            )
            handler._json({"ok": True, "async": True, "job": job})
            return True
        _do_act(handler, payload)
        return True

    return False
