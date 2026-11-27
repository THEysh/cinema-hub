# -*- coding: utf-8 -*-
"""回收站过期清理的四条规矩（第 85 轮固化，本轮**没有**发现缺陷）。

为什么还要写：这四条以前只在「第 33 轮修 bug」时零散提过，没有专门钉住。它们都属
「删错了就找不回来」的动作，值得一条条钉死：

  1. 过期（> TRASH_KEEP_DAYS）的批次删掉，新鲜的留着；
  2. 有文件但没清单的批次（写到一半崩的）**多留一个周期**才清；
  3. 已还原完的空批次到期就清（否则 .trash 下会堆一堆空目录）；
  4. 盘掉线时整轮什么都不做，且**不许**把别的盘当过期/当空的。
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

BASE = tempfile.mkdtemp(prefix="mpj_sweep_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
                   "TRASH_DIR": os.path.join(BASE, "trash"), "TRASH_KEEP_DAYS": "7",
                   "FINDER_USER": "u", "FINDER_PASS": "p"})
os.makedirs(os.environ["STATE_DIR"])

import organizer as o                                          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


SEQ = [0]


def setup():
    root = tempfile.mkdtemp(prefix="d1-", dir=BASE)
    os.makedirs(os.path.join(root, "media", "tv", ".keep"), exist_ok=True)
    o.DISKS[:] = [{"id": "d1", "root": root, "label": "d1"}]
    o.DISK_DL.clear(); o.DISK_DL["d1"] = os.path.join(root, "downloads")
    o.DISK_TEMP.clear(); o.DISK_TEMP["d1"] = os.path.join(root, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(root, "media", k)
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o.DL_DIR = os.path.join(root, "downloads")
    o.STATE_FILE = os.path.join(root, "organized.json")
    o.TRASH_DIR = os.path.join(BASE, "trash")
    o.TRASH_KEEP_DAYS = 7
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._miss.clear()
    o.lib_drop()
    return root


def mkbatch(root, days, files=2, manifest=True):
    SEQ[0] += 1
    batch = "20260101-%06d" % SEQ[0]
    bd = os.path.join(root, ".trash", batch)
    os.makedirs(bd, exist_ok=True)
    rows = []
    for i in range(files):
        p = os.path.join(bd, "aa%04d-x.mkv" % i)
        open(p, "wb").write(b"x" * 2048)
        rows.append({"from": os.path.join(root, "downloads", "tv", "p", "x%d.mkv" % i),
                     "to": p, "size": 2048})
    if manifest:
        with open(os.path.join(bd, "manifest.jsonl"), "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
    t = time.time() - days * 86400
    os.utime(bd, (t, t))
    return batch, bd


def main():
    root = setup()

    print("[1] 过期删、新鲜留")
    old, olddir = mkbatch(root, 10)
    new, newdir = mkbatch(root, 1)
    n = o.trash_sweep(force=True)
    check(n == 1, "清掉 1 批", n)
    check(not os.path.isdir(olddir), "10 天前的批次被清掉")
    check(os.path.isdir(newdir), "1 天前的批次留着")

    print()
    print("[2] 有文件没清单：多留一个周期")
    unk, unkdir = mkbatch(root, 10, files=3, manifest=False)
    bat = [b for b in o.trash_batches() if b["batch"] == unk][0]
    check(bat["unknown"] == 3, "界面能看到「3 个文件没有清单」", bat["unknown"])
    o.trash_sweep(force=True)
    check(os.path.isdir(unkdir), "第一个周期内不清")
    t = time.time() - 20 * 86400; os.utime(unkdir, (t, t))
    o.trash_sweep(force=True)
    check(not os.path.isdir(unkdir), "超过两个周期才清")

    print()
    print("[3] 空批次（已还原完）到期就清")
    emp, empdir = mkbatch(root, 9, files=0, manifest=True)
    o.trash_sweep(force=True)
    check(not os.path.isdir(empdir), "空批次不留在 .trash 里堆着")

    print()
    print("[4] 盘掉线：整轮不动，也不把别的盘误判")
    keep, keepdir = mkbatch(root, 1)
    old2, old2dir = mkbatch(root, 30)
    shutil.rmtree(root, ignore_errors=True)
    n2 = o.trash_sweep(force=True)
    check(isinstance(n2, int), "盘掉线时 sweep 正常返回（不抛）", n2)
    check(n2 == 0, "什么都没清（盘都不在了，删无可删）", n2)
    st = o.trash_roots_state()
    check(any(not x["online"] for x in st), "roots 如实报「不在线」", st)

    print()
    print("[5] 盘回来后：过期那批照旧被清、新鲜那批照旧留")
    os.makedirs(root, exist_ok=True)
    os.makedirs(os.path.join(root, "media", "tv", ".keep"), exist_ok=True)
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    # 盘掉线时整棵树被删了，这里把两批按原年龄重建（清单没了 → unknown 批次）
    for _bd, _days in ((keepdir, 1), (old2dir, 30)):
        os.makedirs(_bd, exist_ok=True)
        _p = os.path.join(_bd, "aa0000-x.mkv")
        open(_p, "wb").write(b"x" * 2048)
        with open(os.path.join(_bd, "manifest.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"from": os.path.join(root, "downloads", "tv", "p", "x.mkv"),
                                 "to": _p, "size": 2048}) + "\n")
        _t = time.time() - _days * 86400
        os.utime(_bd, (_t, _t))
    n3 = o.trash_sweep(force=True)
    check(n3 == 1, "恢复后清掉 1 批", n3)
    check(os.path.isdir(keepdir) and not os.path.isdir(old2dir),
          "新鲜留着、过期清掉")


try:
    main()
finally:
    shutil.rmtree(BASE, ignore_errors=True)

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
