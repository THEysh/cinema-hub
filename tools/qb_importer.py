# -*- coding: utf-8 -*-
"""qBittorrent 存量已完成种子一键导入片库引擎（零断种、零双倍空间）。

核心设计：
  1. 扫描 qB 全量已完成种子（progress >= 99.9%），自动排除：
     - tag=brush 刷流种
     - 已在 organized.json 入库的种子（按 hash / 路径 / 条目名去重）
     - 明显不含视频文件的非影视种子
  2. 对每条种子做路径可达性与同盘体检：
     - ready:               容器内可直接访问且落在已挂载盘（organizer.DISKS）内 → 原地同盘硬链接入库
     - same_drive_relocate: 与已挂载盘在同一块物理盘（如 I:\\PT vs D1_ROOT=I:\\lib）→ 可选调 qB setLocation 同盘秒移后入库
     - cross_disk:          在未挂载的其它盘上 → 提示去「存储与硬盘」挂载为 D2 盘后再原地硬链接入库
  3. 后台异步批量导入，提供实时进度与逐条结果明细，绝不阻塞 HTTP 主线程。
"""

import json
import os
import re
import threading
import time
import urllib.parse

import organizer

_LOCK = threading.Lock()

_JOB = {
    "running": False,
    "job_id": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "total": 0,
    "done": 0,
    "ok_count": 0,
    "skip_count": 0,
    "fail_count": 0,
    "current_name": "",
    "results": [],
    "error": "",
}

_JAV_CODE_RE = re.compile(r"\b(?:FC2-?PPV-?\d{5,7}|[A-Z]{2,6}-\d{3,5})\b", re.I)
_TV_HINT_RE = re.compile(
    r"(?:\bS\d{1,2}E\d{1,3}\b|\bS\d{1,2}\b|\bSeason\s*\d+\b|第\s*[0-9一二三四五六七八九十]+\s*[季集话話]|全\s*\d+\s*[集话話]|\bEP?\d{2,3}\b|\bComplete\b)",
    re.I,
)
_ADULT_HINT_RE = re.compile(r"(?:adult|av|jav|色情|成人|無碼|无码|有码|步兵|骑兵|麻豆|91|porn)", re.I)
_NON_VIDEO_EXT = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".exe", ".msi", ".dmg", ".pkg", ".apk",
    ".flac", ".mp3", ".wav", ".ape", ".alac", ".aac", ".ogg", ".m4a", ".dsf",
    ".pdf", ".epub", ".mobi", ".azw3", ".cbz", ".cbr", ".txt", ".nfo", ".srt", ".ass",
}


def _norm_p(p):
    return str(p or "").strip().replace("\\", "/").rstrip("/")


def _win_drive(p):
    """提取 Windows 盘符小写（如 'I:/PT/foo' -> 'i'），非 Windows 路径返回 ''。"""
    s = _norm_p(p)
    if len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        return s[0].lower()
    return ""


def _disk_map_entries(host_disk_roots):
    """返回 [(disk_dict, container_root, host_root, win_drive), ...]，按前缀长度倒序。"""
    out = []
    for idx, d in enumerate(organizer.DISKS):
        c_root = _norm_p(d.get("root") or "")
        if not c_root:
            continue
        h_root = _norm_p(host_disk_roots[idx]) if idx < len(host_disk_roots) else ""
        drv = _win_drive(h_root) or _win_drive(c_root)
        out.append({
            "disk": d,
            "id": str(d.get("id") or f"d{idx + 1}"),
            "label": str(d.get("label") or f"D{idx + 1}"),
            "c_root": c_root,
            "h_root": h_root,
            "drive": drv,
        })
    out.sort(key=lambda x: -len(x["c_root"]))
    return out


def _match_container_disk(c_path, entries):
    """若路径位于某块已挂载盘容器根下，返回对应 entry，否则 None。"""
    np = _norm_p(c_path)
    low = np.lower()
    for ent in entries:
        cr = ent["c_root"]
        cl = cr.lower()
        if low == cl or low.startswith(cl + "/"):
            return ent
    return None


