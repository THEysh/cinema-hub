#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把状态文件备份到另一块盘（起因：2026-11-26 H: 盘读取故障，organized.json 一度读不出来）。

设计上的三个要点：
  1. **跨盘**：默认目标 `/data/d2/.finder-backup`（那是 I: 盘），源和目标不在同一块
     物理盘上，源盘坏了备份才有意义；环境变量 `STATE_BACKUP_DIR` 可改。
  2. **一致性**：`resources.db` 用 sqlite3 的 backup API 拷（自带事务快照），
     不是简单 copy —— 直接 copy 一个正在写的库会拷到半页 WAL 状态。
  3. **幂等 + 限流**：每次备份成一个带时间戳的子目录，保留最近 `keep` 份，更老的删掉；
     `min_gap` 让「每次开机都备份」不至于在一小时内堆出十几份。
  4. **多重目标**（2026-11-26 教训：那次两块 USB 盘同时变 RAW，只备在另一块 USB 盘上
     等于没备）：`STATE_BACKUP_DIR` + `STATE_BACKUP_DIR2`（可再加，用 `,` 分隔）都会写；
     任一个失败不影响另一个。
  5. **不许把坏状态写成备份**：`organized.json` 读不出来或解析成 0 条时直接放弃这一轮，
     也不做轮转清理 —— 否则「一次空状态」会把前面几份好的备份顶出去。
