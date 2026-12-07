#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令做完「现在到底哪里不对」的体检（`python tools/doctor.py`）。

为什么要有它：2026-11-26 那两天，问题从来不是「某个接口慢」，而是**没人能一眼
回答「现在到底哪里不对」** —— 盘坏了、账本被隔离了、备份是坏的、种子停着，
每一样都要单独去翻一遍。事故复盘时我们是一条条手工敲出来的，这一轮把它们收成
一个只读体检：

    python tools/doctor.py          # 只看，不动任何东西（快，约 1-2 秒）
    python tools/doctor.py --deep   # 额外逐文件比对「盘上齐了却停着」的种子（慢）
    python tools/doctor.py --json   # 给脚本/面板用

体检项（全部只读，绝不写状态、绝不 start/stop 任何种子）：
  1. 状态文件      organized.json 能不能解析、几条记录；resources.db 能不能查、几行
  2. 备份          每个目标有几份、最新那份健不健康、多久以前
  3. 存储          盘根/下载/媒体库读得出来吗（坏盘会安静地返回 False，必须探）
  4. 账本 vs 记录  两套源头差多少（orphan/conflict 才是真问题）
  5. qB            种子数、在做种几个、校验几个、有没有「盘上齐了却停着」的
  6. 破坏性开关    自动清理（RECLAIM_ON）到底是开还是关