def _host_to_container_if_mapped(raw_path, entries):
    """如果 raw_path 仍是宿主机路径（如 I:/lib/old/x），尝试按 host_disk_roots 映射成容器路径。"""
    np = _norm_p(raw_path)
    low = np.lower()
    for ent in sorted(entries, key=lambda x: -len(x["h_root"])):
        hr = ent["h_root"]
        if not hr:
            continue
        hl = hr.lower()
        if low == hl:
            return ent["c_root"], ent
        if low.startswith(hl + "/"):
            return ent["c_root"] + np[len(hr):], ent
    return np, None


def _infer_category(name, qb_cat=""):
    """轻量本地分类预判：返回 'movies' | 'tv' | 'adult'。"""
    cat_l = str(qb_cat or "").strip().lower()
    if cat_l in ("adult", "av", "jav", "18+", "成人"):
        return "adult"
    if cat_l in ("tv", "anime", "series", "剧集", "番剧", "动漫"):
        return "tv"
    if cat_l in ("movies", "movie", "film", "电影"):
        return "movies"
    nm = str(name or "")
    if _JAV_CODE_RE.search(nm) or _ADULT_HINT_RE.search(nm):
        return "adult"
    if _TV_HINT_RE.search(nm):
        return "tv"
    return "movies"


def _has_video_hint(c_path, name, exists_on_disk):
    """判断该种子是否可能包含视频文件（快速过滤明显音频/软件/电子书种子）。"""
    ext = os.path.splitext(str(c_path or name or ""))[1].lower()
    if ext in organizer.VIDEO_EXT:
        return True
    if ext in _NON_VIDEO_EXT and (not exists_on_disk or os.path.isfile(c_path)):
        return False
    if exists_on_disk:
        if os.path.isfile(c_path):
            return ext in organizer.VIDEO_EXT
        if os.path.isdir(c_path):
            # 最多扫 400 个文件即可快速判断是否含视频，避免大目录卡顿
            checked = 0
            for _dp, _ds, fns in os.walk(c_path):
                for fn in fns:
                    checked += 1
                    if os.path.splitext(fn)[1].lower() in organizer.VIDEO_EXT:
                        return True
                    if checked >= 400:
                        return True
            return False
    return True


def _existing_imported_sets():
    """返回已入库的 (hash_set, src_set, path_set)。"""
    hashes, srcs, paths = set(), set(), set()
    try:
        hmap = organizer.organized_hash_map() or {}
        for h in hmap:
            if h:
                hashes.add(str(h).strip().lower())
    except Exception:      # noqa: BLE001
        pass
    try:
        with organizer._lock:
            org = dict((organizer._state or {}).get("organized") or {})
        for k, rec in org.items():
            if not isinstance(rec, dict) or not rec.get("ok", True):
                continue
            if k:
                paths.add(_norm_p(k).lower())
            if rec.get("src"):
                srcs.add(str(rec["src"]).strip())
            if rec.get("hash"):
                hashes.add(str(rec["hash"]).strip().lower())
    except Exception:      # noqa: BLE001
        pass
    return hashes, srcs, paths


def _qb_relocate_target(ent, qb_url):
    """计算 qB setLocation 目标下载目录（宿主机 qB 用宿主机路径，容器 qB 用容器路径）。"""
    qb_host = (urllib.parse.urlparse(qb_url or "").hostname or "").lower()
    if qb_host != "qbittorrent" and ent["h_root"]:
        base = ent["h_root"].rstrip("/") + "/downloads"
        if ent["drive"]:
            return base.replace("/", "\\")
        return base
    return ent["c_root"].rstrip("/") + "/downloads"


def _group_dir_of(raw_save_path, host_path):
    """展示用的来源目录分组键。"""
    p = str(raw_save_path or "").strip()
    if not p:
        p = os.path.dirname(str(host_path or "").strip())
    return p.rstrip("\\/") or p