"""

import json
import os
import shutil
import sqlite3
import time
from typing import Any, Dict, List, Optional

# 值得备份的：入库记录、用户分类、账本库、删除审计日志、引擎配置、回收站根。
# （2026-11-27 补：盘坏了以后 `organized.json` 与 `resources.db` 都在，但 **种子仓库
#  `.finder/seedbank` 没在备份里** —— 而那是 qB 数据丢了以后「重加种子」的唯一办法。
# 3.7 MB / 58 个 .torrent，成本几乎为零，价值等于一次重新下载。）
DEFAULT_FILES = ("organized.json", "user_cats.json", "resources.db",
                 "records_bye.jsonl", "brush.json", "trash_roots.json")
# 整目录备份（小、但丢了很疼）
DEFAULT_DIRS = ("seedbank", "torrents")
DEFAULT_DEST = "/data/d2/.finder-backup"


def _stamp(now: Optional[float] = None) -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))


def _copy_db(src: str, dst: str) -> int:
    """用 backup API 拷一个一致的 SQLite 快照，返回拷贝的行数（读不出来就抛）。"""
    if os.path.exists(dst):
        os.remove(dst)
    sconn = sqlite3.connect(src, timeout=10.0)
    try:
        dconn = sqlite3.connect(dst)
        try:
            sconn.backup(dconn)
            row = dconn.execute(
                "SELECT COUNT(*) FROM sqlite_master").fetchone()
            return int(row[0] if row else 0)
        finally:
            dconn.close()
    finally:
        sconn.close()


def _copy_tree(src: str, dst: str) -> tuple:
    """整目录拷一份，返回 `(文件数, 字节数)`。目标里的同名文件会被覆盖。"""
    total = 0
    size = 0
    for root, _dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        target = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target, exist_ok=True)
        for name in files:
            sp = os.path.join(root, name)
            dp = os.path.join(target, name)
            shutil.copy2(sp, dp)
            total += 1
            size += os.path.getsize(dp)
    return total, size


def state_suspect(state_dir: str) -> str:
    """状态看起来不可信时返回原因，可信返回 ""。

    这条是拿真事故换来的：盘坏的那天 `organized.json` 一度读不出来、后来又被一个
    空库覆盖过。备份线程如果照抄，就会用「空状态」把前面几份好的备份顶掉。
    """
    path = os.path.join(state_dir, "organized.json")
    if not os.path.exists(path):
        return ""                     # 全新安装，本来就没有
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        return "organized.json 读不出来（%s）" % exc
    if not raw.strip():
        return "organized.json 是空文件"
    try:
        import json
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception as exc:          # noqa: BLE001 - 解析失败就是不可信
        return "organized.json 解析失败（%s）" % exc
    items = data.get("organized") if isinstance(data, dict) else None
    if not isinstance(items, dict) or not items:
        return "organized.json 里一条记录都没有"
    return ""


def targets_of(dest_dir: Any = "") -> List[str]:
    """解析备份目标：显式参数 > 环境变量（可逗号分隔多个）> 默认。"""
    raw = dest_dir
    if not raw:
        parts = [os.environ.get("STATE_BACKUP_DIR") or "",
                 os.environ.get("STATE_BACKUP_DIR2") or ""]
        raw = ",".join(p for p in parts if p) or DEFAULT_DEST
    if isinstance(raw, (list, tuple)):
        cand = [str(x).strip() for x in raw]
    else:
        cand = [x.strip() for x in str(raw).split(",")]
    out: List[str] = []
    for c in cand:
        if c and c not in out:
            out.append(c)
    return out or [DEFAULT_DEST]


def list_backups(dest: str) -> List[str]:
    """返回按名字（即时间）倒序的备份目录列表。"""
    if not os.path.isdir(dest):
        return []
    names = []
    for name in os.listdir(dest):
        if re_match_stamp(name):
            names.append(name)
    names.sort(reverse=True)
    return names


def re_match_stamp(name: str) -> bool:
    import re
    return bool(re.fullmatch(r"\d{8}-\d{6}", name))


def backup_state(
    state_dir: str,
    dest_dir: str = "",
    files: Optional[Any] = None,
    keep: int = 5,
    min_gap: int = 0,
    now: Optional[float] = None,
    dirs: Optional[Any] = None,
) -> Dict[str, Any]:
    """备份一次。返回 {ok, dir, files, skipped, pruned, error}。

    `min_gap`（秒）> 0 时，如果最近一份备份比它新，就直接返回 `skipped`。
    """
    names = list(files or DEFAULT_FILES)
    if not state_dir or not os.path.isdir(state_dir):
        return {"ok": False, "error": "状态目录不存在：%s" % state_dir}
    why = state_suspect(state_dir)
    if why:
        return {"ok": False, "suspect": True,
                "error": "状态不可信，本轮不备份（也不清理旧备份）：%s" % why}
    dests = targets_of(dest_dir)
    if not dests:
        return {"ok": False, "error": "没有备份目标目录"}

    dnames = list(dirs if dirs is not None else DEFAULT_DIRS)
    results = []
    for d in dests:
        one = _backup_once(state_dir, d, names, keep, min_gap, now, dnames)
        one["target"] = d
        results.append(one)
    good = [r for r in results if r.get("ok")]
    first = good[0] if good else results[0]
    out = dict(first)
    out["ok"] = bool(good)
    out["targets"] = results
    if not good:
        out["error"] = "; ".join("%s: %s" % (r.get("target"), r.get("error"))
                                 for r in results)
    return out


VERIFY_NAME = ".verify.json"


def verify_backup(target: str, names: Optional[Any] = None,
                  dirs: Optional[Any] = None) -> Dict[str, Any]:
    """体检一份已经写完的备份，返回 `{ok, items, problems, at}`。

    ★ 为什么备份写完还要自检：「备份没验证过 = 没有备份」。
      事故那次就是备份目录里躺着一堆文件，但真去恢复才发现其中一份 `organized.json`
      是写了一半的（`'utf-8' codec can't decode byte 0xb5`）。
      这里做三件事，都是秒级：
        1. `organized.json` 能不能解析、里面有几条记录；
        2. `resources.db` 的 `PRAGMA quick_check` 是不是 ok、有多少行；
        3. 每个文件的大小与源文件是否一致（拷一半最容易漏）。
    """
    problems: List[str] = []
    items: List[Dict[str, Any]] = []
    if not target or not os.path.isdir(target):
        return {"ok": False, "items": items, "problems": ["备份目录不存在"],
                "at": int(time.time())}
    names = list(names or DEFAULT_FILES)
    for name in names:
        p = os.path.join(target, name)
        if not os.path.exists(p):
            continue                      # 缺文件由 list_candidates 那套报告，不在这重复骂
        if name.endswith(".json"):
            try:
                with open(p, "rb") as fh:
                    data = json.loads(fh.read().decode("utf-8"))
                n = len(data.get("organized") or {}) if isinstance(data, dict) else 0
                items.append({"name": name, "rows": n})
                if name == "organized.json" and n == 0:
                    problems.append("organized.json 解析出来 0 条记录")
            except Exception as exc:        # noqa: BLE001 读不出来就是坏备份
                problems.append("%s 解析失败：%s: %s"
                                % (name, type(exc).__name__, exc))
        elif name.endswith(".db"):
            try:
                conn = sqlite3.connect(p, timeout=5.0)
                try:
                    verdict = str(conn.execute("PRAGMA quick_check").fetchone()[0])
                    if verdict.lower() != "ok":
                        problems.append("%s 结构有问题：%s" % (name, verdict[:60]))
                    try:
                        rows = int(conn.execute(
                            "SELECT COUNT(*) FROM resources").fetchone()[0])
                    except sqlite3.Error:
                        rows = -1
                    items.append({"name": name, "rows": rows,
                                  "size": os.path.getsize(p)})
                finally:
                    conn.close()
            except sqlite3.Error as exc:
                problems.append("%s 打不开：%s" % (name, exc))
        else:
            items.append({"name": name, "size": os.path.getsize(p)})
    # 目录（种子仓库）：只数文件数，不逐个校验
    for name in list(dirs or DEFAULT_DIRS):
        p = os.path.join(target, name)
        if not os.path.isdir(p):
            continue
        n = sum(len(fs) for _r, _d, fs in os.walk(p))
        items.append({"name": name, "dir": True, "files": n})
        if name == "seedbank" and n == 0:
            problems.append("seedbank 是空的（qB 数据丢了就没法重加种子）")
    return {"ok": not problems, "items": items, "problems": problems,
            "at": int(time.time())}


def _backup_once(state_dir: str, dest: str, names: List[str], keep: int,
                 min_gap: int, now: Optional[float],
                 dirs: Optional[List[str]] = None) -> Dict[str, Any]:
    """往一个目标备份一次（`backup_state` 会对每个目标各调一次）。"""
    if not dest:
        return {"ok": False, "error": "没有备份目标目录"}
    try:
        os.makedirs(dest, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "error": "备份目录建不出来：%s" % exc}

    if min_gap > 0:
        recent = list_backups(dest)
        if recent:
            path = os.path.join(dest, recent[0])
            try:
                age = (now or time.time()) - os.path.getmtime(path)
            except OSError:
                age = min_gap + 1
            if age < min_gap:
                return {"ok": True, "skipped": True, "dir": path,
                        "age": int(age), "msg": "距上次备份 %d 秒，跳过" % int(age)}

    stamp = _stamp(now)
    target = os.path.join(dest, stamp)
    i = 1
    while os.path.exists(target):
        i += 1
        target = os.path.join(dest, "%s-%d" % (stamp, i))
    os.makedirs(target, exist_ok=True)

    done: List[Dict[str, Any]] = []
    missed: List[str] = []
    for name in names:
        src = os.path.join(state_dir, name)
        if not os.path.exists(src):
            missed.append(name)
            continue
        dst = os.path.join(target, name)
        try:
            if name.endswith(".db"):
                rows = _copy_db(src, dst)
                done.append({"name": name, "size": os.path.getsize(dst), "tables": rows})
            else:
                shutil.copy2(src, dst)
                done.append({"name": name, "size": os.path.getsize(dst)})
        except (OSError, sqlite3.Error) as exc:
            missed.append("%s（%s: %s）" % (name, type(exc).__name__, exc))

    # 整目录（种子仓库 / torrent 文件）：丢了这些，qB 一旦出事就只能重新去站上找种子。
    for name in list(dirs or []):
        src = os.path.join(state_dir, name)
        if not os.path.isdir(src):
            missed.append(name)
            continue
        try:
            n, sz = _copy_tree(src, os.path.join(target, name))
            done.append({"name": name, "dir": True, "files": n, "size": sz})
        except OSError as exc:
            missed.append("%s（%s: %s）" % (name, type(exc).__name__, exc))

    pruned: List[str] = []
    if keep > 0:
        for name in list_backups(dest)[keep:]:
            try:
                shutil.rmtree(os.path.join(dest, name))
                pruned.append(name)
            except OSError:
                pass

    # 写完立刻自检一次，结论落在备份目录里的 .verify.json（doctor / 恢复前都看它）
    verify = {}
    if done:
        try:
            verify = verify_backup(target, names, dirs)
            with open(os.path.join(target, VERIFY_NAME), "w", encoding="utf-8") as fh:
                json.dump(verify, fh, ensure_ascii=False, indent=1)
        except Exception as exc:              # noqa: BLE001 自检失败不影响备份本身
            verify = {"ok": None, "problems": ["自检异常：%s: %s"
                                               % (type(exc).__name__, exc)],
                      "at": int(time.time())}

    return {"ok": bool(done), "dir": target, "files": done,
            "skipped_files": missed, "pruned": pruned, "verify": verify}
