#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一块盘的数据搬到另一块盘（宿主侧运行，不在容器里）。

用途：H: 盘要退役、存储搬到 I:。设计约束来自现场：

1. **只搬 downloads（+ 状态目录），不搬 media**。
   库里的文件是「下载区 + 媒体库」硬链接对，普通复制会把每份都拷一遍——
   1.5 TB 的数据会变成 3 TB，目标盘装不下。媒体库那侧到新盘上重建链接
   （容器里跑 `organizer.rebuild_links()`，见 docs/MIGRATE-TO-I.md）。
2. **可以中断、可以续传**。1.5 TB 走 USB 要好几个小时，中间断电/拔盘很正常。
   每拷完一个文件就写一条进度到清单；重跑时「目标已存在且大小一致」就跳过。
3. **搬完必须能验证**。清单里记每个文件的字节数，`verify` 逐个核对；
   少一个都报出来 —— 数据搬家最怕「看起来搬完了」。

用法（在宿主机上，不是容器里）：

    python tools/migrate_disk.py plan   H:/lib I:/lib
    python tools/migrate_disk.py copy   H:/lib I:/lib --jobs 4
    python tools/migrate_disk.py verify H:/lib I:/lib

`plan` 只列清单不动手；`copy` 需要源盘可读（`chkdsk` 之后）；
`verify` 拿清单核对目标盘。
"""

import argparse
import io
import json
import os
import shutil
import sys
import time
from typing import Any, Dict, Iterable, List, Optional

# 默认搬这三样：状态目录（小、不可再生）、下载区（数据本体）、刷流区（可选，通常不用）。
DEFAULT_PARTS = (".finder", "downloads")
MANIFEST_NAME = ".migrate-manifest.json"


def _rel_parts(root: str) -> List[str]:
    """校一下根路径，返回 [root]。"""
    r = os.path.abspath(str(root or "").replace("\\", "/"))
    if not r:
        raise ValueError("根路径不能为空")
    return [r]


def join_parts(root: str, parts: Iterable[str]) -> List[str]:
    return [os.path.join(os.path.abspath(root), p) for p in parts]


def file_plan(src_root: str, dst_root: str, parts: Iterable[str] = DEFAULT_PARTS,
              max_files: int = 0) -> Dict[str, Any]:
    """列出要搬的文件（相对路径 + 字节数）。不动手。

    返回 {ok, entries[], bytes, missing_parts[], src_root, dst_root}
    `entries` 里每条：{rel, size, mtime, src, dst}
    """
    seen = set()
    entries: List[Dict[str, Any]] = []
    missing: List[str] = []
    unreadable: List[str] = []
    empty: List[str] = []
    total = 0
    stop = False
    for part in parts:
        sp = os.path.join(os.path.abspath(src_root), part)
        try:
            st_part = os.stat(sp)
        except FileNotFoundError:
            missing.append(part)
            continue
        except OSError as exc:
            # 「名字都解析不出来」也属于读不出来（1392 / EIO），不能算「不存在」——
            # 后者会让人以为「这个子目录本来就没有」，从而安心地只搬另一半。
            errs0 = ["%s：%s" % (part, exc)]
            unreadable.extend(errs0)
            continue
        if not os.path.isdir(sp):
            missing.append(part)
            continue
        found = 0
        errs: List[str] = []

        def _onerror(exc, _part=part):
            # ★ os.walk 默认**吞掉**目录读取错误（直接当空目录继续）。
            #   2026-11-26 现场：`H:\lib\.finder` 能 stat、名字却解析不了，
            #   列目录报 1392 —— 若不接管 onerror，就会得出「这里没有文件」，
            #   然后高高兴兴宣布「没有可搬的文件」。读不到 ≠ 没有，必须报出来。
            errs.append("%s：%s" % (_part, exc))

        for dirpath, _dirnames, filenames in os.walk(sp, onerror=_onerror):
            for name in filenames:
                src = os.path.join(dirpath, name)
                rel = os.path.relpath(src, os.path.abspath(src_root))
                if rel in seen:
                    continue
                seen.add(rel)
                found += 1
                try:
                    st = os.stat(src)
                except OSError:
                    # 读不出来的文件也要进清单（标 size=-1），交给 verify 去报 ——
                    # 悄悄跳过正是「搬完了但少东西」的来源。
                    entries.append({"rel": rel, "size": -1, "mtime": 0, "src": src,
                                    "dst": os.path.join(os.path.abspath(dst_root), rel)})
                    continue
                total += st.st_size
                entries.append({"rel": rel, "size": int(st.st_size),
                                "mtime": int(st.st_mtime), "src": src,
                                "dst": os.path.join(os.path.abspath(dst_root), rel)})
                if max_files and len(entries) >= max_files:
                    stop = True
                    break
            if stop:
                break
        if errs:
            unreadable.extend(errs)
        elif found == 0:
            empty.append(part)
        if stop:
            break
    return {"ok": bool(entries) and not unreadable, "entries": entries, "bytes": total,
            "missing_parts": missing, "unreadable_parts": unreadable,
            "empty_parts": empty,
            "src_root": os.path.abspath(src_root), "dst_root": os.path.abspath(dst_root)}


def _manifest_path(dst_root: str) -> str:
    return os.path.join(os.path.abspath(dst_root), MANIFEST_NAME)


def load_manifest(dst_root: str) -> Dict[str, Any]:
    p = _manifest_path(dst_root)
    try:
        with io.open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_manifest(dst_root: str, data: Dict[str, Any]) -> None:
    p = _manifest_path(dst_root)
    tmp = p + ".tmp"
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, p)


def _same(src: str, dst: str) -> bool:
    """目标已存在且大小一致就算搬过（mtime 不参与：跨文件系统精度不同）。"""
    try:
        a = os.stat(src)
        b = os.stat(dst)
    except OSError:
        return False
    return a.st_size == b.st_size


def copy_plan(plan: Dict[str, Any], dst_root: str = "", resume: bool = True,
              dry_run: bool = False, jobs: int = 1) -> Dict[str, Any]:
    """按清单搬，逐文件记账（可中断）。返回统计。

    `jobs` 现在只用于统计展示：真正的并发复制会打乱 9P/USB 的顺序读优势，
    现场实测串行更稳（而且数量级是「小时」，不是「分钟」）。保留参数是为了
    CLI 兼容与将来换实现。
    """
    dst = dst_root or plan.get("dst_root") or ""
    entries = list(plan.get("entries") or [])
    man = load_manifest(dst)
    done = set((man.get("done") or []) if resume else [])
    stat = {"copied": 0, "skipped": 0, "failed": 0, "bytes": 0,
            "errors": [], "dry_run": bool(dry_run), "jobs": int(jobs or 1)}
    for e in entries:
        rel, src, dpath, size = e.get("rel"), e.get("src"), e.get("dst"), int(e.get("size") or 0)
        # ★ 判据只看**目标盘上的实际状态**，不信清单：
        #   清单只是「搬到哪儿了」的记账，半截文件、被删掉的副本都得靠现场核对。
        #   第一版拿 `rel in done` 当权威，测试立刻抓红（删掉的目标文件永远补不回来）。
        if resume and _same(src, dpath):
            stat["skipped"] += 1
            done.add(rel)
            continue
        if dry_run:
            stat["copied"] += 1
            stat["bytes"] += max(size, 0)
            continue
        try:
            os.makedirs(os.path.dirname(dpath), exist_ok=True)
            tmp = dpath + ".migrating"
            shutil.copy2(src, tmp)
            os.replace(tmp, dpath)
            stat["copied"] += 1
            stat["bytes"] += max(size, 0)
            done.add(rel)
        except OSError as exc:
            stat["failed"] += 1
            stat["errors"].append("%s：%s" % (rel, exc))
        # 每 200 个文件落一次盘：太频繁会拖慢（每次都是 fsync），太少丢失重做太多。
        if not dry_run and (stat["copied"] + stat["failed"]) % 200 == 0:
            save_manifest(dst, {"at": int(time.time()), "done": sorted(done),
                                "src_root": plan.get("src_root"), "dst_root": dst})
    if not dry_run:
        save_manifest(dst, {"at": int(time.time()), "done": sorted(done),
                            "src_root": plan.get("src_root"), "dst_root": dst,
                            "bytes": stat["bytes"]})
    return stat


def verify(plan: Dict[str, Any], dst_root: str = "") -> Dict[str, Any]:
    """核对目标盘：逐个文件比大小。少一个/大小不对都报出来。"""
    dst = dst_root or plan.get("dst_root") or ""
    entries = list(plan.get("entries") or [])
    out = {"checked": 0, "ok": 0, "missing": [], "mismatch": [], "src_unreadable": 0}
    for e in entries:
        out["checked"] += 1
        rel = e.get("rel")
        dpath = e.get("dst") or os.path.join(os.path.abspath(dst), rel or "")
        want = int(e.get("size") or 0)
        if want < 0:
            out["src_unreadable"] += 1
            continue
        try:
            got = os.stat(dpath).st_size
        except OSError:
            out["missing"].append(rel)
            continue
        if got == want:
            out["ok"] += 1
        else:
            out["mismatch"].append({"rel": rel, "want": want, "got": got})
    out["complete"] = (not out["missing"] and not out["mismatch"]
                       and not out["src_unreadable"])
    return out


def human_bytes(n: Any) -> str:
    try:
        x = float(n or 0)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if x < 1024 or unit == "TB":
            return ("%.1f %s" % (x, unit)) if unit != "B" else ("%d B" % x)
        x /= 1024
    return "%.1f TB" % x


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="把一块盘的数据搬到另一块盘（只搬 downloads + .finder）")
    ap.add_argument("action", choices=("plan", "copy", "verify"))
    ap.add_argument("src", help="源盘根，例如 H:/lib")
    ap.add_argument("dst", help="目标盘根，例如 I:/lib")
    ap.add_argument("--parts", default=",".join(DEFAULT_PARTS),
                    help="要搬的子目录，逗号分隔（默认 .finder,downloads）")
    ap.add_argument("--jobs", type=int, default=1, help="预留参数，当前串行最稳")
    ap.add_argument("--no-resume", action="store_true", help="不信清单，全部重拷")
    ap.add_argument("--dry-run", action="store_true", help="只统计不动手")
    args = ap.parse_args(argv)

    parts = [p.strip() for p in (args.parts or "").split(",") if p.strip()]
    plan = file_plan(args.src, args.dst, parts)
    if plan.get("unreadable_parts"):
        # 名字能 stat、内容列不出来（NTFS 索引损坏 1392 就是这样）：
        # 这时候谈「复制」没有意义，先去修盘。
        print("源盘读不出来，先修盘再搬：")
        for x in plan["unreadable_parts"]:
            print("  " + x)
        print("处置：退出 Docker Desktop → 重启 → chkdsk H: /f → 查 SMART（见 docs/RECOVERY.md）")
        return 3
    if not plan["entries"]:
        print("没有可搬的文件（源目录读不出来？）缺的子目录：%s"
              % (", ".join(plan["missing_parts"]) or "无"))
        return 2
    if plan["missing_parts"]:
        print("注意：源盘上找不到这些子目录，跳过：%s" % ", ".join(plan["missing_parts"]))
    if plan.get("empty_parts"):
        print("注意：这些子目录是空的（真的空？还是读不到？）：%s"
              % ", ".join(plan["empty_parts"]))
    print("清单：%d 个文件，共 %s" % (len(plan["entries"]), human_bytes(plan["bytes"])))

    if args.action == "plan":
        for e in plan["entries"][:20]:
            print("  %-60s %s" % (e["rel"][:60], human_bytes(e["size"])))
        if len(plan["entries"]) > 20:
            print("  … 另外 %d 个" % (len(plan["entries"]) - 20))
        return 0

    if args.action == "copy":
        t0 = time.time()
        st = copy_plan(plan, resume=not args.no_resume, dry_run=args.dry_run,
                       jobs=args.jobs)
        print("复制完成：新增 %d，跳过（已存在）%d，失败 %d，%s，用时 %.1fs"
              % (st["copied"], st["skipped"], st["failed"],
                 human_bytes(st["bytes"]), time.time() - t0))
        for er in st["errors"][:10]:
            print("  失败：" + er)
        return 0 if not st["failed"] else 1

    v = verify(plan)
    print("核对：%d 个文件，OK %d，缺失 %d，大小不符 %d，源不可读 %d"
          % (v["checked"], v["ok"], len(v["missing"]), len(v["mismatch"]),
             v["src_unreadable"]))
    for rel in v["missing"][:10]:
        print("  缺失：" + rel)
    for m in v["mismatch"][:10]:
        print("  大小不符：%s（应有 %s，实际 %s）"
              % (m["rel"], human_bytes(m["want"]), human_bytes(m["got"])))
    print("结论：%s" % ("搬完了，可以改 D1_ROOT 切换" if v["complete"] else "还不完整，别切换"))
    return 0 if v["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