def preview(qb_client, qb_url="", host_disk_roots=None, to_host_path_fn=None):
    """扫描 qB 全量已完成种子并返回导入预演报告。"""
    if not qb_client:
        return {"ok": False, "error": "qBittorrent 未配置"}
    try:
        raw = qb_client.call("/api/v2/torrents/info")
        rows = json.loads(raw or "[]") if isinstance(raw, str) else (raw or [])
    except Exception as exc:      # noqa: BLE001
        return {"ok": False, "error": f"读取 qB 种子列表失败：{type(exc).__name__}: {exc}"}
    if not isinstance(rows, list):
        return {"ok": False, "error": "qB 返回的种子列表格式异常"}

    entries = _disk_map_entries(host_disk_roots or [])
    imp_hashes, imp_srcs, imp_paths = _existing_imported_sets()

    total_completed = 0
    already_imported = 0
    skipped_brush = 0
    skipped_non_video = 0
    items = []
    groups_map = {}

    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            prog = float(r.get("progress") or 0)
        except (TypeError, ValueError):
            prog = 0.0
        if prog < 0.999:
            continue
        total_completed += 1

        h = str(r.get("hash") or "").strip().lower()
        name = str(r.get("name") or "").strip()
        if not h or not name:
            continue

        tags_raw = str(r.get("tags") or "")
        tag_set = {t.strip().lower() for t in tags_raw.split(",") if t.strip()}
        if "brush" in tag_set:
            skipped_brush += 1
            continue

        save_p = str(r.get("save_path") or "").strip()
        content_p = str(r.get("content_path") or "").strip()
        if not content_p and save_p:
            content_p = _norm_p(save_p) + "/" + name

        # 跳过本系统内部目录：.seed_vault（保种锚点仓库）与 brush 目录（即便摘了 tag 也不误导）
        path_check_l = (_norm_p(save_p) + "/" + _norm_p(content_p)).lower()
        if "/.seed_vault/" in path_check_l or path_check_l.endswith("/.seed_vault"):
            already_imported += 1
            continue
        if "/brush/" in path_check_l or path_check_l.endswith("/brush"):
            skipped_brush += 1
            continue

        c_path, mapped_ent = _host_to_container_if_mapped(content_p, entries)
        if not mapped_ent:
            mapped_ent = _match_container_disk(c_path, entries)

        base_name = os.path.basename(_norm_p(c_path)) or name
        if (
            h in imp_hashes
            or base_name in imp_srcs
            or name in imp_srcs
            or _norm_p(c_path).lower() in imp_paths
        ):
            already_imported += 1
            continue

        # 判断路径可达性与同盘关系
        exists_on_disk = bool(mapped_ent and os.path.exists(c_path))
        if mapped_ent and exists_on_disk:
            status = "ready"
            disk_id = mapped_ent["id"]
            disk_label = mapped_ent["label"]
            reloc_target = ""
        else:
            # 检查是否与某块已挂载盘同盘符（Windows 同盘如 I:\PT vs D1_ROOT=I:\lib）
            src_drv = _win_drive(content_p) or _win_drive(save_p)
            same_ent = None
            if src_drv:
                for ent in entries:
                    if ent["drive"] == src_drv:
                        same_ent = ent
                        break
            if same_ent:
                status = "same_drive_relocate"
                disk_id = same_ent["id"]
                disk_label = same_ent["label"]
                reloc_target = _qb_relocate_target(same_ent, qb_url)
            else:
                status = "cross_disk"
                disk_id = ""
                disk_label = ""
                reloc_target = ""

        if not _has_video_hint(c_path, name, exists_on_disk):
            skipped_non_video += 1
            continue

        host_display = to_host_path_fn(c_path) if (to_host_path_fn and mapped_ent) else content_p
        save_display = to_host_path_fn(save_p) if (to_host_path_fn and _match_container_disk(save_p, entries)) else save_p
        gdir = _group_dir_of(save_display, host_display)
        qb_cat = str(r.get("category") or "").strip()
        sug_cat = _infer_category(name, qb_cat)
        sz = int(r.get("size") or r.get("total_size") or 0)

        item = {
            "hash": h,
            "name": name,
            "size": sz,
            "save_path": save_p,
            "content_path": c_path,
            "host_path": host_display,
            "group_dir": gdir,
            "status": status,
            "disk_id": disk_id,
            "disk_label": disk_label,
            "relocate_target_host": reloc_target,
            "suggested_cat": sug_cat,
            "qb_category": qb_cat,
            "tags": tags_raw,
        }
        items.append(item)

        gk = (gdir, status)
        g = groups_map.get(gk)
        if not g:
            g = {"dir": gdir, "status": status, "count": 0, "size": 0, "disk_id": disk_id, "disk_label": disk_label}
            groups_map[gk] = g
        g["count"] += 1
        g["size"] += sz

    order = {"ready": 0, "same_drive_relocate": 1, "cross_disk": 2}
    items.sort(key=lambda x: (order.get(x["status"], 9), -x["size"], x["name"].lower()))
    groups = sorted(groups_map.values(), key=lambda x: (order.get(x["status"], 9), -x["count"]))

    summary = {
        "ready": sum(1 for x in items if x["status"] == "ready"),
        "same_drive_relocate": sum(1 for x in items if x["status"] == "same_drive_relocate"),
        "cross_disk": sum(1 for x in items if x["status"] == "cross_disk"),
    }
    return {
        "ok": True,
        "total_completed": total_completed,
        "already_imported": already_imported,
        "skipped_brush": skipped_brush,
        "skipped_non_video": skipped_non_video,
        "items": items,
        "summary": summary,
        "groups": groups,
    }