退出码：0 = 没有 FAIL（可能有 WARN）；1 = 有 FAIL。
"""

import json
import os
import sys
import time
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

OK, WARN, FAIL, SKIP = "OK", "WARN", "FAIL", "SKIP"
_DEEP = False          # True 时才做「逐文件比对盘上齐不齐」这类重活

_MARK = {OK: "[OK]", WARN: "[!]", FAIL: "[X]", SKIP: "[--]"}


def _item(level: str, label: str, detail: str, **extra: Any) -> Dict[str, Any]:
    row = {"level": level, "label": label, "detail": detail}
    row.update(extra)
    return row


def _state_dir() -> str:
    return os.environ.get("STATE_DIR") or "/data/.finder"


def check_state(state_dir: str = "") -> List[Dict[str, Any]]:
    """状态文件能不能读、有几条记录、库能不能查。"""
    sd = state_dir or _state_dir()
    out: List[Dict[str, Any]] = []
    path = os.path.join(sd, "organized.json")
    if not os.path.exists(path):
        out.append(_item(WARN, "入库记录", "还没有 %s（全新安装？）" % path))
    else:
        try:
            with open(path, "rb") as fh:
                data = json.loads(fh.read().decode("utf-8", "replace"))
            items = data.get("organized") if isinstance(data, dict) else None
            n = len(items) if isinstance(items, dict) else 0
            out.append(_item(OK if n else WARN, "入库记录",
                             "%d 条（%s）" % (n, path)))
            # 内容校验（B4c）：旁边那份 .sha256 对不上 = 文件被改坏了。
            # 「能解析」只说明 JSON 没坏，说明不了内容没被改过（少几条也照样解析）。
            try:
                import organizer as _O
                st = _O.state_sha_status(path)
            except Exception:                 # noqa: BLE001
                st = {"ok": None, "why": "无法校验"}
            if st.get("ok") is False:
                out.append(_item(FAIL, "入库记录校验",
                                 "%s（%s）—— 先从 .finder/*.bak-* 或 /backup 恢复"
                                 % (st.get("why"), path)))
            elif st.get("ok") is None:
                out.append(_item(SKIP, "入库记录校验", st.get("why") or "跳过"))
            else:
                out.append(_item(OK, "入库记录校验",
                                 "sha256 一致（%s…）" % (st.get("got") or "")[:12]))
        except Exception as exc:              # noqa: BLE001 - 读不出来就是问题
            out.append(_item(FAIL, "入库记录",
                             "读不出来：%s: %s" % (type(exc).__name__, exc)))
    db = os.path.join(sd, "resources.db")
    if not os.path.exists(db):
        out.append(_item(WARN, "资源账本", "还没有 %s" % db))
    else:
        try:
            import sqlite3
            conn = sqlite3.connect(db, timeout=5.0)
            try:
                verdict = str(conn.execute("PRAGMA quick_check").fetchone()[0])
                if verdict.lower() != "ok":
                    out.append(_item(FAIL, "资源账本", "库有问题：%s" % verdict[:80]))
                else:
                    rows = int(conn.execute(
                        "SELECT COUNT(*) FROM resources").fetchone()[0])
                    out.append(_item(OK, "资源账本", "%d 行（%s）" % (rows, db)))
            finally:
                conn.close()
        except Exception as exc:              # noqa: BLE001
            out.append(_item(FAIL, "资源账本",
                             "打不开：%s: %s" % (type(exc).__name__, exc)))
    # 媒体库 inode 索引（B40）：没建过是正常的（第一次删除时才建），
    # 建过就报一下组数与耗时 —— 它是「删除时顺便摘掉孪生别名」的依据。
    try:
        import organizer as _O2
        _tw = _O2.twin_stats()
    except Exception:                         # noqa: BLE001
        _tw = {"built": False}
    if _tw.get("built"):
        out.append(_item(SKIP, "孪生索引",
                         "%d 组 / 建索引 %.1fs / %s 前更新（TTL %ss）"
                         % (_tw.get("groups") or 0, _tw.get("secs") or 0.0,
                            _tw.get("age"), _tw.get("ttl"))))
    else:
        out.append(_item(SKIP, "孪生索引", "还没建（下次删除媒体库文件时自动建）"))

    # 被隔离的坏库：存在就说明「曾经坏过一次」，值得知道
    try:
        bad = [n for n in os.listdir(sd)
               if n.startswith("resources.db.corrupt-") or n.endswith(".recovered")]
        if bad:
            out.append(_item(WARN, "隔离的坏库",
                             "发现 %d 个（历史损坏，没被删）：%s"
                             % (len(bad), "、".join(sorted(bad)[:3]))))
    except OSError:
        pass
    return out


def check_backups(state_dir: str = "") -> List[Dict[str, Any]]:
    """每个目标有几份、最新那份健不健康、多久以前。"""
    out: List[Dict[str, Any]] = []
    sd = state_dir or _state_dir()
    try:
        import state_backup as SB
        import state_restore as SR
    except Exception as exc:                  # noqa: BLE001
        return [_item(FAIL, "备份", "模块不可用：%s" % exc)]
    dirs = SB.targets_of("")
    if not dirs:
        return [_item(WARN, "备份", "没有配置备份目标")]
    for dest in dirs:
        rows = SR.list_candidates(dest, limit=3)
        total = len(SB.list_backups(dest))
        if not rows:
            out.append(_item(WARN, "备份", "%s：还没有任何备份" % dest))
            continue
        newest = rows[0]
        age_h = None
        try:
            d = os.path.join(dest, newest["name"])
            age_h = (time.time() - os.path.getmtime(d)) / 3600.0
        except OSError:
            pass
        ago = "（%.1f 小时前）" % age_h if age_h is not None else ""
        if not newest.get("ok"):
            out.append(_item(FAIL, "备份", "%s：最新那份坏了%s：%s"
                             % (dest, ago, newest.get("why") or "")))
        elif age_h is not None and age_h > 48:
            out.append(_item(WARN, "备份", "%s：最新那份已经很旧%s（共 %d 份）"
                             % (dest, ago, total)))
        else:
            out.append(_item(OK, "备份", "%s：%s 健康%s（共 %d 份）"
                             % (dest, newest["name"], ago, total)))
        # 备份写完的自检结论（B41）：没自检过 = 不知道能不能装回去
        try:
            with open(os.path.join(dest, newest["name"], SB.VERIFY_NAME),
                      encoding="utf-8") as fh:
                vf = json.load(fh)
        except (OSError, ValueError):
            vf = None
        if vf is None:
            out.append(_item(SKIP, "备份自检",
                             "%s：这一份没自检过（旧备份，恢复前请先 state_restore check）"
                             % newest["name"]))
        elif vf.get("ok") is False:
            out.append(_item(FAIL, "备份自检",
                             "%s：%s" % (newest["name"],
                                         "；".join(vf.get("problems") or [])[:120])))
        else:
            out.append(_item(OK, "备份自检",
                             "%s：%d 项都验过（记录 %s 条）"
                             % (newest["name"], len(vf.get("items") or []),
                                next((str(i.get("rows")) for i in (vf.get("items") or [])
                                      if i.get("name") == "organized.json"), "?"))))
    # 备份里有没有「种子仓库」——事故复盘补的那一块
    try:
        newest_any = None
        for dest in dirs:
            rows = SR.list_candidates(dest, limit=1)
            if rows:
                newest_any = os.path.join(dest, rows[0]["name"])
                break
        if newest_any:
            sb = os.path.join(newest_any, "seedbank")
            if os.path.isdir(sb):
                n = sum(len(fs) for _r, _d, fs in os.walk(sb))
                out.append(_item(OK, "备份里的种子仓库", "%d 个 .torrent" % n))
            else:
                out.append(_item(WARN, "备份里的种子仓库",
                                 "这份备份里没有 seedbank/（旧版本备的？）"))
    except Exception:                         # noqa: BLE001
        pass
    _ = sd
    return out


def check_storage() -> List[Dict[str, Any]]:
    """盘根/下载/媒体库读得出来吗（坏盘会安静返回 False）。"""
    try:
        import organizer
        import storage_health
    except Exception as exc:                  # noqa: BLE001
        return [_item(SKIP, "存储", "模块不可用：%s" % exc)]
    try:
        h = storage_health.storage_health(organizer, force=True)
    except Exception as exc:                  # noqa: BLE001
        return [_item(WARN, "存储", "探测失败：%s: %s" % (type(exc).__name__, exc))]
    out: List[Dict[str, Any]] = []
    bad = h.get("bad") or []
    real: List[Dict[str, Any]] = []
    absent: List[str] = []
    for b in bad:
        err = str(b.get("error") or "")
        # 「路径不存在」不是故障：第二块盘还没建 media/movies、或者这盘就不放电影，
        # 都是正常配置。只有「存在但读不出来」（1392/EIO/权限）才算 FAIL。
        if "不存在" in err or "No such file" in err or "not found" in err.lower():
            absent.append(str(b.get("path")))
        else:
            real.append(b)
    if real:
        for b in real[:4]:
            out.append(_item(FAIL, "存储", "%s 读不出来：%s"
                             % (b.get("path"), b.get("error") or "")))
    else:
        out.append(_item(OK, "存储", "%d 个根都读得出来"
                         % max(0, (h.get("checked") or 0) - len(absent))))
    if absent:
        out.append(_item(SKIP, "没建的目录", "%d 个（正常，不是故障）：%s"
                         % (len(absent), "、".join(absent[:3]))))
    return out


def check_ledger() -> List[Dict[str, Any]]:
    """账本 vs 入库记录：差多少，其中哪些是真问题。"""
    try:
        import organizer
        import resource_ledger
    except Exception as exc:                  # noqa: BLE001
        return [_item(SKIP, "账本对账", "模块不可用：%s" % exc)]
    try:
        if not getattr(organizer, "_started", False):
            organizer._load_state()
        entries = dict(organizer._org_items())
        led = resource_ledger.get_default_ledger()
        d = led.ledger_diff(entries)
    except Exception as exc:                  # noqa: BLE001
        return [_item(WARN, "账本对账", "算不出来：%s: %s"
                      % (type(exc).__name__, exc))]
    orphan = d.get("orphan_count") or 0
    conflict = d.get("conflict") or []
    only_rec = d.get("only_records") or []
    level = OK
    if orphan or conflict or only_rec:
        level = WARN
    # dirty = 真幽灵 + 冲突 + 只在记录里；qB 里还活着的「只在账本里」是正常状态。
    dirty = d.get("dirty_count")
    if dirty is None:
        dirty = orphan + len(conflict) + len(only_rec)
    alive = max(0, (d.get("count") or 0) - dirty)
    out = [_item(level, "账本对账",
                 "账本 %d 行 / 记录 %d 条 ｜ 不一致 %d（真幽灵 %d / 冲突 %d / 只在记录里 %d）"
                 "%s"
                 % (d.get("ledger_rows") or 0, d.get("record_rows") or 0, dirty,
                    orphan, len(conflict), len(only_rec),
                    " ｜ qB 里还在、尚未入库 %d" % alive if alive else ""),
                 orphan=orphan, conflict=len(conflict), only_records=len(only_rec),
                 dirty=dirty)]
    try:
        rows = led.list_resources(include_ignored=True)
        counts = rows.get("counts") or {}
        if counts:
            out.append(_item(OK, "账本状态",
                             "完整 %d ｜ 异常 %d ｜ 已忽略 %d"
                             % (counts.get("complete") or 0,
                                counts.get("issues") or 0,
                                counts.get("ignored") or 0)))
    except Exception:                         # noqa: BLE001
        pass
    return out


def check_qb() -> List[Dict[str, Any]]:
    """种子数、在做种几个、校验几个、有没有「盘上齐了却停着」的。"""
    qb = None
    err = ""
    try:
        import seedguard
        qb = seedguard._client()
    except Exception as exc:                  # noqa: BLE001
        err = "%s: %s" % (type(exc).__name__, exc)
        # 独立进程里 seedguard 没被注入客户端 —— 但 server.py 里那个是真有的，
        # 借它用（体检是只读的，借一个现成客户端不算越界）。
        try:
            import server as _srv
            qb = getattr(_srv, "QB_CLIENT", None)
        except Exception as exc2:             # noqa: BLE001
            err = "%s ／ server 也拿不到：%s" % (err, type(exc2).__name__)
    if qb is None:
        return [_item(SKIP, "qB", "连不上（%s）" % err)]
    try:
        ts = json.loads(qb.call("/api/v2/torrents/info"))
    except Exception as exc:                  # noqa: BLE001
        return [_item(SKIP, "qB", "问不到种子列表：%s: %s"
                      % (type(exc).__name__, exc))]
    if not isinstance(ts, list):
        return [_item(SKIP, "qB", "返回的不是列表")]
    states: Dict[str, int] = {}
    for t in ts:
        states[str(t.get("state") or "?")] = states.get(str(t.get("state")), 0) + 1
    seeding = sum(1 for t in ts if t.get("progress", 0) > 0.999
                  and str(t.get("state") or "").endswith("UP"))
    checking = sum(1 for t in ts if str(t.get("state") or "").startswith("checking"))
    out = [_item(OK if ts else WARN, "qB",
                 "%d 个种子 ｜ 满进度做种 %d ｜ 校验中 %d"
                 % (len(ts), seeding, checking), states=states)]
    try:
        q = seedguard.recheck_queue(qb)
        if q.get("active_n") or q.get("pending"):
            out.append(_item(OK, "校验队列", "在验 %d ｜ 排队 %d"
                             % (q.get("active_n") or 0, len(q.get("pending") or []))))
    except Exception:                         # noqa: BLE001
        pass
    if not _DEEP:
        # 逐文件比对「盘上齐没齐」在 9P 上是几千次 stat，几秒钟起步；
        # 默认不做，需要时 `doctor.py --deep` 或带 ?deep=1。
        out.append(_item(SKIP, "停着的种子", "跳过（要逐文件比对，用 --deep 才查）"))
        return out
    try:
        st = seedguard.stranded_seeds(qb)
        ready = [r for r in (st.get("rows") or []) if r.get("ok")]
        if ready:
            out.append(_item(WARN, "停着但盘上齐了",
                             "%d 个（可以 `POST /api/seed/stranded {\"apply\":true}` 自愈）：%s"
                             % (len(ready),
                                "、".join((r.get("name") or "")[:20] for r in ready[:3]))))
        else:
            out.append(_item(OK, "停着的种子", "没有「盘上齐了却没在做种」的"))
    except Exception:                         # noqa: BLE001
        pass
    return out


def check_switches() -> List[Dict[str, Any]]:
    """破坏性开关现在是开还是关（用户 2026-11-26 明确要求关）。"""
    try:
        import organizer
    except Exception as exc:                  # noqa: BLE001
        return [_item(SKIP, "自动清理", "模块不可用：%s" % exc)]
    on = bool(getattr(organizer, "RECLAIM_ON", False))
    env = (os.environ.get("RECLAIM_ON_DELETE") or "0").strip()
    return [_item(WARN if on else OK, "自动清理",
                  "开（每 60 秒一轮，会真删东西）" if on
                  else "关（RECLAIM_ON_DELETE=%s）" % env, on=on)]


def check_site() -> List[Dict[str, Any]]:
    """站方统计（B30）：只读最近两次采样，不联网、不登录。

    这里要回答的是「站方有没有把我的上传记到账上」——本机显示在做种、
    tracker 也连得上，但站方一分不记，那是白做种。查不到就 SKIP（缺证据
    不等于有问题）。
    """
    try:
        import pt_stats
    except Exception as exc:                  # noqa: BLE001
        return [_item(SKIP, "站方统计", "模块不可用：%s" % exc)]
    try:
        rows = pt_stats.history(2)
        if not rows:
            return [_item(SKIP, "站方统计", "还没有采样（开机后每 30 分钟采一次）")]
        cur = rows[-1]
        prev = rows[-2] if len(rows) >= 2 else None
        verdict, msg = pt_stats.assess(prev, cur)
        if verdict in ("no_credit", "reset"):
            level = FAIL
        elif verdict in ("lagging", "idle", "unknown"):
            level = SKIP if verdict in ("idle", "unknown") else WARN
        else:
            level = OK
        detail = "%s（站方累计 %s ｜ 本机 %s）" % (
            msg, pt_stats.human_bytes(cur.get("site_uploaded")),
            pt_stats.human_bytes(cur.get("qb_uploaded")))
        return [_item(level, "站方统计", detail, verdict=verdict)]
    except Exception as exc:                  # noqa: BLE001
        return [_item(SKIP, "站方统计", "读采样出错：%s: %s" % (type(exc).__name__, exc))]


def check_subtitles():
    """补字幕这条线的状态。

    来由（2026-11-27 实盘）：没配 OpenSubtitles 凭据时，入库器一次排了 201 个文件
    进补字幕队列，然后每条约一分钟地空转（先等 Jellyfin 索引、再发现没凭据），
    日志连刷几小时「媒体库扫描完成：待处理 1 个」，而它们永远完成不了。
    修好之后这里直接把话说清楚：没凭据 → WARN（不是故障，但要用户知道）。
    """
    try:
        import organizer as O
        st = O.subtitle_state() if hasattr(O, "subtitle_state") else {}
    except Exception as exc:                  # noqa: BLE001
        return [_item(SKIP, "补字幕", "读不到状态：%s: %s" % (type(exc).__name__, exc))]
    if not st:
        return [_item(SKIP, "补字幕", "这个版本的 organizer 没有 subtitle_state()")]
    if not st.get("auto"):
        return [_item(SKIP, "补字幕", "自动补字幕已关（SUBTITLE_AUTO=0）")]
    if not st.get("creds"):
        return [_item(WARN, "补字幕",
                      "没配 OpenSubtitles 凭据 —— 字幕不会自动补"
                      "（配 OS_API_KEY 或 data/.subtitle/conf.json 后重启 finder）")]
    return [_item(OK, "补字幕", "凭据已配 ｜ 队列 %s 个" % st.get("queued", 0))]


def check_smart(state_dir: str = "") -> List[Dict[str, Any]]:
    """宿主机温度 + SMART 巡检结果（由 tools/disk-smart-watch.ps1 定期写入 smart_health.json）。"""
    sd = state_dir or _state_dir()
    fp = os.path.join(sd, "smart_health.json")
    if not os.path.isfile(fp):
        return [_item(SKIP, "硬盘温度/SMART", "尚未生成宿主机巡检数据（运行 tools/disk-smart-watch.ps1）")]
    try:
        with open(fp, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return [_item(WARN, "硬盘温度/SMART", "巡检文件损坏：%s" % exc)]
    disks = data.get("disks") or []
    ts = int(data.get("at") or 0)
    age_h = (time.time() - ts) / 3600.0 if ts else 999.0
    crits, warns, infos = [], [], []
    for d in disks:
        drv = str(d.get("drive") or d.get("name") or "?").rstrip(":")
        temp = d.get("temp")
        unc = int(d.get("read_err_unc") or 0)
        delta = int(d.get("err_delta") or 0)
        lvl = str(d.get("level") or "ok").lower()
        bits = []
        if temp is not None:
            bits.append(f"{temp}℃")
        if unc > 0:
            s = f"不可纠正读错 {unc}"
            if delta > 0:
                s += f" (+{delta})"
            if lvl == "handled":
                s += "（已处理）"
            bits.append(s)
        seg = f"{drv}: " + (" / ".join(bits) if bits else "正常")
        if lvl in ("crit", "alert"):
            crits.append(seg)
        elif lvl == "warn":
            warns.append(seg)
        else:
            infos.append(seg)
    if crits:
        return [_item(FAIL, "硬盘温度/SMART", "严重告警：" + "；".join(crits))]
    if warns:
        return [_item(WARN, "硬盘温度/SMART", "需要注意：" + "；".join(warns))]
    if age_h > 24.0:
        return [_item(WARN, "硬盘温度/SMART", "巡检数据已 %.1f 小时未更新" % age_h)]
    return [_item(OK, "硬盘温度/SMART", " ｜ ".join(infos[:5]) or "全部健康")]


CHECKS = (("状态文件", check_state), ("备份", check_backups),
          ("存储", check_storage), ("硬盘健康", check_smart), ("账本", check_ledger),
          ("qB", check_qb), ("站方统计", check_site), ("开关", check_switches),
          ("补字幕", check_subtitles))


def report(as_json: bool = False, state_dir: str = "", deep: bool = False) -> Dict[str, Any]:
    global _DEEP
    if deep:
        _DEEP = True
    rows: List[Dict[str, Any]] = []
    for name, fn in CHECKS:
        try:
            if name in ("状态文件", "备份", "硬盘健康"):
                rows.extend(fn(state_dir) if state_dir else fn())
            else:
                rows.extend(fn())
        except Exception as exc:              # noqa: BLE001 - 体检自己不许崩
            rows.append(_item(FAIL, name, "体检崩了：%s: %s"
                              % (type(exc).__name__, exc)))
    fails = [r for r in rows if r["level"] == FAIL]
    warns = [r for r in rows if r["level"] == WARN]
    verdict = "有问题" if fails else ("能用但有提醒" if warns else "全都正常")
    out = {"ok": not fails, "verdict": verdict, "rows": rows,
           "fails": len(fails), "warns": len(warns), "at": int(time.time())}
    if as_json:
        return out
    print("体检 %s：%s（FAIL %d / WARN %d）"
          % (time.strftime("%Y-%m-%d %H:%M"), verdict, len(fails), len(warns)))
    for r in rows:
        print("  %-4s %-12s %s" % (_MARK.get(r["level"], r["level"]),
                                   r["label"], r["detail"]))
    return out


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    global _DEEP
    if "--deep" in argv:
        _DEEP = True
    as_json = "--json" in argv
    state_dir = ""
    if "--state-dir" in argv:
        i = argv.index("--state-dir")
        if i + 1 < len(argv):
            state_dir = argv[i + 1]
    res = report(as_json=as_json, state_dir=state_dir)
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
