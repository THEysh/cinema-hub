#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从备份里把状态装回去（`state_backup` 的反向操作）。

起因：2026-11-26 双盘事故时 `organized.json` 一度读不出来，我们靠
`organized.json.bak-*` 手工挑了一份重建 —— 那一步全靠人肉判断「哪份能用」。
备份如果从没演练过，等于没有备份，所以这里把「检查 + 装回去」做成工具：

  `list`     列出某个备份目标里的所有备份（新的在前），带每份的健康摘要
  `check`    只体检一份备份：organized.json 能否解析、有几条记录、库能不能查
  `restore`  真装回去（默认 dry-run，加 `--yes` 才动手；动手前先把现状另存一份）

两条硬规矩：
  1. **只装健康的备份**：`organized.json` 解析不开、或一条记录都没有、或
     `resources.db` 的 `PRAGMA quick_check` 不过 —— 一律拒绝（`state_backup`
     那边的 `state_suspect()` 是同一个判断的入向版本）；
  2. **动手前先留退路**：把目标目录现有文件抄到 `<state_dir>.pre-restore-<时间戳>`，
     装错了还能退回来。

用法（容器停着的时候跑，容器开着改 .finder 会被内存快照覆盖）：
    python tools/state_restore.py list --dest /data/d2/.finder-backup
    python tools/state_restore.py check /data/d2/.finder-backup/20261126-120000
    python tools/state_restore.py restore /data/d2/.finder-backup/20261126-120000 \
        --to /data/.finder --yes