def _bind_hash_for_rec(rec, h):
    """确保入库记录里写入对应 qB hash，方便片库与资源巡检双向联动。"""
    if not h or not isinstance(rec, dict):
        return
    try:
        with organizer._lock:
            org = (organizer._state or {}).get("organized") or {}
            changed = False
            for _k, v in org.items():
                if v is rec or (isinstance(v, dict) and v.get("src") == rec.get("src") and not v.get("hash")):
                    v["hash"] = h
                    changed = True
            if changed:
                organizer._save_state()
    except Exception:      # noqa: BLE001
        pass


def _wait_relocated_path(qb_client, h, entries, timeout=10.0, step=0.4):
    """等待 qB setLocation 完成同盘移动，返回新的容器内 content_path（超时返回空串）。"""
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        try:
            raw = qb_client.call(f"/api/v2/torrents/info?hashes={h}")
            rows = json.loads(raw or "[]") if isinstance(raw, str) else (raw or [])
            if rows and isinstance(rows[0], dict):
                cp = str(rows[0].get("content_path") or "").strip()
                c_path, ent = _host_to_container_if_mapped(cp, entries)
                if not ent:
                    ent = _match_container_disk(c_path, entries)
                if ent and os.path.exists(c_path):
                    return c_path
        except Exception:      # noqa: BLE001
            pass
        if time.time() >= deadline:
            return ""
        time.sleep(min(step, max(0.0, deadline - time.time())))


