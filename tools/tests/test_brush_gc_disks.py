# -*- coding: utf-8 -*-
"""刷流对账（`/api/brush/gc`）在多盘 / 盘掉线时的口径。

★ 2026-11-21（第 84 轮）：`gc()` 第 3 步对读不到的 brush 根直接 `continue`，报告里
  `orphans` 就是 0，界面随即宣布「记录、种子、磁盘三方一致」—— 而那块盘里的残留
  根本没查。这是红线 R2「读不到写成 0」的又一次变形：不报错、不提示、结论是错的。
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_gcd_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
                   "FINDER_USER": "u", "FINDER_PASS": "p"})
os.makedirs(os.environ["STATE_DIR"])

import brush as B                                              # noqa: E402
import organizer as O                                          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def setup():
    r1 = os.path.join(BASE, "d1")
    r2 = os.path.join(BASE, "d2")
    for r in (r1, r2):
        os.makedirs(os.path.join(r, "brush"), exist_ok=True)
    O.DISKS[:] = [{"id": "d1", "root": r1, "label": "d1"},
                  {"id": "d2", "root": r2, "label": "d2"}]
    O.DISK_DL.clear()
    O.DISK_DL["d1"] = os.path.join(r1, "downloads")
    O.DISK_DL["d2"] = os.path.join(r2, "downloads")
    O.DISK_TEMP.clear()
    O.DISK_TEMP["d1"] = os.path.join(r1, "temp")
    O.DISK_TEMP["d2"] = os.path.join(r2, "temp")
    O.lib_drop()
    O._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    O._snap_refresh()
    B._state = {"config": dict(B.DEFAULTS), "items": {}, "stats": {"added": 0, "deleted": 0, "uploaded": 0}}
    return r1, r2


def mkfile(path, n=1024):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"x" * n)
    return path


def main():
    r1, r2 = setup()
    print("[1] 两块盘都在：各报一行，残留按盘计数")
    mkfile(os.path.join(r1, "brush", "包一", "a.mkv"))
    mkfile(os.path.join(r2, "brush", "包二", "b.mkv"))
    B._qb_brush_map = lambda: ({}, True)
    B._all_referenced = lambda: set()
    rep = B.gc(dry=True)
    check(rep.get("error") is None, "没有整体错误", rep.get("error"))
    ids = [x.get("id") for x in rep.get("disks") or []]
    check(ids == ["d1", "d2"], "两块盘都出现在 disks 里", ids)
    check(rep.get("offline") == 0, "offline=0", rep.get("offline"))
    check([x.get("orphans") for x in rep["disks"]] == [1, 1],
          "每块盘各 1 项残留", [(x.get("id"), x.get("orphans")) for x in rep["disks"]])
    check(all((o.get("disk") or "") in ("d1", "d2") for o in rep["orphans"]),
          "每个残留项都带 disk", [o.get("disk") for o in rep["orphans"]])

    print()
    print("[2] d2 掉线：不许算成「没有残留」，必须报 offline")
    shutil.rmtree(r2, ignore_errors=True)
    rep2 = B.gc(dry=True)
    check(rep2.get("offline") == 1, "offline=1", rep2.get("offline"))
    d2 = [x for x in rep2["disks"] if x.get("id") == "d2"][0]
    check(d2.get("error") != "", "d2 那一行带原因", d2.get("error"))
    check(d2.get("orphans") == 0 and d2.get("online") is False, "d2 没报残留、也不说在线", d2)
    check(len(rep2["orphans"]) == 1, "只统计在线那块盘的残留（1 项）", len(rep2["orphans"]))

    print()
    print("[3] 目录还在但读不动（9p 半死）：同样要报")
    os.makedirs(os.path.join(r2, "brush"), exist_ok=True)
    real_listdir = os.listdir

    def boom(p):
        if os.path.normcase(p).endswith(os.path.join("d2", "brush")):
            raise OSError(5, "I/O error")
        return real_listdir(p)
    os.listdir = boom
    try:
        rep3 = B.gc(dry=True)
    finally:
        os.listdir = real_listdir
    check(rep3.get("offline") == 1, "读不动也计入 offline", rep3.get("offline"))
    d2b = [x for x in rep3["disks"] if x.get("id") == "d2"][0]
    check("读不动" in (d2b.get("error") or ""), "原因写「读不动」", d2b.get("error"))

    print()
    print("[4] brush 目录还没建（全新环境）：算在线、0 残留，不算掉线")
    r3 = os.path.join(BASE, "d3")
    os.makedirs(r3, exist_ok=True)
    O.DISKS[:] = [{"id": "d1", "root": r1}, {"id": "d3", "root": r3}]
    rep4 = B.gc(dry=True)
    d3 = [x for x in rep4["disks"] if x.get("id") == "d3"][0]
    check(rep4.get("offline") == 0, "没有掉线的盘", rep4.get("offline"))
    check(d3.get("online") is True and d3.get("orphans") == 0,
          "盘在、目录没建 → 在线 0 残留", d3)

    print()
    print("[5] qB 不可达时整轮拒绝（老护栏没被破坏）")
    B._qb_brush_map = lambda: ({}, False)
    rep5 = B.gc(dry=True)
    check(rep5.get("error") == "qB 不可达，什么都没动", "qB 不可达时不干活", rep5.get("error"))

    print()
    print("[6] 前端必须把「没查到的盘」说出来（静态断言）")
    html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("offDisks" in html, "前端读了 disks[].error")
    check("这轮没查到" in html, "有「这轮没查到」这句提示")
    check("if (nothing && !diskWarn)" in html,
          "★ 有盘没查到时不再宣布「三方一致」")
    check("记录与种子一致" in html, "退而求其次的话术也写清楚了（只对记录与种子一致）")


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
