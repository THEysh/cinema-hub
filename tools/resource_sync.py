"""资源账本同步与操作引擎（L1 qB 同步 / L2 磁盘核对 / L3 PT 做种检查 / 统一动作）。

将原本耦合在 server.py 里的检查与修复逻辑抽离为独立模块，便于：
  1. 毫秒级读路径：GET /api/resources 只读 SQLite，不阻塞
  2. 分层异步/按需刷新：L1（qB，~0.5s）、L2（磁盘，按需）、L3（PT，按需）
  3. 安全写路径：所有重校验强制走 seedguard.request_recheck() 排队，避免拖垮 /data 挂载盘
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import file_vault as fv
import resource_ledger as rl


# ---------------------------------------------------------------- 做种健康度三源取证
# 背景（docs/PROBE-MTEAM-SEEDING.md）：M-Team 的 API key 只能查公共种子元数据，
# `/api/member/*` 一律 Access Denied，站方没有「我的做种」接口。所以「站方是否在
# 统计我的上传」只能从**客户端侧证据**推断，四类证据：
#   ① 本地：progress==1 且 state 属于做种态
#   ② 汇报：last_activity 够新 + tracker status == ok
#   ③ 增量：uploaded 相对上一轮检查的增长（>0 说明站方确实在计数）
#   ④ 种群：tracker 报的 num_incomplete（还有人在要 → 零上传就不是"没人要"）
SEED_STALE_HOURS = float(os.environ.get("SEED_STALE_HOURS") or "6")
SEED_NOUP_HOURS = float(os.environ.get("SEED_NOUP_HOURS") or "24")

# qB 的做种态（含强制/排队/校验中）；暂停态不算在做种
# L1 增量同步（迭代 B3）：每个种子每次都要拉 2 个 qB 接口（trackers + files），
# 35 个种子就是 70 次 HTTP；实测一次同步 10.8s 全花在这。
# 种子清单（`/torrents/info`）一秒就能拿到，所以用「清单里的签名」判要不要重拉：
# 签名没变（状态/进度/上传量/落点都没动）就复用上一次的 trackers + files。
# TTL 兜底：tracker 状态可能在我们看不到的情况下变化，最多 60 秒强制重拉一次。
SYNC_DETAIL_SEC = float(os.environ.get("SYNC_QB_CACHE_SEC") or "60")
_SYNC_DETAIL: Dict[str, Any] = {"cache": {}, "lock": threading.Lock()}


def _torrent_sig(t: Dict[str, Any]) -> Tuple:
    """种子在「清单」里能被看到的那些字段的签名。

    只放**会改变 tracker/files 结果**的字段：状态、进度、上传量、落点、
    大小、加入时间。改名也算（换目录），所以带上 name。
    """
    return (
        str(t.get("state") or ""),
        round(float(t.get("progress") or 0.0), 4),
        int(t.get("uploaded") or 0),
        int(t.get("size") or 0),
        str(t.get("save_path") or ""),
        str(t.get("content_path") or ""),
        str(t.get("name") or ""),
        int(t.get("added_on") or 0),
    )


def _qb_json(qb_client: Any, path: str, default: Any) -> Any:
    try:
        raw = qb_client.call(path) or ""
        data = json.loads(raw) if isinstance(raw, str) else (raw or default)
        return data if isinstance(data, type(default)) else default
    except Exception:                       # noqa: BLE001  取不到就当空
        return default


def _detail_cached(qb_client: Any, h: str, sig: Tuple, force: bool = False) -> Tuple[Any, List[str], bool]:
    """返回 (trackers, 文件相对路径列表, 是否命中缓存)。命中就不打 qB。"""
    if not force:
        with _SYNC_DETAIL["lock"]:
            hit = _SYNC_DETAIL["cache"].get(h)
            if hit and hit.get("sig") == sig and time.time() - float(hit.get("at") or 0) < SYNC_DETAIL_SEC:
                return hit.get("trs") or [], list(hit.get("files") or []), True
    trs = _qb_json(qb_client, "/api/v2/torrents/trackers?hash=" + h, [])
    if not isinstance(trs, list):
        trs = []
    raw_files = _qb_json(qb_client, "/api/v2/torrents/files?hash=" + h, [])
    files = [str(f.get("name") or "") for f in raw_files if isinstance(f, dict) and f.get("name")]
    skipped = sum(1 for f in raw_files if isinstance(f, dict) and int(f.get("priority") or 0) == 0)
    with _SYNC_DETAIL["lock"]:
        _SYNC_DETAIL["cache"][h] = {
            "sig": sig, "trs": trs, "files": files, "skipped": skipped, "at": time.time(),
        }
    return trs, files, False


def _detail_prune(live: set) -> None:
    """清单里已经没有的种子，缓存也一起扔掉（别无限长）。"""
    with _SYNC_DETAIL["lock"]:
        for h in [k for k in _SYNC_DETAIL["cache"] if k not in live]:
            _SYNC_DETAIL["cache"].pop(h, None)


_QB_SEED_STATES = {"stalledUP", "uploading", "forcedUP", "queuedUP", "checkingUP"}
# healthy = 有上传增量（站方确实在计数）；idle = 在做种、汇报正常但没人来要（零上传属正常）。
# ★ 实盘教训：一开始拿 qB 的 `last_activity` 当「汇报是否新鲜」，结果 30 条全被判
#   no_report —— 因为 last_activity 记的是「最后一次有数据流动」，空闲做种的种子
#   几天不动是常态，**不代表没汇报**。汇报正常与否只有 tracker status 说得准。
SEED_STATES = ("healthy", "idle", "no_report", "no_upload", "not_seeding", "unknown")


def _human_age(sec: Any) -> str:
    try:
        sec = int(sec)
    except (TypeError, ValueError):
        return "未知"
    if sec < 60:
        return "%d 秒" % sec
    if sec < 3600:
        return "%d 分钟" % (sec // 60)
    if sec < 86400:
        return "%.1f 小时" % (sec / 3600.0)
    return "%.1f 天" % (sec / 86400.0)


def _human_size(n: Any) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit, div in (("TB", 1024 ** 4), ("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if abs(n) >= div:
            return "%.1f %s" % (n / div, unit)
    return "%d B" % int(n)


def _seed_evidence(
    tor: Optional[Dict[str, Any]],
    prev: Optional[Dict[str, Any]],
    tracker_ok: bool,
    tracker_msg: str,
    now: int,
    stale_hours: float = None,
    noup_hours: float = None,
) -> Tuple[str, str, Dict[str, Any]]:
    """三源取证 → (seed_state, 人话原因, 要落库的字段)。

    保守原则：证据不足就说 unknown，**绝不**在没有证据时说 healthy。
    """
    stale_hours = SEED_STALE_HOURS if stale_hours is None else stale_hours
    noup_hours = SEED_NOUP_HOURS if noup_hours is None else noup_hours
    out: Dict[str, Any] = {"seed_checked_at": int(now)}

    if not tor:
        return ("not_seeding", "种子不在 qB 中，未做种",
                dict(out, seed_state="not_seeding", seed_uploaded=0,
                     seed_last_activity=0, seed_num_complete=-1,
                     seed_num_incomplete=-1, seed_delta_bytes=-1))

    prog = float(tor.get("progress") or 0.0)
    qb_state = str(tor.get("state") or "")
    uploaded = int(tor.get("uploaded") or 0)
    last_activity = int(tor.get("last_activity") or 0)
    ncomp = int(tor.get("num_complete") if tor.get("num_complete") is not None else -1)
    ninc = int(tor.get("num_incomplete") if tor.get("num_incomplete") is not None else -1)
    base = dict(out, seed_uploaded=uploaded, seed_last_activity=last_activity,
                seed_num_complete=ncomp, seed_num_incomplete=ninc)

    if qb_state in rl.QB_TRANSITIONAL_STATES:
        return ("unknown", "qB 正在校验/移动路径（%.1f%%），完成后自动恢复做种" % (prog * 100),
                dict(base, seed_state="unknown", seed_delta_bytes=-1))
    if prog < 0.9999:
        return ("not_seeding", "文件未下载完整（%.1f%%），不可能在做种" % (prog * 100),
                dict(base, seed_state="not_seeding", seed_delta_bytes=-1))
    if qb_state not in _QB_SEED_STATES:
        return ("not_seeding", "qB 状态 %s，不在做种" % (qb_state or "未知"),
                dict(base, seed_state="not_seeding", seed_delta_bytes=-1))

    # ② 汇报活动
    age = (now - last_activity) if last_activity else None
    if not tracker_ok:
        why = "tracker 未确认做种" + ("（%s）" % tracker_msg if tracker_msg else "")
        return ("no_report", why, dict(base, seed_state="no_report", seed_delta_bytes=-1))

    # ③ 上传增量（与上一轮比对；上一轮没有数就只能等）
    prev_at = int((prev or {}).get("seed_checked_at") or 0)
    prev_up = (prev or {}).get("seed_uploaded")
    if not prev_at or prev_up is None:
        return ("unknown", "首轮取证：已确认在做种%s，等下一轮比对上传量"
                % (("（最后活动 %s前）" % _human_age(age)) if age is not None else ""),
                dict(base, seed_state="unknown", seed_delta_bytes=-1,
                     seed_change_at=int(now)))
    delta = uploaded - int(prev_up)
    change_at = int((prev or {}).get("seed_change_at") or 0) or prev_at
    if delta > 0:
        return ("healthy", "上传有增长（+%s），站方在计数" % _human_size(delta),
                dict(base, seed_state="healthy", seed_delta_bytes=delta,
                     seed_change_at=int(now)))
    idle_why = "在做种、tracker 正常，无人在排队"
    if age is not None:
        idle_why += "（最后活动 %s前）" % _human_age(age)
    if ninc <= 0:
        return ("idle", idle_why,
                dict(base, seed_state="idle", seed_delta_bytes=0,
                     seed_change_at=change_at))
    # 大站红海兜底：tracker 正常且做种人数远多于下载人数（≥20 人做种且种/下比 ≥5:1），
    # 家宽抢不到大盒子的上传属正常现象，归为 idle 而非误报 no_upload（做种异常）。
    if ncomp >= 20 and ncomp >= ninc * 5:
        crowd_why = "在做种、tracker 正常（%d 人做种抢 %d 人下载，属正常竞争）" % (ncomp, ninc)
        return ("idle", crowd_why,
                dict(base, seed_state="idle", seed_delta_bytes=0,
                     seed_change_at=change_at))
    silent = now - change_at
    if silent >= noup_hours * 3600:
        return ("no_upload",
                "有 %d 人在排队，但已 %s 没有上传增长（端口/tracker/被标记未完成？）"
                % (ninc, _human_age(silent)),
                dict(base, seed_state="no_upload", seed_delta_bytes=0,
                     seed_change_at=change_at))
    return ("unknown", "有 %d 人在排队，本轮无增长（观察中，已 %s）"
            % (ninc, _human_age(silent)),
            dict(base, seed_state="unknown", seed_delta_bytes=0,
                 seed_change_at=change_at))


_TRANSIENT_TRACKER_HINTS = (
    "timed out", "timeout", "stream truncated", "connection reset",
    "connection refused", "connection closed", "bad gateway",
    "service unavailable", "gateway timeout", "502", "503", "504", "522", "524",
    "network is unreachable", "temporary failure", "end of file",
    "unexpected eof", "host not found", "name resolution", "try again",
)


def _is_transient_tracker_err(msg: str) -> bool:
    low = (msg or "").lower()
    return any(h in low for h in _TRANSIENT_TRACKER_HINTS)


def _parse_tracker_status(trackers: List[Dict[str, Any]]) -> Tuple[str, str]:
    """从 qB tracker 列表提取 (tracker_status, tracker_msg)。

    返回状态：'ok' | 'warn' | 'error' | ''
    """
    real = []
    for tr in trackers or []:
        u = str(tr.get("url") or "").strip()
        if not u or u.startswith("**["):
            continue
        real.append(tr)
    if not real:
        return "", ""

    mt = [t for t in real if "m-team" in str(t.get("url") or "").lower() or "mteam" in str(t.get("url") or "").lower()]
    targets = mt if mt else real

    best_status = ""
    best_msg = ""
    for tr in targets:
        st = tr.get("status")
        msg = str(tr.get("msg") or "").strip()[:160]
        if "Invalid credential" in msg:
            return "error", "tracker 凭据失效，需重下种子"
        if st == 2:
            return "ok", msg or "做种正常"
        if st == 4:
            # 瞬时网络抖动（timed out / stream truncated / 502 等）qB 会自动重试，
            # 标为 warn 而非 error，避免站方短暂波动把几百条正常种误判成红色「做种异常」
            if _is_transient_tracker_err(msg):
                if best_status != "error":
                    best_status = "warn"
                    best_msg = f"网络抖动（{msg}），qB 自动重试中"
            else:
                best_status = "error"
                best_msg = msg or "tracker 报未注册/错误"
        elif "already are downloading the same torrent" in msg:
            if best_status != "error":
                best_status = "warn"
                best_msg = "站方判重复会话（停再开可恢复）"
        elif st in (0, 1, None):
            if not best_status:
                best_status = "warn"
                best_msg = msg or "尚未连上 tracker"
        else:
            if best_status != "error":
                best_status = "warn"
                best_msg = msg or f"tracker status={st}"
    return best_status, best_msg


def sync_qb(
    ledger: rl.ResourceLedger,
    qb_client: Any,
    seedguard_mod: Any = None,
    force: bool = False,
    organizer_mod: Any = None,
) -> Dict[str, Any]:
    """L1：从 qBittorrent 与种子仓库同步资源状态（通常 < 1 秒）。"""
    if not ledger.try_start_run("qb"):
        return {"ok": False, "busy": True, "error": "qB 同步正在进行中，请稍候"}
    t0 = time.time()
    now = int(t0)
    try:
        raw = qb_client.call("/api/v2/torrents/info") or "[]"
        torrents = json.loads(raw) if isinstance(raw, str) else (raw or [])
        if not isinstance(torrents, list):
            torrents = []

        bank_dir = ""
        if seedguard_mod is not None and hasattr(seedguard_mod, "bank_dir"):
            try:
                bank_dir = seedguard_mod.bank_dir() or ""
            except Exception:
                bank_dir = ""

        # ★ 单一数据源（方案 A）：sync_qb 只以 qBittorrent / seedbank 的真实状态为准，
        #   不再拿 organized.json 里的历史 /data/downloads 路径反向覆盖 save_path。
        rec_used = 0
        existing = ledger.list_resources(status="all", include_ignored=True).get("items") or []
        existing_by_id = {str(it.get("resource_id") or ""): it for it in existing}

        live_hashes = set()
        # ★ 迭代 B3：整批写库（一个事务一次提交）。账本库在 9P 上每次 commit
        #   要 25–45ms，34 条逐条提交 = 几十次 fsync，实测占了冷同步 1.5s。
        pending: List[Dict[str, Any]] = []
        skipped_transient_hashes = set()
        synced = 0
        cache_hit = 0

        for t in torrents:
            h = str(t.get("hash") or "").strip().lower()
            if not h:
                continue
            # 跳过临时预览种（tag=preview 或落点在 temp_dl/preview）与刷流种（tag=brush 或落点在 /brush），绝不混入正式资源账本
            tags_ = {x.strip().lower() for x in str(t.get("tags") or "").split(",") if x.strip()}
            sp_chk = str(t.get("save_path") or "").replace("\\", "/")
            sp_chk_l = sp_chk.lower().rstrip("/")
            if (
                "preview" in tags_
                or "brush" in tags_
                or "/temp_dl/preview/" in sp_chk_l
                or "/brush/" in sp_chk_l
                or sp_chk_l.endswith("/brush")
            ):
                skipped_transient_hashes.add(h)
                continue
            live_hashes.add(h)
            name = str(t.get("name") or h)
            sp_qb = str(t.get("save_path") or "").replace("\\", "/").rstrip("/")
            cp_qb = str(t.get("content_path") or "").replace("\\", "/").rstrip("/")
            # 只有具体落到 .seed_vault/<hash> 子目录才视为做种锚点，绝不把裸的 .seed_vault 根目录记作 vault_path
            in_vault = _is_safe_vault_subdir(sp_qb)
            save_path = sp_qb if in_vault else (cp_qb or sp_qb)
            total_size = int(t.get("size") or 0)
            qb_state = str(t.get("state") or "")
            qb_progress = float(t.get("progress") or 0.0)

            trs, expected_files, _hit = _detail_cached(qb_client, h, _torrent_sig(t), force=force)
            if _hit:
                cache_hit += 1
            with _SYNC_DETAIL["lock"]:
                qb_skipped = int((_SYNC_DETAIL["cache"].get(h) or {}).get("skipped") or 0)
            site = rl.detect_site_from_trackers(trs)
            tracker_status, tracker_msg = _parse_tracker_status(trs)

            torrent_path = ""
            if bank_dir:
                cand = os.path.join(bank_dir, h + ".torrent")
                if os.path.isfile(cand):
                    torrent_path = cand

            payload: Dict[str, Any] = {
                "resource_id": h,
                "name": name,
                "info_hash": h,
                "site": site,
                "save_path": save_path,
                "total_size": total_size,
                "qb_exists": 1,
                "qb_state": qb_state,
                "qb_progress": qb_progress,
                "qb_skipped": qb_skipped,
                "tracker_status": tracker_status,
                "tracker_msg": tracker_msg,
                "last_qb_sync_at": now,
            }
            # 只要种子已经回到 qB、100% 满进度且在做种态、tracker 正常，
            # 之前因「不在 qB / 未下载完整」留下的旧 not_seeding 报错就自动清掉，避免死卡「做种异常」。
            prev_row = existing_by_id.get(h)
            if (prev_row and qb_progress >= 0.9999 and qb_state in _QB_SEED_STATES
                    and tracker_status == "ok"
                    and int(prev_row.get("pt_seeding_ok") if prev_row.get("pt_seeding_ok") is not None else -1) == 0
                    and (str(prev_row.get("seed_state") or "") == "not_seeding"
                         or "文件未下载完整" in str(prev_row.get("pt_check_msg") or ""))):
                payload.update({"pt_seeding_ok": -1, "seed_state": "unknown", "pt_check_msg": ""})
            # 若种子刚从下载中过渡到 100% 完成做种态，清掉下载中阶段残留的旧 disk_status="missing" 误报
            if (
                prev_row
                and qb_progress >= 0.9999
                and qb_state in _QB_SEED_STATES
                and str(prev_row.get("disk_status") or "") in ("missing", "unknown")
                and (
                    float(prev_row.get("qb_progress") or 0.0) < 0.9999
                    or str(prev_row.get("status") or "") == rl.STATUS_DOWNLOADING
                )
            ):
                payload.update({
                    "disk_exists": 1,
                    "disk_status": "ok",
                    "missing_files": [],
                    "disk_sig": "",
                })
            if expected_files:
                payload["expected_files"] = expected_files
            if torrent_path:
                payload["torrent_path"] = torrent_path
            if in_vault:
                payload["vault_path"] = sp_qb

            pending.append(payload)
            synced += 1

        bank_gone = 0
        if bank_dir and os.path.isdir(bank_dir):
            on_transient = getattr(seedguard_mod, "_on_transient", None)
            for fn in sorted(os.listdir(bank_dir)):
                if not fn.endswith(".torrent"):
                    continue
                h = fn[:-8].lower()
                if h in live_hashes or h in skipped_transient_hashes:
                    continue
                meta: Dict[str, Any] = {}
                meta_path = os.path.join(bank_dir, h + ".json")
                if os.path.isfile(meta_path):
                    try:
                        with open(meta_path, encoding="utf-8") as f:
                            meta = json.load(f) or {}
                    except Exception:
                        meta = {}
                sp = str(meta.get("save_path") or "")
                if callable(on_transient) and on_transient(sp):
                    continue
                pending.append({
                    "resource_id": h,
                    "name": str(meta.get("name") or h),
                    "info_hash": h,
                    "torrent_path": os.path.join(bank_dir, fn),
                    "save_path": sp,
                    "total_size": int(meta.get("size") or 0),
                    "site": str(meta.get("site") or "mteam"),
                    "qb_exists": 0,
                    "qb_state": "",
                    "qb_progress": 0.0,
                    "qb_skipped": 0,
                    "seed_state": "not_seeding",
                    "pt_seeding_ok": 0,
                    "last_qb_sync_at": now,
                })
                bank_gone += 1

        if pending:
            ledger.upsert_many(pending)

        # 用 patch_resource 逐条标记离场种子，避免用 t=0 旧快照覆盖并发更新或复活刚被用户删除的资源；
        # 若该 hash 属于被过滤的 brush/preview 种子（历史残留），直接从正式账本移除而非误标「不在 qB 中」。
        marked_gone = 0
        for item in existing:
            ih = str(item.get("info_hash") or "").strip().lower()
            rid_ = str(item.get("resource_id") or "")
            if not ih or not rid_:
                continue
            if ih in skipped_transient_hashes:
                ledger.delete_resource(rid_)
                continue
            if int(item.get("qb_exists") or 0) == 1 and ih not in live_hashes:
                if ledger.get_resource(rid_) is not None:
                    ledger.patch_resource(rid_, {
                        "qb_exists": 0, "qb_state": "", "qb_skipped": 0,
                        "seed_state": "not_seeding", "pt_seeding_ok": 0,
                        "last_qb_sync_at": now,
                    })
                    marked_gone += 1

        _detail_prune(live_hashes)
        dur_ms = int((time.time() - t0) * 1000)
        summary = {"synced": synced, "bank_gone": bank_gone, "marked_gone": marked_gone,
                   "cache_hit": cache_hit, "detail_fetched": synced - cache_hit,
                   "record_path": rec_used}
        ledger.finish_run("qb", dur_ms, summary=summary)
        return {"ok": True, "layer": "qb", "duration_ms": dur_ms, "summary": summary}
    except Exception as exc:
        dur_ms = int((time.time() - t0) * 1000)
        ledger.finish_run("qb", dur_ms, error=f"{type(exc).__name__}: {exc}")
        return {"ok": False, "layer": "qb", "error": f"{type(exc).__name__}: {exc}"}


def _inspect_disk_path(save_path: str, expected_files: List[str]) -> Tuple[int, int, List[str], str]:
    """检查单个资源路径在磁盘上的实况，返回 (disk_exists, disk_file_count, missing_files, disk_status)。"""
    if not save_path:
        return 0, 0, [], "missing"
    if not os.path.exists(save_path):
        return 0, 0, list(expected_files[:50]), "missing"

    if os.path.isfile(save_path):
        sz = os.path.getsize(save_path)
        return 1, 1, [], ("ok" if sz > 0 else "corrupt")

    file_count = 0
    for _root, _dirs, files in os.walk(save_path):
        file_count += len(files)

    if not expected_files:
        return 1, file_count, [], ("ok" if file_count > 0 else "missing")

    missing: List[str] = []
    parent = os.path.dirname(save_path.rstrip("/\\"))
    for rel in expected_files:
        rel_norm = rel.replace("\\", "/").lstrip("/")
        p1 = os.path.join(save_path, rel_norm)
        p2 = os.path.join(parent, rel_norm) if parent else p1
        if not (os.path.isfile(p1) or os.path.isfile(p2)):
            missing.append(rel)

    if not missing:
        return 1, file_count, [], "ok"
    if len(missing) >= len(expected_files):
        return (1 if file_count > 0 else 0), file_count, missing[:50], "missing"
    return 1, file_count, missing[:50], "partial"


def _rec_library_pairs(rec: Dict[str, Any], key: str, organizer_mod: Any = None) -> List[Any]:
    """从一条入库记录里取出 (库内路径, 下载区路径) 对。

    为什么不能盲目按 basename 兜底：合集包里不同子目录存在大量同名文件
    （如 `mp4_ (1)-115.mp4`、`V-115 (1).mp4`），而旧版 organized.json 的 `files[].from`
    只存了纯文件名。按 basename 乱配会把子目录 A 的 5MB 文件配到子目录 B 的 1GB 文件上，
    制造几百条假「库内副本」，点换链去重又因大小不同全跳过、徽章永不消失。

    正确匹配顺序：
      1. `from` 本身是绝对路径或含子目录的相对路径 → 直接定位；
      2. 镜像结构：用 `to` 相对 `rec['dest']` 的子路径拼到下载根 `key` 下；
      3. `key + '/' + from` 直接存在 → 命中；
      4. 最后才用 `_dl_index` 按 basename 查，且有重名候选时只认「同 inode」或「同字节大小」，
         绝不把两个大小完全不同的文件错配成副本。
    """
    out: List[Any] = []
    idx = None
    idx_done = False
    key_s = str(key or "").rstrip("/\\")
    dest_s = str(rec.get("dest") or "").replace("\\", "/").rstrip("/")
    for f in (rec.get("files") or []):
        if not isinstance(f, dict):
            continue
        to = str(f.get("to") or "")
        frm = str(f.get("from") or "")
        if not to or not frm:
            continue
        dl = ""
        if frm.startswith("/"):
            dl = frm
        elif key_s:
            # 1) from 自带相对子目录
            if "/" in frm.replace("\\", "/"):
                cand = os.path.join(key_s, frm)
                if os.path.exists(cand):
                    dl = cand
            # 2) 镜像目录：从 to 相对 dest 的子路径精确反推（解决合集包同名文件撞名）
            if not dl and dest_s:
                to_norm = to.replace("\\", "/")
                if to_norm.startswith(dest_s + "/"):
                    rel_mirror = to_norm[len(dest_s) + 1:]
                    cand = os.path.join(key_s, rel_mirror)
                    if os.path.exists(cand):
                        dl = cand
            # 3) 直接拼在 key 根下（平铺/单文件）
            if not dl:
                cand = os.path.join(key_s, frm)
                if os.path.exists(cand):
                    dl = cand
            # 4) 兜底索引：重名时必须按 inode 或文件大小消歧，绝不错配
            if not dl and organizer_mod is not None:
                if not idx_done:
                    idx_done = True
                    fn = getattr(organizer_mod, "_dl_index", None)
                    if fn:
                        try:
                            idx = fn(key_s)
                        except Exception:      # noqa: BLE001
                            idx = None
                if isinstance(idx, dict):
                    hits = idx.get(os.path.basename(frm)) or []
                    if len(hits) == 1:
                        dl = hits[0]
                    elif len(hits) > 1:
                        try:
                            st_to = os.stat(to)
                        except OSError:
                            st_to = None
                        if st_to is not None:
                            size_hit = ""
                            for c in hits:
                                try:
                                    st_c = os.stat(c)
                                except OSError:
                                    continue
                                if (st_c.st_dev, st_c.st_ino) == (st_to.st_dev, st_to.st_ino):
                                    dl = c
                                    break
                                if not size_hit and st_c.st_size == st_to.st_size:
                                    size_hit = c
                            if not dl and size_hit:
                                dl = size_hit
        else:
            dl = frm
        if dl:
            out.append((to, dl))
    return out


def _count_copies(pairs: List[Any]) -> Tuple[int, int]:
    """统计一对对路径里「可换链的库内独立副本」个数与字节数。

    判据：按目标库文件 `to` 去重统计 —— 只要 `to` 已经与任意一个对应源 `dl` 共享
    inode，就说明 `to` 本身已硬链、不再占额外空间（避免同一个种子内含两份重名文件
    映射到同一个 `to` 时互相顶替、永远挂着点不掉的「换链去重 (N)」死按钮）。
    """
    by_to: Dict[str, List[str]] = {}
    for to, dl in pairs:
        if to and dl:
            by_to.setdefault(to, []).append(dl)
    n = 0
    b = 0
    for to, dls in by_to.items():
        try:
            st_to = os.stat(to)
        except OSError:
            continue
        linked = False
        has_same_size = False
        for dl in dls:
            try:
                st_dl = os.stat(dl)
            except OSError:
                continue
            if (st_to.st_dev, st_to.st_ino) == (st_dl.st_dev, st_dl.st_ino):
                linked = True
                break
            if st_to.st_size == st_dl.st_size:
                has_same_size = True
        if not linked and has_same_size:
            n += 1
            b += st_to.st_size
    return n, b


def _same_content_sampled(a: str, b: str, size: int = 0, chunk: int = 65536) -> Tuple[bool, str]:
    """抽样比对：头尾各 64KB（大于 8MB 再加中点）。

    为什么不逐字节：9p 上读大文件会偶发 EIO、也会被首访问卡住几十秒；而出问题的场景
    是「同一个种子的同一个路径」，错配只可能整份不同，三点抽样足够发现。
    """
    try:
        sa = os.stat(a)
    except OSError as exc:
        return False, f"读不到库内文件：{exc}"
    if size and sa.st_size != size:
        return False, "大小不同"
    offs = [0]
    if sa.st_size > 8 << 20:
        offs.append(max(0, sa.st_size // 2 - chunk // 2))
    offs.append(max(0, sa.st_size - chunk))
    try:
        with open(a, "rb", buffering=0) as fa, open(b, "rb", buffering=0) as fb:
            for off in offs:
                fa.seek(off)
                fb.seek(off)
                if fa.read(chunk) != fb.read(chunk):
                    return False, f"抽样不一致（@{off}）"
    except OSError as exc:
        return False, f"读取出错：{exc}"
    return True, ""


def _is_safe_vault_subdir(vp: str) -> bool:
    """严格判断 vp 是否为 .seed_vault/<hash> 具体子目录，绝不允许匹配到裸 .seed_vault 根目录。"""
    p = str(vp or "").replace("\\", "/").rstrip("/")
    if not p:
        return False
    parent = os.path.dirname(p)
    base = os.path.basename(p)
    return os.path.basename(parent) == fv.VAULT_DIRNAME and len(base) >= 8 and base not in (".", "..")


def _compute_resource_dir_sig(sp: str, r_tracks: List[Dict[str, Any]]) -> str:
    """类 Git 目录/单文件 mtime 差分指纹：仅 stat 资源涉及的关键目录（单文件则同时 stat 文件自身），
    任一文件增删/改名/移走或截断都会改变指纹，从而精准触发细粒度重核。
    """
    targets = []
    seen = set()

    def _add(p: str, keep_file: bool = False):
        if not p:
            return
        if keep_file and os.path.isfile(p):
            if p not in seen:
                seen.add(p)
                targets.append(p)
        d = p if os.path.isdir(p) else os.path.dirname(p)
        if d and d not in seen:
            seen.add(d)
            targets.append(d)

    if sp:
        _add(sp, keep_file=True)
        # 未建立 track 的多级目录资源：补扫一层子目录，防止 Season 01/BDMV 内变动被父目录 mtime 掩盖
        if not r_tracks and os.path.isdir(sp):
            try:
                with os.scandir(sp) as it:
                    for entry in it:
                        if entry.is_dir(follow_symlinks=False):
                            _add(entry.path)
                            if len(targets) >= 64:
                                break
            except OSError:
                pass
    for t in (r_tracks or []):
        _add(str(t.get("vault_path") or ""))
        _add(str(t.get("media_path") or ""))
        if len(targets) >= 128:
            break
    if not targets:
        return ""
    parts = []
    for d in sorted(targets):
        try:
            st = os.stat(d)
            parts.append(f"{d}|{st.st_mtime_ns}|{st.st_size}")
        except OSError:
            parts.append(f"{d}|MISSING")
    return hashlib.md5("\n".join(parts).encode("utf-8", "replace")).hexdigest()


def scan_copies(
    ledger: rl.ResourceLedger,
    organizer_mod: Any = None,
    skip_rids: Optional[set] = None,
) -> Dict[str, Any]:
    """L2b：统计每条资源「媒体库里的文件是不是独立副本」（与下载区不同 inode）。

    只读磁盘、只写账本的三列，不动任何文件。为什么值得单独一层：媒体库本该是指向
    下载区的硬链接，一旦某次下载侧被 qB 重新下载/替换，库内那条链接就变成独立副本，
    悄悄多占一份盘（SamplePack 那次 69 个文件 29.4 GB），而且删种子时因为「不是我们的链接」
    会被放过，最后变成孤儿文件。
    """
    t0 = time.time()
    now = int(t0)
    if organizer_mod is None or not hasattr(organizer_mod, "_org_items"):
        return {"ok": False, "error": "organizer 未就绪"}
    items = ledger.list_resources(status="all", include_ignored=True).get("items") or []
    by_hash: Dict[str, Any] = {}
    by_path: Dict[str, Any] = {}
    for it in items:
        ih = str(it.get("info_hash") or "").strip().lower()
        if ih:
            by_hash[ih] = it
        sp = rl.normalize_path(it.get("save_path") or "")
        if sp:
            by_path[sp.lower()] = it
    try:
        entries = organizer_mod._org_items() or []
    except Exception:                  # noqa: BLE001
        entries = []
    files_checked = 0
    copies = 0
    bytes_ = 0
    touched = set()
    per: List[Dict[str, Any]] = []
    # 优先用 file_vault 的 (media_path, vault_path) 直接比对 inode（并发提速 + 差分跳过干净项）
    all_tracks = ledger.get_all_file_tracks()
    skip_set = skip_rids or set()
    v_jobs = []
    for it in items:
        rid = it["resource_id"]
        if rid in skip_set and int(it.get("copy_files") or 0) == 0:
            touched.add(rid)
            continue
        tracks = all_tracks.get(rid) or []
        v_pairs = [
            (str(t["media_path"]), str(t["vault_path"]))
            for t in tracks
            if t.get("media_path") and t.get("vault_path") and t.get("state") in ("ok", "moved")
        ]
        if v_pairs:
            v_jobs.append((it, v_pairs))

    def _run_count(job):
        _it, _vp = job
        nc, bc = _count_copies(_vp)
        return _it, len(_vp), nc, bc

    if v_jobs:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for it, n_vp, n_copy, b_copy in pool.map(_run_count, v_jobs):
                rid = it["resource_id"]
                files_checked += n_vp
                copies += n_copy
                bytes_ += b_copy
                touched.add(rid)
                ledger.patch_resource(rid, {
                    "copy_files": n_copy, "copy_bytes": b_copy, "copy_checked_at": now,
                })
                if n_copy:
                    per.append({"name": it.get("display_name") or it.get("name") or rid,
                                "copy_files": n_copy, "copy_bytes": b_copy, "files": n_vp})

    for key, rec in entries:
        if not isinstance(rec, dict):
            continue
        ih = str(rec.get("hash") or "").strip().lower()
        hit = by_hash.get(ih) if ih else None
        if hit is None:
            kp = rl.normalize_path(str(key or ""))
            hit = by_path.get(kp.lower()) if kp else None
        # ★ 单一数据源：只对账本里真实存在且尚未被 file_vault 追踪的老资源做兜底副本核对，
        #   绝不再为 organized.json 里的死键/残留记录凭空汇报副本数。
        if hit is None or hit["resource_id"] in touched:
            continue
        pairs = _rec_library_pairs(rec, key, organizer_mod)
        if not pairs:
            continue
        n_copy, b_copy = _count_copies(pairs)
        n_chk = len(pairs)
        files_checked += n_chk
        copies += n_copy
        bytes_ += b_copy
        touched.add(hit["resource_id"])
        ledger.patch_resource(hit["resource_id"], {
            "copy_files": n_copy, "copy_bytes": b_copy, "copy_checked_at": now,
        })
        if n_copy:
            per.append({"name": hit.get("display_name") or hit.get("name") or hit["resource_id"],
                        "copy_files": n_copy, "copy_bytes": b_copy, "files": n_chk})
    for it in items:
        if it["resource_id"] not in touched:
            ledger.patch_resource(it["resource_id"],
                                  {"copy_files": 0, "copy_bytes": 0, "copy_checked_at": now})
    per.sort(key=lambda x: -int(x.get("copy_bytes") or 0))
    return {"ok": True, "layer": "copies", "duration_ms": int((time.time() - t0) * 1000),
            "summary": {"files": files_checked, "copies": copies, "bytes": bytes_,
                        "records": len(per)},
            "top": per[:20]}


def scan_disk(
    ledger: rl.ResourceLedger,
    organizer_mod: Any = None,
    qb_client: Any = None,
    seedguard_mod: Any = None,
) -> Dict[str, Any]:
    """L2：核对账本中所有资源的磁盘文件实况、Mode A 文件身份自愈与主动删除识别，并补录无种子本地资源。"""
    if not ledger.try_start_run("disk"):
        return {"ok": False, "busy": True, "error": "磁盘核对正在进行中，请稍候"}
    t0 = time.time()
    now = int(t0)
    try:
        # 阶段 0（Mode A）：先跑文件身份追踪与自愈（移动/改名/打散自动追回 + 主动删除跳过释放）
        vault_summary: Dict[str, Any] = {}
        if qb_client is not None and organizer_mod is not None and hasattr(organizer_mod, "DISKS"):
            try:
                disk_roots = [d["root"] for d in (organizer_mod.DISKS or []) if isinstance(d, dict) and d.get("root")]
                if disk_roots:
                    vres = fv.reconcile_all(
                        ledger,
                        qb_client=qb_client,
                        disk_roots=disk_roots,
                        organizer_mod=organizer_mod,
                        seedguard_mod=seedguard_mod,
                        apply_mode_a=True,
                    )
                    if vres.get("ok"):
                        vault_summary = vres.get("summary") or {}
            except Exception as _vexc:          # noqa: BLE001
                vault_summary = {"error": f"{type(_vexc).__name__}: {_vexc}"}

        items = ledger.list_resources(status="all", include_ignored=True).get("items") or []
        all_tracks = ledger.get_all_file_tracks()
        checked = 0
        skipped_clean = 0
        cleaned_temp = 0
        missing_cnt = 0
        skip_copy_rids = set()

        def _inspect_one(item):
            rid = item["resource_id"]
            sp = str(item.get("vault_path") or item.get("save_path") or "")
            # 自动清理 temp_dl 孤儿记录（不在 qB 且仅指向临时下载目录）
            if not int(item.get("qb_exists") or 0) and "/temp_dl/" in sp.replace("\\", "/").lower():
                return ("delete_temp", rid, None, None)

            extra_fix: Dict[str, Any] = {}
            if sp and not os.path.isabs(sp):
                nm = str(item.get("name") or "")
                if os.path.isabs(nm):
                    sp = rl.normalize_path(nm)
                    extra_fix["save_path"] = sp
                    extra_fix["name"] = os.path.basename(sp.rstrip("/"))

            r_tracks = all_tracks.get(rid) or []
            cur_sig = _compute_resource_dir_sig(sp, r_tracks)
            prev_sig = str(item.get("disk_sig") or "")
            is_stable_status = item.get("status") not in (rl.STATUS_DOWNLOADING, rl.STATUS_CHECKING)
            # 类 Git 差分快路径：非下载/校验中、无待去重副本且目录 mtime 指纹完全一致 → 秒过
            # （只要目录内有任何增删改或移动，目录 mtime_ns 必然变化，cur_sig 即失效并自动重扫）
            if (
                cur_sig
                and prev_sig
                and cur_sig == prev_sig
                and is_stable_status
                and item.get("disk_status") in ("ok", "partial")
                and int(item.get("copy_files") or 0) == 0
                and not extra_fix
            ):
                return ("skip", rid, str(item.get("disk_status") or "ok"), None)

            exp = item.get("expected_files") or []
            skip_rels = {
                rl.normalize_path(t["orig_rel"]).lstrip("/")
                for t in r_tracks
                if t.get("ignored") or t.get("state") == "deleted_media"
            }
            if skip_rels and exp:
                exp = [e for e in exp if rl.normalize_path(e).lstrip("/") not in skip_rels]

            disk_exists, file_count, missing, disk_status = _inspect_disk_path(sp, exp)
            patch_data = {
                "disk_exists": disk_exists,
                "disk_file_count": file_count,
                "missing_files": missing,
                "disk_status": disk_status,
                "disk_sig": cur_sig if (is_stable_status and disk_status in ("ok", "partial")) else "",
                "last_disk_scan_at": now,
            }
            patch_data.update(extra_fix)
            return ("patch", rid, disk_status, patch_data)

        with ThreadPoolExecutor(max_workers=6) as pool:
            for kind_res, rid, aux, payload_d in pool.map(_inspect_one, items):
                if kind_res == "delete_temp":
                    ledger.delete_resource(rid)
                    cleaned_temp += 1
                elif kind_res == "skip":
                    skipped_clean += 1
                    skip_copy_rids.add(rid)
                    if aux in ("missing", "partial", "corrupt"):
                        missing_cnt += 1
                else:
                    ledger.patch_resource(rid, payload_d)
                    checked += 1
                    if aux in ("missing", "partial", "corrupt"):
                        missing_cnt += 1

        added_local = 0

        try:
            _copies = scan_copies(ledger, organizer_mod=organizer_mod, skip_rids=skip_copy_rids)
        except Exception as _exc:      # noqa: BLE001
            _copies = {"ok": False, "error": f"{type(_exc).__name__}: {_exc}"}
        dur_ms = int((time.time() - t0) * 1000)
        summary = {
            "checked": checked,
            "skipped_clean": skipped_clean,
            "cleaned_temp": cleaned_temp,
            "missing": missing_cnt,
            "added_local": added_local,
        }
        if vault_summary:
            summary["vault"] = vault_summary
        if _copies.get("ok"):
            summary["copies"] = _copies.get("summary")
        ledger.finish_run("disk", dur_ms, summary=summary)
        return {"ok": True, "layer": "disk", "duration_ms": dur_ms, "summary": summary}
    except Exception as exc:
        dur_ms = int((time.time() - t0) * 1000)
        ledger.finish_run("disk", dur_ms, error=f"{type(exc).__name__}: {exc}")
        return {"ok": False, "layer": "disk", "error": f"{type(exc).__name__}: {exc}"}


def check_pt(
    ledger: rl.ResourceLedger,
    qb_client: Any = None,
    _mteam_call: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """L3：站方做种健康度「三源取证」。

    ★ 为什么不直接问站方（docs/PROBE-MTEAM-SEEDING.md）：
      M-Team 的 API key 只能查公共种子元数据，`/api/member/*` 一律 Access Denied，
      没有「我的做种列表」这种端点，成人区种子连 info_hash 都搜不到。所以站方
      有没有统计到我们，只能从客户端侧证据推断：

        ① 本地：progress == 1 且 qB state 属于做种态（文件齐、客户端在做种）
        ② 汇报：tracker status == ok 且 last_activity 够新（tracker 最近接受过汇报）
        ③ 增量：uploaded 相对上一轮检查有增长（站方确实在计数上传）
        ④ 种群：tracker 报的 num_incomplete（还有人在排队 → 零上传就不正常）

      判据见 `_seed_evidence()`；证据不足一律 unknown，绝不无证据报 healthy。

    `_mteam_call` 保留签名只为兼容老调用方，目前**不使用**（站方接口给不了我们要的数据）。
    """
    if not ledger.try_start_run("pt"):
        return {"ok": False, "busy": True, "error": "PT 做种检查正在进行中，请稍候"}
    t0 = time.time()
    now = int(t0)
    try:
        items = ledger.list_resources(status="all", site="mteam", include_ignored=True).get("items") or []

        # 一次拉全量种子：逐条 /torrents/info?hashes= 在这块盘上是 35 次往返
        tor_map: Dict[str, Dict[str, Any]] = {}
        if qb_client is not None:
            try:
                raw = qb_client.call("/api/v2/torrents/info") or "[]"
                ts = json.loads(raw) if isinstance(raw, str) else (raw or [])
                for t in (ts or []):
                    h = str(t.get("hash") or "").strip().lower()
                    if h:
                        tor_map[h] = t
            except Exception as exc:                # noqa: BLE001
                print(f"[resource_sync] L3 拉 qB 种子列表失败：{exc}")

        checked = 0
        counts: Dict[str, int] = {k: 0 for k in SEED_STATES}

        for item in items:
            rid = item["resource_id"]
            h = str(item.get("info_hash") or "").strip().lower()
            if not h:
                continue

            qb_exists = int(item.get("qb_exists") or 0)
            tracker_status = str(item.get("tracker_status") or "").strip().lower()
            tracker_msg = str(item.get("tracker_msg") or "").strip()

            tor = tor_map.get(h)
            if tor is not None:
                qb_exists = 1
            if tor is not None and qb_client is not None:
                try:
                    tr_raw = qb_client.call("/api/v2/torrents/trackers?hash=" + h) or "[]"
                    trs = json.loads(tr_raw) if isinstance(tr_raw, str) else (tr_raw or [])
                    tracker_status, tracker_msg = _parse_tracker_status(trs)
                except Exception:                   # noqa: BLE001
                    pass

            if not qb_exists:
                tor = None
            state, why, fields = _seed_evidence(
                tor, item, tracker_status == "ok", tracker_msg, now)

            # qB 实况顺手同步（qb_state/qb_progress 决定「缺文件」判定，
            # 不能让 L3 单独跑时用上一轮的旧进度下结论）
            qb_live = {}
            if tor is not None:
                qb_live = {"qb_state": str(tor.get("state") or ""),
                           "qb_progress": float(tor.get("progress") or 0.0)}
            ledger.patch_resource(rid, dict(fields, **{
                "qb_exists": 1 if tor is not None else int(item.get("qb_exists") or 0),
                "tracker_status": tracker_status,
                "tracker_msg": tracker_msg,
                # 1=做种正常（healthy 有增量 / idle 没人要）、0=真异常
                # （no_report / no_upload / not_seeding）、-1=证据不足不下结论（unknown）。
                # 把 unknown 写成 0 会把「还没观察够」冤枉成「做种异常」，实盘一次多报 6 条。
                "pt_seeding_ok": (1 if state in ("healthy", "idle")
                                  else (-1 if state == "unknown" else 0)),
                "pt_check_msg": why,
                "last_pt_check_at": now,
            }, **qb_live))
            checked += 1
            counts[state] = counts.get(state, 0) + 1

        dur_ms = int((time.time() - t0) * 1000)
        # ok = 做种正常（有增量或没人要）；error = 真异常（没汇报/零增长/没在做种）
        _ok = counts.get("healthy", 0) + counts.get("idle", 0)
        summary = {"checked": checked, "states": counts,
                   "ok": _ok, "error": checked - _ok,
                   "unknown": counts.get("unknown", 0)}
        ledger.finish_run("pt", dur_ms, summary=summary)
        return {"ok": True, "layer": "pt", "duration_ms": dur_ms, "summary": summary}
    except Exception as exc:                        # noqa: BLE001
        dur_ms = int((time.time() - t0) * 1000)
        ledger.finish_run("pt", dur_ms, error=f"{type(exc).__name__}: {exc}")
        return {"ok": False, "layer": "pt", "error": f"{type(exc).__name__}: {exc}"}


def resource_act(
    ledger: rl.ResourceLedger,
    payload: Dict[str, Any],
    qb_client: Any = None,
    seedguard_mod: Any = None,
    organizer_mod: Any = None,
) -> Tuple[int, Dict[str, Any]]:
    """统一资源动作分发（POST /api/resources/act）。"""
    payload = payload if isinstance(payload, dict) else {}
    op = str(payload.get("op") or "").strip()
    rid = str(payload.get("resource_id") or payload.get("hash") or "").strip()
    if not op:
        return 400, {"ok": False, "error": "缺少 op"}
    if not rid:
        return 400, {"ok": False, "error": "缺少 resource_id"}

    item = ledger.get_resource(rid)
    if not item:
        return 404, {"ok": False, "error": f"未找到资源：{rid}"}

    h = str(item.get("info_hash") or "").strip().lower()

    if op == "mark_local":
        updated = ledger.patch_resource(rid, {"is_local_only": 1})
        return 200, {"ok": True, "msg": "已标记为纯本地媒体", "item": updated}

    if op == "ignore":
        days_raw = payload.get("days", 30)
        try:
            days = int(days_raw)
        except (TypeError, ValueError):
            days = 30
        until = 2147483647 if days <= 0 else int(time.time()) + days * 86400
        updated = ledger.patch_resource(rid, {"ignored_until": until})
        msg = "已永久忽略" if days <= 0 else f"已忽略 {days} 天"
        return 200, {"ok": True, "msg": msg, "item": updated}

    if op == "unignore":
        updated = ledger.patch_resource(rid, {"ignored_until": 0})
        return 200, {"ok": True, "msg": "已取消忽略", "item": updated}

    if op == "recheck":
        if not h or qb_client is None:
            return 400, {"ok": False, "error": "该资源无有效种子或 qB 未配置"}
        if not int(item.get("qb_exists") or 0):
            return 400, {"ok": False, "error": "该种子不在 qB 中，无法校验（请先「重加种子」）"}
        if seedguard_mod is not None and hasattr(seedguard_mod, "request_recheck"):
            started = seedguard_mod.request_recheck(qb_client, h, item.get("name") or "资源检查")
            msg = "已开始校验" if started else "已加入低负载校验队列（磁盘空闲时自动校验）"
            return 200, {"ok": True, "queued": not bool(started), "msg": msg}
        return 503, {"ok": False, "error": "seedguard 未就绪，拒绝直接同步校验以保护磁盘"}

    if op == "fill":
        # 补齐不是整包重下：只把当初被「跳过未下载」(priority=0) 的文件改回可下载
        # （filePrio 设 1，分块提交），再走低负载校验队列核对已有部分 —— 一百多个
        # 文件的包里哪怕只缺 3 个，也只拉这 3 个。
        if not h or qb_client is None:
            return 400, {"ok": False, "error": "该资源无有效种子或 qB 未配置"}
        if not int(item.get("qb_exists") or 0):
            return 400, {"ok": False, "error": "该种子不在 qB 中，无法补齐（请先「重加种子」）"}
        try:
            fl_raw = qb_client.call("/api/v2/torrents/files?hash=" + h) or "[]"
            fl = json.loads(fl_raw) if isinstance(fl_raw, str) else (fl_raw or [])
            ids = [int(f["index"]) for f in fl if int(f.get("priority") or 0) == 0]
            if not ids:
                ledger.patch_resource(rid, {"qb_skipped": 0})
                return 200, {"ok": True, "files": 0, "msg": "qB 中没有被设为跳过的文件"}
            for i in range(0, len(ids), 40):
                chunk = ids[i:i + 40]
                qb_client.call("/api/v2/torrents/filePrio", {
                    "hash": h,
                    "id": "|".join(str(k) for k in chunk),
                    "priority": "1",
                })
            if seedguard_mod is not None and hasattr(seedguard_mod, "request_recheck"):
                seedguard_mod.request_recheck(qb_client, h, item.get("name") or "补齐文件")
            qb_client.resume(h)
            # 立刻回写台账，让前端当场切换成「下载中」，不再死守「缺文件」
            ledger.patch_resource(rid, {"qb_skipped": 0, "qb_state": "downloading"})
            return 200, {"ok": True, "files": len(ids), "msg": f"已将 {len(ids)} 个跳过文件设为下载并加入校验队列"}
        except Exception as exc:
            return 502, {"ok": False, "error": f"补齐失败：{type(exc).__name__}: {exc}"}

    if op == "readd":
        if not h:
            return 400, {"ok": False, "error": "该资源无 info_hash，无法从仓库重加"}
        if seedguard_mod is None or not hasattr(seedguard_mod, "readd"):
            return 503, {"ok": False, "error": "seedguard 未就绪"}
        res = seedguard_mod.readd(h)
        if isinstance(res, dict) and res.get("ok"):
            ledger.patch_resource(rid, {
                "qb_exists": 1, "qb_state": "checkingDL",
                "pt_seeding_ok": -1, "seed_state": "unknown", "pt_check_msg": "",
                "last_qb_sync_at": int(time.time()),
            })
            return 200, {"ok": True, "msg": res.get("msg") or "已从种子仓库重加到 qB"}
        err = (res.get("error") if isinstance(res, dict) else str(res)) or "重加失败"
        return 502, {"ok": False, "error": err}

    if op == "fix_seeding":
        if not h or qb_client is None:
            return 400, {"ok": False, "error": "该资源无有效种子或 qB 未配置"}
        if not int(item.get("qb_exists") or 0):
            return 400, {"ok": False, "error": "该种子不在 qB 中，请先「重加种子」"}
        try:
            qb_client.pause(h)
            qb_client.resume(h)
            # 重建会话后清掉旧的做种失败标记，回到待观察态，让界面立刻反映最新状态
            ledger.patch_resource(rid, {
                "tracker_status": "ok" if str(item.get("tracker_status") or "") == "error" else str(item.get("tracker_status") or ""),
                "pt_seeding_ok": -1,
                "seed_state": "unknown",
                "pt_check_msg": "已重建 tracker 会话，等待下一轮做种取证",
            })
            return 200, {"ok": True, "msg": "已暂停并重新启动种子，重建 tracker 会话"}
        except Exception as exc:
            return 502, {"ok": False, "error": f"修复失败：{type(exc).__name__}: {exc}"}

    if op == "relink":
        # 把媒体库里的独立副本换成指向做种锚点（或下载区）的硬链接（省掉重复占用的盘）。
        # 优先使用 file_vault 追踪到的真实 (media_path, vault_path)（即使文件夹已改名/打散也能精确换链）；
        # 大小必须相同、头尾抽样必须一致，否则一律跳过。
        tracks = ledger.get_file_tracks(rid)
        track_by_to: Dict[str, Dict[str, Any]] = {}
        pairs: List[Tuple[str, str]] = []
        for t in tracks:
            mp = str(t.get("media_path") or "")
            vp = str(t.get("vault_path") or "")
            if mp and vp and t.get("state") in ("ok", "moved"):
                pairs.append((mp, vp))
                track_by_to[mp] = t
        if not pairs:
            if organizer_mod is None or not hasattr(organizer_mod, "_org_items"):
                return 503, {"ok": False, "error": "organizer 未就绪，无法换链"}
            key = None
            rec = None
            try:
                entries = organizer_mod._org_items() or []
            except Exception:              # noqa: BLE001
                entries = []
            keep = None
            for _k, _r in entries:
                if not isinstance(_r, dict):
                    continue
                if h and str(_r.get("hash") or "").strip().lower() == h:
                    key, rec = _k, _r
                    break
                if (rl.normalize_path(str(_k or "")).lower()
                        == rl.normalize_path(str(item.get("save_path") or "")).lower()):
                    keep = (_k, _r)
            if rec is None and keep is not None:
                key, rec = keep
            if rec is None:
                return 404, {"ok": False,
                             "error": "找不到这条资源对应的文件映射，请先点一次「核对磁盘」"}
            pairs = _rec_library_pairs(rec, key, organizer_mod)
        relinked = 0
        freed = 0
        skipped: List[str] = []
        updated_tracks: List[Dict[str, Any]] = []
        # 按目标 `to` 分组：同一个 `to` 最多换链一次，若已与任意源 `dl` 同 inode 则直接跳过，
        # 防止同种子内含多份重名文件映射到同一个 `to` 时来回互换 inode（乒乓死循环）。
        by_to: Dict[str, List[str]] = {}
        for to, dl in pairs:
            if to and dl:
                by_to.setdefault(to, []).append(dl)
        for to, dls in by_to.items():
            try:
                st_to = os.stat(to)
            except OSError:
                continue
            cand_dl = None
            already_linked = False
            last_skip = ""
            for dl in dls:
                try:
                    st_dl = os.stat(dl)
                except OSError:
                    continue
                if (st_to.st_dev, st_to.st_ino) == (st_dl.st_dev, st_dl.st_ino):
                    already_linked = True
                    break
                if st_to.st_size != st_dl.st_size:
                    last_skip = f"{os.path.basename(to)}：大小不同"
                    continue
                same, why = _same_content_sampled(to, dl, st_dl.st_size)
                if not same:
                    last_skip = f"{os.path.basename(to)}：{why}"
                    continue
                cand_dl = (dl, st_dl)
                break
            if already_linked:
                continue
            if cand_dl is None:
                if last_skip:
                    skipped.append(last_skip)
                continue
            dl, st_dl = cand_dl
            tmp = to + ".relinktmp"
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
                os.link(dl, tmp)
                os.replace(tmp, to)
                chk = os.stat(to)
                if (chk.st_dev, chk.st_ino) != (st_dl.st_dev, st_dl.st_ino):
                    raise OSError("换完 inode 仍不一致")
                relinked += 1
                freed += st_dl.st_size
                if to in track_by_to:
                    updated_tracks.append({
                        **track_by_to[to],
                        "media_ino": int(chk.st_ino),
                        "note": "已完成换链去重（与做种锚点共享空间）",
                    })
            except OSError as exc:
                skipped.append(f"{os.path.basename(to)}：换链失败 {exc}")
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except OSError:
                    pass
        if updated_tracks:
            ledger.upsert_file_tracks(rid, updated_tracks)
        n_left, b_left = _count_copies(pairs)
        ledger.patch_resource(rid, {"copy_files": n_left, "copy_bytes": b_left,
                                    "copy_checked_at": int(time.time())})
        freed_txt = f"{freed / 1073741824:.2f} GB" if freed >= (100 << 20) else f"{freed / 1048576:.1f} MB"
        msg = f"已换链 {relinked} 个文件（省出 {freed_txt}）"
        if skipped:
            msg += f"；跳过 {len(skipped)} 个"
        return 200, {"ok": True, "msg": msg, "relinked": relinked, "bytes": freed,
                     "copy_files": n_left, "copy_bytes": b_left,
                     "skipped": skipped[:20]}

    if op == "restore_files":
        files_arg = payload.get("files") if isinstance(payload.get("files"), list) else None
        res = fv.restore_files(
            ledger, rid, orig_rels=files_arg, qb_client=qb_client, seedguard_mod=seedguard_mod,
        )
        if res.get("ok"):
            ledger.patch_resource(rid, {"disk_sig": ""})
        return (200 if res.get("ok") else 400), res

    if op == "ignore_files":
        files_arg = payload.get("files") if isinstance(payload.get("files"), list) else None
        ign_flag = bool(payload.get("ignored", True))
        res = fv.ignore_files(
            ledger, rid, orig_rels=files_arg, ignored=ign_flag, qb_client=qb_client,
        )
        if res.get("ok"):
            ledger.patch_resource(rid, {"disk_sig": ""})
        return (200 if res.get("ok") else 400), res

    if op == "migrate_vault":
        disk_roots = []
        if organizer_mod is not None and hasattr(organizer_mod, "DISKS"):
            disk_roots = [d["root"] for d in (organizer_mod.DISKS or []) if isinstance(d, dict) and d.get("root")]
        res = fv.migrate_torrent_to_vault(
            ledger, rid, qb_client=qb_client, disk_roots=disk_roots, seedguard_mod=seedguard_mod,
        )
        return (200 if res.get("ok") else 400), res

    if op == "delete":
        delete_qb = bool(payload.get("delete_qb", False))
        delete_files = bool(payload.get("delete_files", False))
        if delete_files and h:
            # ★ 同一个 info_hash 常常被好几条资源共用（合集包按文件夹分组入库），
            #   无论是否同时删 qB，只要 delete_files=True 就会删库内/做种仓文件，
            #   必须阻止连带误删其他记录的数据。
            try:
                _rows = ledger.list_resources(status="all", include_ignored=True).get("items") or []
            except Exception:      # noqa: BLE001
                _rows = []
            _shared = [r for r in _rows
                       if str(r.get("info_hash") or "").strip().lower() == h
                       and r.get("resource_id") != rid]
            if _shared:
                return 409, {"ok": False,
                             "error": f"这个种子还被另外 {len(_shared)} 条资源共用，"
                                      f"连文件一起删会把它们的数据也删掉。"
                                      f"请到「入库」页按记录删除，或只删种子不带文件。"}
        qb_alive = int(item.get("qb_exists") or 0) == 1
        if delete_qb and h and qb_client is not None:
            try:
                qb_client.delete_hashes([h], delete_files=delete_files)
                qb_alive = False
            except Exception as exc:
                return 502, {"ok": False, "error": f"删除 qB 种子失败：{type(exc).__name__}: {exc}"}
        # ★ 防止「移除后一键巡检又复活」：
        #   1) 已不在 qB 中的资源，顺手清掉 seedbank 里的孤儿 .torrent 备份（否则下次 sync_qb 扫仓库会复活成脱种）
        bank_cleaned = False
        if h and (delete_qb or not qb_alive) and seedguard_mod is not None and hasattr(seedguard_mod, "bank_drop"):
            try:
                bank_cleaned = bool(seedguard_mod.bank_drop(h))
            except Exception:
                pass
        # ★ 统一删除清单（与 /api/resources/delete-preview 完全同源：预览展示什么，彻底删除就清理什么）
        plan = collect_delete_plan(ledger, rid, organizer_mod=organizer_mod) or {}
        matched_keys = list(plan.get("matched_org_keys") or [])
        org_cleaned = 0
        media_deleted = 0
        if organizer_mod is not None and matched_keys:
            try:
                if delete_files and hasattr(organizer_mod, "delete_entries"):
                    dres = organizer_mod.delete_entries(matched_keys, drop_files=True) or {}
                    media_deleted = len(dres.get("deleted") or [])
                    org_cleaned += media_deleted
                elif hasattr(organizer_mod, "forget_record"):
                    disk_dead = int(item.get("disk_exists") or 0) == 0
                    for _k in matched_keys:
                        if disk_dead or not os.path.exists(str(_k or "")) or not h:
                            if organizer_mod.forget_record(_k):
                                org_cleaned += 1
            except Exception:
                pass

        #   3) delete_files=True 时兜底清理：
        #      a) Mode A 移动/改名后的媒体库文件（organized.json 里仍是旧路径，delete_entries 删不到）
        #      b) .trash/vault_deleted/<hash12>/ 残留回收站备份
        #      c) 严格校验后的 .seed_vault/<hash> 做种锚点（绝不触碰裸 .seed_vault 根目录）
        #      d) 本地无种/未入库资源的 save_path
        extra_media_del = 0
        vault_cleaned = False
        if delete_files:
            import shutil as _sh
            for mf in (plan.get("media_files") or []):
                mp = str(mf.get("container_path") or "").strip()
                if mp and os.path.isfile(mp):
                    try:
                        os.unlink(mp)
                        extra_media_del += 1
                    except OSError:
                        pass
            media_deleted += extra_media_del
            for tp in (plan.get("trash_paths") or []):
                if tp and ".trash" in tp.replace("\\", "/") and os.path.exists(tp):
                    try:
                        if os.path.isdir(tp):
                            _sh.rmtree(tp, ignore_errors=True)
                        else:
                            os.unlink(tp)
                    except OSError:
                        pass
            vp = str(plan.get("vault_path") or "").strip()
            if vp and _is_safe_vault_subdir(vp) and os.path.exists(vp):
                try:
                    if os.path.isdir(vp):
                        _sh.rmtree(vp, ignore_errors=True)
                    else:
                        os.unlink(vp)
                    vault_cleaned = True
                except OSError:
                    pass
            # 无 qB 种子且无 organized.json 记录的本地资源：安全删除其 save_path（禁止删除盘根/分类根目录）
            sp_local = str(plan.get("save_path") or "").strip()
            if sp_local and not h and not matched_keys and os.path.exists(sp_local):
                norm_sp = sp_local.replace("\\", "/").rstrip("/")
                segs = [s for s in norm_sp.split("/") if s]
                _protected_names = {
                    "data", "media", "downloads", "movies", "tv", "adult",
                    "other", "brush", ".seed_vault", ".trash",
                }
                _struct_roots = set()
                if organizer_mod is not None and hasattr(organizer_mod, "structural_roots"):
                    try:
                        _struct_roots = {
                            str(r).replace("\\", "/").rstrip("/")
                            for r in (organizer_mod.structural_roots() or [])
                        }
                    except Exception:
                        _struct_roots = set()
                if (
                    len(segs) >= 4
                    and segs[-1].lower() not in _protected_names
                    and norm_sp not in _struct_roots
                ):
                    try:
                        if os.path.isdir(sp_local):
                            _sh.rmtree(sp_local, ignore_errors=True)
                        else:
                            os.unlink(sp_local)
                        media_deleted += 1
                    except OSError:
                        pass
        ledger.delete_resource(rid)
        if qb_alive and not delete_qb:
            return 200, {
                "ok": True,
                "msg": "已从资源账本移除（该种子仍在 qB 中运行，下次同步 qB 时会自动重新纳管）",
            }
        extras = []
        if delete_qb and h:
            extras.append("已删 qB 种子")
        if delete_files:
            if media_deleted:
                extras.append(f"清理 {media_deleted} 条媒体库与下载文件")
            elif delete_qb:
                extras.append("已删下载文件")
            if vault_cleaned:
                extras.append("清理做种锚点")
        elif org_cleaned:
            extras.append(f"清理 {org_cleaned} 条残留入库记录")
        if bank_cleaned:
            extras.append("清理种子仓库备份")
        suffix = f"（{'、'.join(extras)}）" if extras else ""
        action_txt = "已彻底删除资源与文件" if delete_files else "已从资源账本移除"
        return 200, {"ok": True, "msg": f"{action_txt}{suffix}"}

    return 400, {"ok": False, "error": f"不支持的操作：{op}"}


def collect_delete_plan(
    ledger: rl.ResourceLedger,
    rid: str,
    organizer_mod: Any = None,
) -> Optional[Dict[str, Any]]:
    """统一汇总资源彻底删除涉及的全部真实路径（供 delete-preview 与 op='delete' 共用，消除预览与实删分叉）。"""
    item = ledger.get_resource(rid)
    if not item:
        return None
    h = str(item.get("info_hash") or "").strip().lower()
    tracks = ledger.get_file_tracks(rid) or []
    save_p = str(item.get("save_path") or "").strip()
    vault_p = str(item.get("vault_path") or "").strip()
    if vault_p and not _is_safe_vault_subdir(vault_p):
        vault_p = ""
    if save_p and vault_p and save_p.rstrip("/") == vault_p.rstrip("/"):
        save_p = ""

    media_files: List[Dict[str, Any]] = []
    seen_mp = set()
    trash_paths: List[str] = []
    seen_tp = set()

    def _add_media(mp: str, size_hint: int = 0):
        mp_s = str(mp or "").strip()
        if not mp_s:
            return
        norm = rl.normalize_path(mp_s).lower()
        if norm in seen_mp:
            return
        seen_mp.add(norm)
        exists = os.path.exists(mp_s)
        sz = size_hint
        if sz <= 0 and exists and os.path.isfile(mp_s):
            try:
                sz = os.path.getsize(mp_s)
            except OSError:
                sz = 0
        media_files.append({
            "container_path": mp_s,
            "name": os.path.basename(mp_s),
            "size": int(sz or 0),
            "exists": exists,
        })

    for t in tracks:
        _add_media(str(t.get("media_path") or ""), int(t.get("size") or 0))
        tp = str(t.get("trash_path") or "").strip()
        if tp and tp not in seen_tp and os.path.exists(tp):
            seen_tp.add(tp)
            trash_paths.append(tp)

    matched_org_keys: List[str] = []
    if organizer_mod is not None and hasattr(organizer_mod, "_org_items"):
        try:
            sp_norm = rl.normalize_path(str(item.get("save_path") or "")).lower()
            for _k, _r in (organizer_mod._org_items() or []):
                if not isinstance(_r, dict):
                    continue
                _kn = rl.normalize_path(str(_k or "")).lower()
                _rh = str(_r.get("hash") or "").strip().lower()
                if (sp_norm and _kn == sp_norm) or (h and _rh == h):
                    matched_org_keys.append(str(_k))
                    # 若 organized.json 的下载源 key 与当前 save_path 不同，也纳入展示
                    if not save_p and _k and not _is_safe_vault_subdir(str(_k)) and os.path.exists(str(_k)):
                        save_p = str(_k)
                    for f in (_r.get("files") or []):
                        if isinstance(f, dict) and f.get("to"):
                            _add_media(str(f["to"]), int(f.get("size") or 0))
        except Exception:
            pass

    media_files.sort(key=lambda x: (not x["exists"], -x["size"], x["name"]))
    return {
        "item": item,
        "save_path": save_p,
        "vault_path": vault_p,
        "media_files": media_files,
        "trash_paths": trash_paths,
        "matched_org_keys": matched_org_keys,
    }


def migrate_all_to_vault(
    ledger: rl.ResourceLedger,
    qb_client: Any = None,
    organizer_mod: Any = None,
    seedguard_mod: Any = None,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """批量把尚未进入 .seed_vault 锚点的活跃种子零空间硬链接迁入锚点（防止日后打散/改名断种）。"""
    t0 = time.time()
    if qb_client is None or organizer_mod is None or not hasattr(organizer_mod, "DISKS"):
        return {"ok": False, "error": "qB 或 organizer 未就绪"}
    disk_roots = [d["root"] for d in (organizer_mod.DISKS or []) if isinstance(d, dict) and d.get("root")]
    if not disk_roots:
        return {"ok": False, "error": "未配置任何数据盘"}
    _skip_states = set(rl.QB_DOWNLOADING_STATES) | {
        "pausedDL", "stoppedDL", "queuedDL", "checkingDL", "checkingUP",
        "checkingResumeData", "moving", "allocating", "metaDL", "forcedMetaDL",
    }
    items = ledger.list_resources(status="all", include_ignored=True).get("items") or []
    targets = [
        it for it in items
        if int(it.get("qb_exists") or 0) == 1
        and str(it.get("info_hash") or "").strip()
        and not str(it.get("vault_path") or "").strip()
        and float(it.get("qb_progress") or 0.0) >= 0.9999
        and str(it.get("qb_state") or "") not in _skip_states
        and "/brush/" not in str(it.get("save_path") or "").replace("\\", "/").lower()
        and not str(it.get("save_path") or "").replace("\\", "/").lower().rstrip("/").endswith("/brush")
    ]
    if not targets:
        return {"ok": True, "migrated": 0, "total": 0, "duration_ms": int((time.time() - t0) * 1000),
                "msg": "所有已做种资源均已在做种锚点保护下"}
    idx = fv.build_disk_index(disk_roots)
    migrated = 0
    total_linked = 0
    total_reassembled = 0
    errors: List[str] = []
    n = len(targets)
    for i, it in enumerate(targets, 1):
        rid = it["resource_id"]
        nm = str(it.get("name") or rid)[:28]
        if callable(progress_cb):
            try:
                progress_cb(f"正在迁入锚点 {i}/{n}：{nm}…")
            except Exception:
                pass
        res = fv.migrate_torrent_to_vault(
            ledger, rid, qb_client=qb_client, disk_roots=disk_roots,
            disk_index=idx, seedguard_mod=seedguard_mod,
        )
        if res.get("ok"):
            if not res.get("already"):
                migrated += 1
                total_linked += int(res.get("linked") or 0)
                total_reassembled += int(res.get("reassembled") or 0)
        else:
            errors.append(f"{nm}：{res.get('error') or '失败'}")
    msg = f"锚点迁移完成：{migrated}/{n} 条资源已进入 .seed_vault 护航（硬链接 {total_linked} 个文件"
    if total_reassembled:
        msg += f"，其中 {total_reassembled} 个从打散位置自动拼回"
    msg += "）"
    return {
        "ok": True,
        "migrated": migrated,
        "total": n,
        "linked": total_linked,
        "reassembled": total_reassembled,
        "errors": errors[:10],
        "duration_ms": int((time.time() - t0) * 1000),
        "msg": msg,
    }


def relink_all(
    ledger: rl.ResourceLedger,
    organizer_mod: Any = None,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """批量换链去重：把所有 copy_files > 0 的资源一次性换回硬链接，释放重复占用的空间。"""
    t0 = time.time()
    items = ledger.list_resources(status="copies", include_ignored=False).get("items") or []
    if not items:
        return {"ok": True, "records": 0, "relinked": 0, "bytes": 0, "skipped": 0,
                "duration_ms": int((time.time() - t0) * 1000),
                "msg": "当前没有需要去重的库内副本"}
    total_relinked = 0
    total_bytes = 0
    total_skipped = 0
    done_recs = 0
    errors: List[str] = []
    n = len(items)
    for i, it in enumerate(items, 1):
        rid = it.get("resource_id") or ""
        nm = str(it.get("name") or rid)[:28]
        if callable(progress_cb):
            try:
                progress_cb(f"正在换链 {i}/{n}：{nm}…")
            except Exception:
                pass
        code, body = resource_act(
            ledger, {"resource_id": rid, "op": "relink"}, organizer_mod=organizer_mod)
        if code == 200 and body.get("ok"):
            done_recs += 1
            total_relinked += int(body.get("relinked") or 0)
            total_bytes += int(body.get("bytes") or 0)
            total_skipped += len(body.get("skipped") or [])
        else:
            errors.append(f"{nm}：{body.get('error') or '失败'}")
    gb = total_bytes / 1073741824.0
    msg = f"批量换链完成：{done_recs}/{n} 条资源，换链 {total_relinked} 个文件，释放 {gb:.2f} GB"
    if total_skipped:
        msg += f"（跳过 {total_skipped} 个）"
    return {
        "ok": True,
        "records": done_recs,
        "total": n,
        "relinked": total_relinked,
        "bytes": total_bytes,
        "skipped": total_skipped,
        "errors": errors[:10],
        "duration_ms": int((time.time() - t0) * 1000),
        "msg": msg,
    }