def start_import(
    qb_client,
    selected_items,
    allow_relocate=True,
    qb_url="",
    host_disk_roots=None,
    to_host_path_fn=None,
    on_done_fn=None,
):
    """启动后台异步批量导入任务。selected_items: [{'hash': '...', 'cat': 'movies'|'tv'|'adult'}]。"""
    if not qb_client:
        return {"ok": False, "error": "qBittorrent 未配置"}
    if not isinstance(selected_items, list) or not selected_items:
        return {"ok": False, "error": "请先勾选至少 1 个待导入的种子"}

    want_map = {}
    for x in selected_items:
        if isinstance(x, dict) and x.get("hash"):
            h = str(x["hash"]).strip().lower()
            cat = str(x.get("cat") or "").strip().lower()
            if cat not in ("movies", "tv", "adult"):
                cat = ""
            want_map[h] = cat
    if not want_map:
        return {"ok": False, "error": "未提供有效的种子 hash"}

    with _LOCK:
        if _JOB["running"]:
            return {"ok": False, "error": "已有存量导入任务正在后台运行，请稍候"}

    prev = preview(qb_client, qb_url=qb_url, host_disk_roots=host_disk_roots, to_host_path_fn=to_host_path_fn)
    if not prev.get("ok"):
        return prev

    plan = []
    for it in prev["items"]:
        h = it["hash"]
        if h in want_map:
            it_copy = dict(it)
            it_copy["target_cat"] = want_map[h] or it["suggested_cat"]
            plan.append(it_copy)

    if not plan:
        return {"ok": False, "error": "所选种子已入库或已不在 qB 列表中"}

    job_id = f"qbimp-{int(time.time() * 1000)}"
    entries = _disk_map_entries(host_disk_roots or [])

    with _LOCK:
        _JOB.update({
            "running": True,
            "job_id": job_id,
            "started_at": time.time(),
            "finished_at": 0.0,
            "total": len(plan),
            "done": 0,
            "ok_count": 0,
            "skip_count": 0,
            "fail_count": 0,
            "current_name": "",
            "results": [],
            "error": "",
        })

    def _worker():
        ok_n = 0
        try:
            for item in plan:
                h = item["hash"]
                nm = item["name"]
                cat = item["target_cat"]
                st = item["status"]
                with _LOCK:
                    _JOB["current_name"] = nm

                res_row = {"hash": h, "name": nm, "cat": cat, "status": "ok", "msg": ""}
                try:
                    c_path = item["content_path"]
                    if st == "cross_disk":
                        res_row["status"] = "skip"
                        res_row["msg"] = "所在磁盘未挂载到容器，请先在「存储与硬盘」添加该盘后再导入"
                    elif st == "same_drive_relocate":
                        if not allow_relocate:
                            res_row["status"] = "skip"
                            res_row["msg"] = "位于数据盘目录外，未开启「同盘秒移」已跳过"
                        else:
                            loc = item.get("relocate_target_host") or ""
                            if not loc:
                                res_row["status"] = "fail"
                                res_row["msg"] = "无法计算同盘目标下载目录"
                            else:
                                qb_client.call("/api/v2/torrents/setLocation", {"hashes": h, "location": loc})
                                moved_path = _wait_relocated_path(qb_client, h, entries, timeout=12.0)
                                if not moved_path:
                                    res_row["status"] = "fail"
                                    res_row["msg"] = "qB 同盘移动超时或容器内未见到目标文件，请稍后重试"
                                else:
                                    c_path = moved_path

                    if res_row["status"] == "ok":
                        rec = organizer.organize_entry(c_path, cat, infer_kind=True)
                        if isinstance(rec, dict) and rec.get("ok", True):
                            _bind_hash_for_rec(rec, h)
                            ok_n += 1
                            res_row["msg"] = f"已同盘硬链接入库 → {rec.get('category') or cat}"
                        else:
                            res_row["status"] = "skip"
                            res_row["msg"] = "内容已入库过或未检测到有效视频文件"
                except Exception as exc:      # noqa: BLE001
                    res_row["status"] = "fail"
                    res_row["msg"] = f"{type(exc).__name__}: {exc}"

                with _LOCK:
                    _JOB["done"] += 1
                    if res_row["status"] == "ok":
                        _JOB["ok_count"] += 1
                    elif res_row["status"] == "skip":
                        _JOB["skip_count"] += 1
                    else:
                        _JOB["fail_count"] += 1
                    _JOB["results"].append(res_row)
            if ok_n > 0 and on_done_fn:
                try:
                    on_done_fn()
                except Exception:      # noqa: BLE001
                    pass
        except Exception as exc:      # noqa: BLE001
            with _LOCK:
                _JOB["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            with _LOCK:
                _JOB["running"] = False
                _JOB["current_name"] = ""
                _JOB["finished_at"] = time.time()

    threading.Thread(target=_worker, name="qb-importer", daemon=True).start()
    return {"ok": True, "job_id": job_id, "total": len(plan)}


def status():
    with _LOCK:
        snap = dict(_JOB)
        snap["results"] = list(_JOB["results"])
    return snap