"""

import json
import os
import shutil
import sqlite3
import sys
import time
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import state_backup as SB                                  # noqa: E402


def _db_check(path: str) -> Dict[str, Any]:
    """体检一个 sqlite 备份：能不能打开、quick_check 过不过、resource 有几行。"""
    try:
        conn = sqlite3.connect(path, timeout=10.0)
    except sqlite3.Error as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
        verdict = str(row[0] if row else "")
        if verdict.lower() != "ok":
            return {"ok": False, "error": "quick_check: %s" % verdict[:120]}
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        rows = -1
        if "resources" in tables:
            rows = int(conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0])
        return {"ok": True, "tables": len(tables), "rows": rows}
    except sqlite3.Error as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    finally:
        conn.close()


def inspect_backup(src_dir: str) -> Dict[str, Any]:
    """体检一份备份目录。返回 {ok, dir, at, records, files:[…], why}。"""
    out: Dict[str, Any] = {"ok": False, "dir": src_dir, "files": [], "why": "",
                           "records": 0, "at": 0}
    if not src_dir or not os.path.isdir(src_dir):
        out["why"] = "备份目录不存在：%s" % src_dir
        return out
    base = os.path.basename(os.path.normpath(src_dir))
    if SB.re_match_stamp(base):
        try:
            out["at"] = int(time.mktime(time.strptime(base[:-3] if base.endswith(
                "-1") else base, "%Y%m%d-%H%M%S")))
        except ValueError:
            out["at"] = 0
    problems: List[str] = []
    for name in SB.DEFAULT_FILES:
        path = os.path.join(src_dir, name)
        item: Dict[str, Any] = {"name": name, "present": os.path.exists(path)}
        if item["present"]:
            item["size"] = os.path.getsize(path)
            if name.endswith(".db"):
                chk = _db_check(path)
                item.update(chk)
                if not chk.get("ok"):
                    problems.append("%s 打不开或校验不过（%s）"
                                    % (name, chk.get("error")))
            elif name == "organized.json":
                try:
                    with open(path, "rb") as fh:
                        data = json.loads(fh.read().decode("utf-8", "replace"))
                    items = data.get("organized") if isinstance(data, dict) else None
                    n = len(items) if isinstance(items, dict) else 0
                    item["records"] = n
                    out["records"] = n
                    if not n:
                        problems.append("organized.json 里一条记录都没有")
                except Exception as exc:          # noqa: BLE001 - 解析失败即不可信
                    item["parse_error"] = "%s: %s" % (type(exc).__name__, exc)
                    problems.append("organized.json 解析失败（%s）"
                                    % item["parse_error"])
        out["files"].append(item)
    # 整目录（种子仓库 / torrent 文件）：没它们，qB 一旦丢数据就只能重新去站上找种。
    for name in SB.DEFAULT_DIRS:
        path = os.path.join(src_dir, name)
        if not os.path.isdir(path):
            continue
        try:
            n = sum(len(fs) for _r, _d, fs in os.walk(path))
        except OSError:
            n = 0
        out["files"].append({"name": name + "/", "present": True, "dir": True,
                             "files": n, "size": 0})
    if not any(f["present"] for f in out["files"]):
        problems.append("这份备份里一个状态文件都没有")
    out["why"] = "；".join(problems)
    out["ok"] = not problems
    return out


def list_candidates(dest: str, limit: int = 20) -> List[Dict[str, Any]]:
    """列某个备份目标里的备份（新的在前），每份带健康摘要。"""
    out: List[Dict[str, Any]] = []
    for name in SB.list_backups(dest)[:max(1, int(limit))]:
        path = os.path.join(dest, name)
        info = inspect_backup(path)
        out.append({"name": name, "dir": path, "ok": info["ok"],
                    "records": info["records"], "why": info["why"]})
    return out


def pick_latest_good(dest: str) -> Optional[str]:
    """挑最新一份健康的备份；都不健康返回 None。"""
    for row in list_candidates(dest, limit=50):
        if row["ok"]:
            return row["dir"]
    return None


def restore(
    src_dir: str,
    state_dir: str,
    files: Optional[Any] = None,
    dry_run: bool = True,
    keep_copy: bool = True,
    now: Optional[float] = None,
    dirs: Optional[Any] = None,
) -> Dict[str, Any]:
    """把一份备份装回 `state_dir`。

    `dry_run=True`（默认）只报告将要做什么，一个字都不写；
    `keep_copy=True` 先把目标目录现有状态抄到 `<state_dir>.pre-restore-<时间戳>`。
    """
    info = inspect_backup(src_dir)
    if not info["ok"]:
        return {"ok": False, "error": "这份备份不可用：%s" % info["why"],
                "inspect": info}
    names = list(files or SB.DEFAULT_FILES)
    plan = []
    for name in names:
        src = os.path.join(src_dir, name)
        if not os.path.exists(src):
            continue
        plan.append({"name": name, "size": os.path.getsize(src),
                     "to": os.path.join(state_dir, name)})
    dnames = list(dirs if dirs is not None else SB.DEFAULT_DIRS)
    for name in dnames:
        src = os.path.join(src_dir, name)
        if not os.path.isdir(src):
            continue
        plan.append({"name": name + "/", "dir": True, "src": src,
                     "n": sum(len(fs) for _r, _d, fs in os.walk(src)),
                     "to": os.path.join(state_dir, name)})
    if not plan:
        return {"ok": False, "error": "备份里没有可装的文��（%s）" % src_dir,
                "inspect": info}
    out: Dict[str, Any] = {"ok": True, "dry_run": bool(dry_run),
                           "src": src_dir, "to": state_dir,
                           "files": plan, "safety": "", "inspect": info}
    if dry_run:
        out["msg"] = "（演练）将从 %s 装回 %d 个文件" % (src_dir, len(plan))
        return out

    safety = ""
    if keep_copy and os.path.isdir(state_dir):
        safety = "%s.pre-restore-%s" % (
            state_dir.rstrip("/\\"), SB._stamp(now))
        try:
            os.makedirs(safety, exist_ok=True)
            for name in names:
                cur = os.path.join(state_dir, name)
                if os.path.exists(cur):
                    if name.endswith(".db"):
                        SB._copy_db(cur, os.path.join(safety, name))
                    else:
                        shutil.copy2(cur, os.path.join(safety, name))
        except (OSError, sqlite3.Error) as exc:
            return {"ok": False, "error": "现状另存失败，不敢动手（%s: %s）"
                    % (type(exc).__name__, exc)}
    out["safety"] = safety

    done, failed = [], []
    try:
        os.makedirs(state_dir, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "error": "状态目录建不出来：%s" % exc, "safety": safety}
    for item in plan:
        name = item["name"]
        src = os.path.join(src_dir, name)
        dst = item["to"]
        try:
            if item.get("dir"):
                # 整目录：**合进去**，不删目标里已有的文件（可能比备份还新）
                n, sz = SB._copy_tree(src, dst)
                done.append({"name": name, "dir": True, "files": n, "size": sz})
            elif name.endswith(".db"):
                SB._copy_db(src, dst)      # 用 sqlite backup，避免拷到半页状态
                done.append({"name": name, "size": os.path.getsize(dst)})
            else:
                shutil.copy2(src, dst)
                done.append({"name": name, "size": os.path.getsize(dst)})
        except (OSError, sqlite3.Error) as exc:
            failed.append("%s（%s: %s）" % (name, type(exc).__name__, exc))
    out["restored"] = done
    out["failed"] = failed
    out["ok"] = not failed
    if failed:
        out["error"] = "；".join(failed)
    return out


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd = argv[0]
    args = argv[1:]
    dest = ""
    to = ""
    yes = False
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--dest", "--to") and i + 1 < len(args):
            if a == "--dest":
                dest = args[i + 1]
            else:
                to = args[i + 1]
            i += 2
            continue
        if a == "--yes":
            yes = True
            i += 1
            continue
        rest.append(a)
        i += 1

    if cmd == "list":
        dest = dest or SB.targets_of("")[0]
        rows = list_candidates(dest)
        if not rows:
            print("[--] %s 里没有备份" % dest)
            return 1
        for r in rows:
            print("[%s] %s 记录 %d 条 %s" % ("OK" if r["ok"] else "--", r["name"],
                                            r["records"], r["why"]))
        return 0

    if cmd == "check":
        if not rest:
            print("用法：check <备份目录>")
            return 2
        info = inspect_backup(rest[0])
        print("[%s] %s" % ("OK" if info["ok"] else "--", info["dir"]))
        print("  记录 %d 条 %s" % (info["records"], info["why"]))
        for f in info["files"]:
            print("  - %-20s %s" % (f["name"],
                                    ("{} 字节".format(f.get("size")) if f["present"]
                                     else "缺")))
        return 0 if info["ok"] else 1

    if cmd == "restore":
        if not rest or not to:
            print("用法：restore <备份目录> --to <状态目录> [--yes]")
            return 2
        res = restore(rest[0], to, dry_run=not yes)
        if not res.get("ok"):
            print("[--] %s" % res.get("error"))
            return 1
        if res.get("dry_run"):
            print("[演练] %s" % res.get("msg"))
            print("       确认无误后加 --yes 真装（会先另存现状）")
            return 0
        print("[OK] 装回 %d 个文件；现状另存在 %s"
              % (len(res.get("restored") or []), res.get("safety") or "（未另存）"))
        return 0

    print("不认识的命令：%s" % cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main())
