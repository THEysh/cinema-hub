#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""relocate 的「附属文件搬运」必须是 O(N)，不是 O(N²)（2026-11-26 第 8 轮实测）。

现场：`_relocate_impl` 里搬「没被记录在 files[] 里的附属文件」（用户自己丢的字幕、
Jellyfin 生成的海报）那一段，原来**每个 plan 条目**都把同一个旧目录
`os.listdir()` 一遍，再对目录里**每个名字** `os.path.isfile()` 一遍：

    for _f, old, new, _src in plan:          # N 个文件
        names = os.listdir(old_dir)          # 同一个目录，重复 N 次
        for fn in names:                     # N 个名字
            if not os.path.isfile(sp) ...    # 每个名字都 stat

合计 N×N 次 stat。9P 上 stat 3.4 ms、isfile 2.7 ms：

    N=20 →  651 stat / 2.9 s      N=40 → 2089 stat / 8.6 s
    N=80 → 7369 stat / 31.9 s     （O(N²) 形状）

3573 个文件的合集按这个形状外推要几十分钟 —— 这就是「移动 110 秒」的真凶之一。

修法：①同一个 `(old_dir, new_dir)` 只扫一次；②先用内存集合 `plan_olds` 判断
「这个名字是不是 plan 里的」，再决定是否 stat。

本测试钉住：relocate 一次 N=24 文件的合集，`os.path.isfile()` 调用数必须 ≲ N，
绝不能是 N²（N² 是 576）。

