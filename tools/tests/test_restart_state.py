# -*- coding: utf-8 -*-
"""重启 / 崩溃时的状态一致性（第三十三轮）。

这一面问的是：进程在「刚把文件挪进回收站、还没写清单」那一刻被杀，
或者清单写了一半，之后会发生什么？用户以为「7 天内还能还原」的东西，
是不是其实已经没救了？

核心结论（下面的用例守着）：
  · 清单必须**逐条落盘**（`manifest.jsonl` 追加 + flush），不能最后一次性写；
  · 盘上有文件但清单里没有 → 这一批**绝不自动清掉**（`trash_sweep` 跳过）；
  · 半行 JSON（写到一半崩了）读的时候直接跳过，不许让整个回收站读不出来。
"""
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import organizer as O                                    # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def main():
    print("[1] 挪一个文件就立刻有一行清单（不是最后一次性写）")
    tmp = tempfile.mkdtemp(prefix="trash_")
    root = os.path.join(tmp, "d1")
    trash_root = os.path.join(root, ".trash")
    os.makedirs(os.path.join(root, "downloads"), exist_ok=True)
    f1 = os.path.join(root, "downloads", "a.mkv")
    f2 = os.path.join(root, "downloads", "b.mkv")
    io_write(f1, 100)
    io_write(f2, 200)
    saved = []
    try:
        saved += O.patch_attr("DISKS", [{"id": "d1", "root": root}]) \
            if hasattr(O, "patch_attr") else []
    except Exception:
        pass
    # organizer 没有 patch_attr（那是 streamer 的），直接临时改模块变量
    old_disks = O.DISKS
    try:
        O.DISKS = [{"id": "d1", "root": root}]
        out = O.trash_paths([f1])
        check(out["moved"] == 1, "挪走 1 个", out)
        batch = out["batch"]
        jl = os.path.join(trash_root, batch, "manifest.jsonl")
        check(os.path.exists(jl), "清单是 jsonl 且立刻存在", jl)
        lines = [x for x in open(jl, encoding="utf-8").read().splitlines() if x.strip()]
        check(len(lines) == 1, "一个文件一行", len(lines))
        rec = json.loads(lines[0])
        check(rec.get("from") == f1 or rec.get("dl") == f1, "行里记着原路径", rec)

        print("\n[2] 第二个文件挪到一半「进程被杀」：清单只有第一行，但第一行仍可还原")
        # 模拟：把第二个文件直接塞进批次目录（像崩溃前刚 rename 完、还没写行）
        half = os.path.join(trash_root, batch, "deadbeef-b.mkv")
        os.replace(f2, half)
        bs = O.trash_batches()
        b = [x for x in bs if x["batch"] == batch][0]
        check(b["files"] == 1, "清单 1 条", b["files"])
        check(b["on_disk"] == 2, "盘上 2 个文件", b.get("on_disk"))
        check(b["unknown"] == 1, "识别出 1 个没归属的文件", b.get("unknown"))

        print("\n[3] 这种批次不许立刻被清掉（多给一个完整周期）")
        # 单独造一个「只有文件、没有清单」的批次来测清理策略，别动上面那批
        ub = os.path.join(trash_root, "20200101-000000")
        os.makedirs(ub, exist_ok=True)
        io_write(os.path.join(ub, "orphan.mkv"), 50)
        old_keep = O.TRASH_KEEP_DAYS
        old_last = dict(O._trash_last)
        O.TRASH_KEEP_DAYS = 7.0
        eight = time.time() - 8 * 86400
        os.utime(ub, (eight, eight))            # 8 天前：超过 7 天，没到 14 天
        O._trash_last["ts"] = 0.0
        try:
            n = O.trash_sweep(force=True)
        finally:
            O._trash_last.update(old_last)
        check(n == 0 and os.path.isdir(ub), "过期但没过两个周期 → 留着", n)
        twenty = time.time() - 20 * 86400
        os.utime(ub, (twenty, twenty))          # 20 天前：超过两个周期
        O._trash_last["ts"] = 0.0
        try:
            n2 = O.trash_sweep(force=True)
        finally:
            O.TRASH_KEEP_DAYS = old_keep
            O._trash_last.update(old_last)
        check(n2 == 1 and not os.path.isdir(ub), "超过两个周期才清掉", n2)

        print("\n[4] 有清单的那些照常能还原（崩之前那一条）")
        r = O.trash_restore(batch=batch)
        check(r["restored"] == 1, "还原 1 个", r)
        check(os.path.exists(f1), "文件回到原位", f1)

        print("\n[5] 清单写坏（半行 JSON）不许把整个回收站读崩")
        b2 = os.path.join(trash_root, "20260101-000000")
        os.makedirs(b2, exist_ok=True)
        io_write(os.path.join(b2, "x-a.mkv"), 10)
        with open(os.path.join(b2, "manifest.jsonl"), "w", encoding="utf-8") as fh:
            fh.write('{"from": "/tmp/a.mkv", "to": "%s/x-a.mkv", "size": 10}\n'
                     % b2.replace("\\", "/"))
            fh.write('{"from": "/tmp/b.mkv", "to": ')      # 半行
        items = O._trash_manifest_read(b2)
        check(len(items) == 1, "跳过半行、留下完整那条", len(items))
        bs2 = O.trash_batches()
        check(any(x["batch"] == "20260101-000000" for x in bs2), "批次仍能列出来")
    finally:
        O.DISKS = old_disks
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n[6] 接口把「有文件没清单」如实报出来")
    srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"unknown": sum(int(b.get("unknown") or 0) for b in bs)' in srv,
          "/api/trash 汇总 unknown")

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过")
    return 0


def io_write(path, n):
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"A" * max(0, n - 4))


if __name__ == "__main__":
    sys.exit(main())
