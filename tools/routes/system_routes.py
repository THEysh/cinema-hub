# -*- coding: utf-8 -*-
"""系统设置、在线更新、多盘管理、存储/SMART 健康与状态自检（/api/settings*、/api/system/*、/api/disks*、/api/health/*、/api/state/*、/api/fs/browse、/api/doctor）路由处理器。"""

from __future__ import annotations

import json
import os
import time

import tier_guard


def handle_get(handler, path, qs, srv) -> bool:
    """处理系统、设置、磁盘与健康相关的 GET 请求；命中返回 True，否则 False。"""
    if path == "/api/system/version":
        try:
            chk = (qs.get("check") or [""])[0].strip() in ("1", "true", "yes")
            handler._json(srv.updater.version_info(check_if_stale=chk))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/system/update/status":
        try:
            handler._json({
                "ok": True,
                "current_version": srv.updater.current_version(),
                "job": srv.updater.get_update_status(),
            })
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/settings/detect-mode":
        try:
            handler._json(srv.settings_store.detect_deploy_mode())
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/settings":
        try:
            snap = srv.settings_store.public_snapshot(srv.STATE_DIR)
            snap["auth_mode"] = srv._auth_mode()
            snap["d1_root"] = (os.environ.get("D1_ROOT") or "").strip()
            snap["disks"] = [
                {"id": d.get("id"), "label": d.get("label"), "root": d.get("root")}
                for d in (srv.organizer.DISKS or [])
            ]
            handler._json(snap)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/fs/browse":
        try:
            req_p = (qs.get("path") or [""])[0]
            handler._json(srv.settings_store.browse_dirs(req_p, organizer_mod=srv.organizer))
        except PermissionError as exc:
            handler._json({"ok": False, "error": str(exc)}, 403)
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/doctor":
        try:
            force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            deep = (qs.get("deep") or [""])[0] in ("1", "true", "yes")
            handler._json(srv._doctor_report(force=force, deep=deep))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/state/write":
        try:
            handler._json({
                "ok": True,
                "stats": srv.organizer.save_stats(),
                "fsync": bool(srv.organizer.STATE_FSYNC),
                "verify_write": bool(srv.organizer.STATE_VERIFY_WRITE),
                "state_file": srv.organizer.STATE_FILE,
                "sha": srv.organizer.state_sha_status(srv.organizer.STATE_FILE),
                "last_fail": dict(srv.organizer._SAVE_FAIL or {}),
            })
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/state/backups":
        try:
            force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            handler._json(srv._state_backup_status(force=force))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/health/storage":
        try:
            force = (qs.get("force") or [""])[0] in ("1", "true", "yes")
            h = srv.storage_health.storage_health(srv.organizer, force=force)
            h["line"] = srv.storage_health.summary_line(h)
            h["state"] = srv.organizer.state_health()
            handler._json(h)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/state/health":
        try:
            handler._json({"ok": True, **srv.organizer.state_health()})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/disks":
        try:
            dc = srv.brush.disk_choices()
            cfg = srv.disk_manager.load_config(
                srv.organizer.DISKS,
                srv.HOST_DISK_ROOTS,
                state_dir=srv.organizer.STATE_DIR,
                auto_init=True,
            )
            diff = srv.disk_manager.compute_diff(cfg, srv.organizer.DISKS, srv.HOST_DISK_ROOTS)
            cfg_by_id = diff["config_by_id"]
            pend_by_id = diff["pending_by_id"]
            for dk in dc.get("disks") or []:
                did = dk.get("id") or ""
                hr = srv.to_host_path(dk.get("root") or "")
                c = cfg_by_id.get(did)
                dk["host_root"] = hr
                dk["drive"] = (hr[0].upper() if len(hr) >= 2 and hr[1] == ":" else "")
                dk["primary"] = bool((c and c.get("primary")) or did == "d1" or dk.get("root") == "/data")
                dk["mode"] = (c.get("mode") if c else dk.get("mode") or "rw")
                dk["writable"] = dk["mode"] != "ro"
                if c and c.get("label"):
                    dk["label"] = c["label"]
                dk["pending_action"] = pend_by_id.get(did) or ""
                if dk["pending_action"] == "path_change" and c:
                    dk["pending_host_path"] = c.get("host_path") or ""
            dc["pending_disks"] = diff["pending_adds"]
            dc["pending_restart"] = diff["pending_restart"]
            dc["pending_changes"] = diff["pending_changes"]
            dc["apply_cmd"] = ".\\apply-disks.bat"
            dc["media_default"] = srv.organizer.get_media_disk_pref()
            handler._json({"ok": True, **dc})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/disks/impact":
        try:
            did = (qs.get("id") or [""])[0].strip().lower()
            if not did:
                handler._json({"ok": False, "error": "缺少磁盘 id"}, 400)
                return True
            ledger = srv.resource_ledger.get_default_ledger()
            imp = srv.disk_manager.inspect_disk_impact(
                did,
                srv.organizer,
                ledger=ledger,
                qb_client=srv.QB_CLIENT,
                state_dir=srv.organizer.STATE_DIR,
            )
            handler._json({"ok": True, **imp})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/health/smart":
        fp = os.path.join(srv.organizer.STATE_DIR, "smart_health.json")
        if not os.path.isfile(fp):
            handler._json({"ok": True, "available": False, "disks": [], "alerts": []})
            return True
        try:
            with open(fp, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                data = {}
            ack = {}
            ack_fp = os.path.join(srv.organizer.STATE_DIR, "smart_ack.json")
            if os.path.isfile(ack_fp):
                try:
                    with open(ack_fp, "r", encoding="utf-8-sig") as fh2:
                        ack = json.load(fh2) or {}
                except (OSError, ValueError):
                    ack = {}
            for d in (data.get("disks") or []):
                bus = str(d.get("bus") or "")
                crit_t = 75 if bus == "NVMe" else 60
                warn_t = 68 if bus == "NVMe" else 55
                temp = d.get("temp")
                unc = int(d.get("read_err_unc") or 0)
                base = 0
                ent = ack.get(str(d.get("device_id") or ""))
                if isinstance(ent, dict):
                    base = int(ent.get("acked_unc") or 0)
                elif isinstance(ent, (int, float)):
                    base = int(ent)
                if (temp is not None and temp >= crit_t) or str(d.get("health") or "") != "Healthy":
                    d["level"] = "crit"
                elif unc > base:
                    d["level"] = "alert"
                elif temp is not None and temp >= warn_t:
                    d["level"] = "warn"
                elif unc > 0:
                    d["level"] = "handled"
                else:
                    d["level"] = "ok"
            data["ok"] = True
            data["available"] = True
            handler._json(data)
        except Exception as exc:  # noqa: BLE001
            handler._json({"ok": False, "available": False, "error": str(exc), "disks": []})
        return True

    return False


def handle_post(handler, path, payload, srv) -> bool:
    """处理系统、设置、磁盘与健康相关的 POST 请求；命中返回 True，否则 False。"""
    if path == "/api/health/smart/ack":
        try:
            did = str(payload.get("device_id") or "").strip()
            if not did:
                handler._json({"ok": False, "error": "缺少 device_id"}, 400)
                return True
            fp = os.path.join(srv.organizer.STATE_DIR, "smart_health.json")
            unc = 0
            found = False
            if os.path.isfile(fp):
                with open(fp, "r", encoding="utf-8-sig") as fh:
                    cur = json.load(fh) or {}
                for d in (cur.get("disks") or []):
                    if str(d.get("device_id") or "") == did:
                        unc = int(d.get("read_err_unc") or 0)
                        found = True
                        break
            if not found:
                handler._json({"ok": False, "error": "找不到该设备"}, 404)
                return True
            ack_fp = os.path.join(srv.organizer.STATE_DIR, "smart_ack.json")
            ack = {}
            if os.path.isfile(ack_fp):
                try:
                    with open(ack_fp, "r", encoding="utf-8-sig") as fh:
                        ack = json.load(fh) or {}
                except (OSError, ValueError):
                    ack = {}
            ack[did] = {"acked_unc": unc, "acked_at": int(time.time())}
            tmp = ack_fp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(ack, fh, ensure_ascii=False)
            os.replace(tmp, ack_fp)
            handler._json({"ok": True, "acked_unc": unc})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/settings":
        try:
            if tier_guard.is_pin_enabled() and not tier_guard.adult_allowed_for_handler(handler):
                _protected = {"adult_pin", "adult_dir", "adult_default_sub", "jav_scrape"}
                _inc = payload.get("values") if isinstance(payload.get("values"), dict) else payload
                _clr = set(payload.get("clear_secrets") or [])
                if any(k in _inc and str(_inc.get(k) or "").strip() != "" for k in _protected) or (_clr & _protected):
                    handler._json({"ok": False, "error": "当前处于纯净模式，请先解锁 L2 后再修改分级或成人区设置"}, 403)
                    return True
            snap = srv.settings_store.update_settings(payload, srv.STATE_DIR)
            srv.settings_store.apply_to_runtime(srv, srv.organizer, srv.STATE_DIR)
            snap["auth_mode"] = srv._auth_mode()
            extra = None
            if snap.get("auth_changed"):
                if srv._auth_mode() == "account":
                    extra = {"Set-Cookie": srv._cookie_header(srv._session_sig(), handler)}
                elif srv._auth_mode() == "":
                    extra = {"Set-Cookie": srv.AUTH_COOKIE + "=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"}
            handler._send(
                200,
                json.dumps(snap, ensure_ascii=False),
                "application/json; charset=utf-8",
                cache="no-store",
                extra=extra,
            )
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/system/check-update":
        try:
            force = bool(payload.get("force", True))
            handler._json(srv.updater.check_update(force=force))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/system/update":
        try:
            ver = str(payload.get("version") or "").strip() or None
            handler._json(srv.updater.trigger_update(target_version=ver))
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/system/update/cancel":
        try:
            handler._json(srv.updater.cancel_update())
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/settings/test":
        try:
            target = str(payload.get("target") or "").strip().lower()
            draft = payload.get("config") if isinstance(payload.get("config"), dict) else {}
            res = srv.settings_store.test_connection(target, draft=draft, override_state_dir=srv.STATE_DIR)
            handler._json(res, 200)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/settings/detect-qb":
        try:
            hint_url = str(payload.get("hint_url") or "").strip()
            extra_ports = payload.get("ports") if isinstance(payload.get("ports"), list) else None
            res = srv.settings_store.detect_qb_services(
                hint_url=hint_url,
                extra_ports=extra_ports,
                override_state_dir=srv.STATE_DIR,
            )
            handler._json(res)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/settings/sync-qb-path":
        try:
            draft = payload.get("config") if isinstance(payload.get("config"), dict) else {}
            res = srv.settings_store.sync_qb_save_path(draft=draft, override_state_dir=srv.STATE_DIR)
            handler._json(res)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/settings/detect-jellyfin":
        try:
            hint_url = str(payload.get("hint_url") or "").strip()
            extra_ports = payload.get("ports") if isinstance(payload.get("ports"), list) else None
            res = srv.settings_store.detect_jellyfin_services(
                hint_url=hint_url,
                extra_ports=extra_ports,
                override_state_dir=srv.STATE_DIR,
            )
            handler._json(res)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/settings/detect-proxy":
        try:
            handler._json(srv.settings_store.detect_local_proxies())
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/disks/default":
        try:
            want = str(payload.get("disk") or "auto").strip().lower()
            if want != "auto" and not srv.disk_manager.is_disk_writable(want, state_dir=srv.organizer.STATE_DIR):
                handler._json({"ok": False, "error": f"{want.upper()} 当前已设为只读（停止写入），请先恢复写入"}, 400)
                return True
            saved = srv.organizer.set_media_disk_pref(want)
            lbl = (
                "自动选盘"
                if saved == "auto"
                else f"{saved}（{srv.to_host_path((srv.organizer.disk_by_id(saved) or {}).get('root') or '')}）"
            )
            handler._json({"ok": True, "media_default": saved, "msg": f"默认下载盘已切换为：{lbl}"})
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/disks/add":
        try:
            hp = str(payload.get("host_path") or "").strip()
            lbl = str(payload.get("label") or "").strip()
            mode = str(payload.get("mode") or "rw").strip().lower()
            entry = srv.disk_manager.add_disk(
                hp,
                label=lbl,
                mode=mode,
                running_disks=srv.organizer.DISKS,
                host_roots=srv.HOST_DISK_ROOTS,
                state_dir=srv.organizer.STATE_DIR,
            )
            handler._json({
                "ok": True,
                "disk": entry,
                "pending_restart": True,
                "msg": f"已添加 {entry['id'].upper()}（{entry['host_path']} → {entry['mount']}），请运行 apply-disks.bat 重启生效",
            })
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/disks/update":
        try:
            did = str(payload.get("id") or "").strip().lower()
            lbl = payload.get("label") if "label" in payload else None
            mode = payload.get("mode") if "mode" in payload else None
            hp = payload.get("host_path") if "host_path" in payload else None
            entry, needs_restart = srv.disk_manager.update_disk(
                did,
                label=lbl,
                mode=mode,
                host_path=hp,
                running_disks=srv.organizer.DISKS,
                host_roots=srv.HOST_DISK_ROOTS,
                state_dir=srv.organizer.STATE_DIR,
            )
            if entry.get("mode") == "ro" and srv.organizer.get_media_disk_pref() == did:
                srv.organizer.set_media_disk_pref("auto")
            if needs_restart:
                msg = f"已更新 {did.upper()} 宿主路径为 {entry['host_path']}，请运行 apply-disks.bat 重启生效"
            elif mode is not None:
                msg = f"{did.upper()} 已切换为{'只读（停止写入）' if entry['mode'] == 'ro' else '正常读写'}（立即生效）"
            else:
                msg = f"已更新 {did.upper()} 显示名称"
            handler._json({"ok": True, "disk": entry, "pending_restart": needs_restart, "msg": msg})
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/disks/remove":
        try:
            did = str(payload.get("id") or "").strip().lower()
            purge = bool(payload.get("purge_records"))
            delete_qb = bool(payload.get("delete_qb", True)) if purge else False
            purge_stats = {}
            if purge:
                ledger = srv.resource_ledger.get_default_ledger()
                purge_stats = srv.disk_manager.purge_disk_records(
                    did,
                    srv.organizer,
                    ledger=ledger,
                    qb_client=srv.QB_CLIENT,
                    delete_qb=delete_qb,
                    state_dir=srv.organizer.STATE_DIR,
                )
            removed = srv.disk_manager.remove_disk(
                did,
                running_disks=srv.organizer.DISKS,
                host_roots=srv.HOST_DISK_ROOTS,
                state_dir=srv.organizer.STATE_DIR,
            )
            if srv.organizer.get_media_disk_pref() == did:
                srv.organizer.set_media_disk_pref("auto")
            extra = ""
            if purge:
                extra = (
                    f"（已清理 qB 种子 {purge_stats.get('qb_deleted', 0)} 个、"
                    f"库记录 {purge_stats.get('media_removed', 0)} 条、"
                    f"账本 {purge_stats.get('ledger_removed', 0)} 条）"
                )
            handler._json({
                "ok": True,
                "removed": removed,
                "purge": purge_stats,
                "pending_restart": True,
                "msg": f"已标记移除 {did.upper()}{extra}，请运行 apply-disks.bat 重启以解除挂载",
            })
        except ValueError as exc:
            handler._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    if path == "/api/disks/revert":
        try:
            srv.disk_manager.revert_pending(
                srv.organizer.DISKS,
                srv.HOST_DISK_ROOTS,
                state_dir=srv.organizer.STATE_DIR,
            )
            handler._json({"ok": True, "msg": "已撤销未生效的磁盘增删/路径更改"})
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True

    return False