跑法：python tools/tests/test_relocate_aux_linear.py
"""

import os
import sys
import time
import shutil
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_aux_")
os.environ["STATE_DIR"] = os.path.join(TMP, "state")
os.environ["TMDB_API_KEY"] = ""
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def main():
    d1 = os.path.join(TMP, "d1")
    for sub in ("media/adult", "media/movies", "downloads/adult/movies"):
        os.makedirs(os.path.join(d1, sub), exist_ok=True)
    organizer.SETTLE_SECONDS = 0
    organizer.DISKS = [{"id": "d1", "root": d1,
                        "media": os.path.join(d1, "media")}]
    organizer._state["organized"] = {}
    organizer._snap_refresh()
    try:
        organizer.register_user_cat("adult/movies")
    except Exception:                      # noqa: BLE001 重复注册无害
        pass

    N = 24
    entry = os.path.join(d1, "downloads", "adult", "movies", "合集")
    os.makedirs(entry, exist_ok=True)
    old = time.time() - 7200
    for i in range(N):
        p = os.path.join(entry, "ep%02d.mkv" % i)
        with open(p, "wb") as fh:
            fh.write(b"\x1a\x45\xdf\xa3" + b"\x00" * 1020)
        os.utime(p, (old, old))
    # 两个不属于记录、但同目录的附属文件（要跟着搬的那些）
    for extra in ("自己丢的字幕.srt", "poster.jpg"):
        p = os.path.join(entry, extra)
        with open(p, "wb") as fh:
            fh.write(b"x" * 64)
        os.utime(p, (old, old))

    rec = organizer.organize_entry(entry, "adult/movies")
    check(bool(rec.get("files")), "入库成功", rec.get("error"))
    organizer._state["organized"][entry] = rec
    organizer._snap_refresh()

    print("[1] relocate：isfile 调用数必须是 O(N)")
    counter = {"isfile": 0, "listdir": 0}
    real_isfile, real_listdir = os.path.isfile, os.listdir

    def isfile(p):
        counter["isfile"] += 1
        return real_isfile(p)

    def listdir(p="."):
        counter["listdir"] += 1
        return real_listdir(p)

    os.path.isfile = isfile
    os.listdir = listdir
    try:
        t0 = time.time()
        res = organizer.relocate(entry, kind="adult", cat="adult/movies",
                                 subdir="标清")
        spent = time.time() - t0
    finally:
        os.path.isfile, os.listdir = real_isfile, real_listdir

    check(res.get("ok") is True, "relocate 成功",
          {k: res.get(k) for k in ("ok", "error") if k in res})
    check(counter["isfile"] <= N + 8,
          "isfile 调用数 ≈ N（不是 N²=%d）" % (N * N), counter["isfile"])
    check(counter["listdir"] <= 12,
          "旧目录只扫了少数几次（不是每个文件一次）", counter["listdir"])

    print("[2] 附属文件真的跟着搬过去了")
    new_dir = os.path.join(d1, "media", "adult", "movies", "标清")
    check(os.path.isfile(os.path.join(new_dir, "自己丢的字幕.srt")),
          "用户自己丢的字幕搬过去了")
    check(os.path.isfile(os.path.join(new_dir, "poster.jpg")), "海报搬过去了")
    names = [n for n in os.listdir(new_dir) if n.endswith(".mkv")]
    check(len(names) == N, "N 个视频都在新目录", len(names))

    print("[3] 改名路径也要跟着搬（rename_map 那条分支）")
    res2 = organizer.relocate(entry, kind="adult", cat="adult/movies",
                              subdir="标清", filename="改名后 E01.mkv")
    check(res2.get("ok") is True, "带改名的 relocate 成功",
          {k: res2.get(k) for k in ("ok", "error") if k in res2})

    print("[4] 同一目录里属于**别的记录**的文件绝不能被搬走（第 9 轮评审 HIGH）")
    # 现实布局：补集/追加包和首包落在同一个 剧名/Season 01/ 下，是两条记录一个目录。
    # 搬 A 的时候把 B 的 files[].to 一起搬走 → B 几轮后判失联 → 连种子带下载源清掉。
    entryB = os.path.join(d1, "downloads", "adult", "movies", "合集B")
    os.makedirs(entryB, exist_ok=True)
    for i in range(2):
        pb = os.path.join(entryB, "b_ep%02d.mkv" % i)
        with open(pb, "wb") as fh:
            fh.write(b"\x1a\x45\xdf\xa3" + b"\x00" * 1020)
        os.utime(pb, (old, old))
    recB = organizer.organize_entry(entryB, "adult/movies")
    organizer._state["organized"][entryB] = recB
    organizer._snap_refresh()
    rB = organizer.relocate(entryB, kind="adult", cat="adult/movies", subdir="共享")
    check(rB.get("ok") is True, "记录 B 也放进同一个库内目录「共享」",
          {k: rB.get(k) for k in ("ok", "error") if k in rB})
    b_targets = [f.get("to") for f in
                 (organizer._state["organized"][entryB].get("files") or [])]
    check(bool(b_targets) and all("共享" in (t or "") for t in b_targets),
          "B 的库内文件都在「共享」目录里", b_targets)

    # 把 A 也挪进「共享」，再让 A 单独搬去「A独处」——这一步以前会顺手把 B 的搬走
    rA1 = organizer.relocate(entry, kind="adult", cat="adult/movies", subdir="共享")
    check(rA1.get("ok") is True, "记录 A 放进「共享」",
          {k: rA1.get(k) for k in ("ok", "error") if k in rA1})
    rA2 = organizer.relocate(entry, kind="adult", cat="adult/movies", subdir="A独处")
    check(rA2.get("ok") is True, "记录 A 单独搬去「A独处」",
          {k: rA2.get(k) for k in ("ok", "error") if k in rA2})
    still = [t for t in b_targets if os.path.isfile(t)]
    check(len(still) == len(b_targets),
          "B 的库内文件一个都没被 A 的移动卷走", "%d/%d" % (len(still), len(b_targets)))
    shared_dir = os.path.join(d1, "media", "adult", "movies", "共享")
    left = [n for n in os.listdir(shared_dir) if n.endswith(".mkv")] if os.path.isdir(shared_dir) else []
    check(len(left) == len(b_targets),
          "「共享」目录里只剩 B 的文件", left)

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for f in FAILED:
            print("   -", f)
        return 1
    print("OK %d 项全部通过（relocate 用时 %.2fs）" % (len(PASSED), spent))
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    raise SystemExit(rc)
