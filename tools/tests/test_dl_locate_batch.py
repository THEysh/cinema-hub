#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载目录「一条记录只走一遍」（迭代 C4）。

背景：`_dl_locate(key, name)` 先在 `<条目目录>/<from>` 上直接 `isfile`；不中就
`_dl_index(key)` 把整个条目目录走一遍，按 basename 找唯一命中。记录里的
`files[].from` **一直是 basename**，所以只要种子里带子目录（`CHS/xxx.mp4`、
`Season 01/xxx.mkv`、合集包的 `预览-115/xxx.jpg`），direct 必然 miss ——
每个文件走一遍目录。9P 上走一遍 1–9 秒，三千多个文件的合集就是几小时。

同一个坑 2026-11-26 在对账里踩过：一次对账里同一个目录被走了 495 次、白花 214 秒。
缓解办法也是同一个：**批量场景由调用方拿着索引复用**（`_dl_locate(..., idx=...)`）。
`missing_files()` 早就这么做了，但 `delete_entries` 的 `_dlmap`、`ep_remove` 的
`drop_src`、`ep_prune` 的 `_foreign_link` 三处还在「每文件走一遍」。

本测试钉住：一条 24 文件的记录（文件都在子目录里，direct 全 miss），
`_dl_index()` 只能被调用 **1 次**；顺便验证三处功能没坏。

跑法：python tools/tests/test_dl_locate_batch.py
"""

import io
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_dlidx_")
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
    organizer.DISKS = [{"id": "d1", "root": d1, "media": os.path.join(d1, "media")}]
    organizer._state["organized"] = {}
    organizer._snap_refresh()
    try:
        organizer.register_user_cat("adult/movies")
    except Exception:                      # noqa: BLE001 重复注册无害
        pass

    N = 24
    entry = os.path.join(d1, "downloads", "adult", "movies", "合集C4")
    sub = os.path.join(entry, "CHS")           # ← 种子带子目录：direct 永远 miss
    os.makedirs(sub, exist_ok=True)
    lib = os.path.join(d1, "media", "adult", "movies", "合集C4")
    os.makedirs(lib, exist_ok=True)
    files = []
    for i in range(N):
        name = "ep%02d.mkv" % i
        dl = os.path.join(sub, name)
        with open(dl, "wb") as fh:
            fh.write(b"\x1a\x45\xdf\xa3" + b"\x00" * 1020)
        top = os.path.join(lib, name)
        try:
            os.link(dl, top)
        except OSError:
            shutil.copyfile(dl, top)
        # 记录里 from 只有 basename（真实情况就是这样）
        files.append({"from": name, "to": top,
                      "size": os.path.getsize(dl), "state": "linked"})
    organizer._state["organized"][entry] = {
        "target": lib, "kind": "adult", "cat": "adult/movies",
        "name": "合集C4", "files": files, "at": 0,
    }
    organizer._snap_refresh()

    real_index = organizer._dl_index
    counter = {"index": 0}

    def counting_index(key, *a, **kw):
        counter["index"] += 1
        return real_index(key, *a, **kw)

    print("[1] delete_entries：一条记录只走一遍下载目录")
    organizer._dl_index = counting_index
    try:
        res = organizer.delete_entries(["合集C4"])
    finally:
        organizer._dl_index = real_index
    check(not res.get("failed"), "删除没有失败项", res.get("failed"))
    check(counter["index"] <= 1,
          "24 个 direct 全 miss，_dl_index 只调用 %d 次（旧写法是 24 次）"
          % counter["index"], counter["index"])
    left = os.listdir(lib) if os.path.isdir(lib) else []
    check(not [n for n in left if n.endswith(".mkv")], "库内硬链接都删掉了", left)
    check(entry not in organizer._state["organized"], "记录已摘掉")

    print("[2] ep_remove 的 drop_src 也只走一遍")
    cnt2 = {"n": 0}

    def counting2(key, *a, **kw):
        cnt2["n"] += 1
        return real_index(key, *a, **kw)

    entry2 = os.path.join(d1, "downloads", "adult", "movies", "合集C4b")
    sub2 = os.path.join(entry2, "CHS")
    os.makedirs(sub2, exist_ok=True)
    lib2 = os.path.join(d1, "media", "adult", "movies", "合集C4b")
    os.makedirs(lib2, exist_ok=True)
    files2 = []
    for i in range(8):
        name = "e%02d.mkv" % i
        dl = os.path.join(sub2, name)
        with open(dl, "wb") as fh:
            fh.write(b"x" * 64)
        top = os.path.join(lib2, name)
        os.link(dl, top)
        files2.append({"from": name, "to": top, "size": 64, "state": "linked"})
    organizer._state["organized"][entry2] = {
        "target": lib2, "kind": "adult", "cat": "adult/movies",
        "name": "合集C4b", "files": files2, "at": 0,
    }
    organizer._snap_refresh()
    organizer._dl_index = counting2
    try:
        r2 = organizer.ep_remove("合集C4b", ["e00.mkv", "e01.mkv"], drop_src=True)
    finally:
        organizer._dl_index = real_index
    check(r2.get("ok") is True, "ep_remove 成功", r2.get("error"))
    check(cnt2["n"] <= 1, "ep_remove 里 _dl_index 调用 %d 次" % cnt2["n"], cnt2["n"])
    check(not os.path.isfile(os.path.join(sub2, "e00.mkv")),
          "drop_src 真的删掉了下载区那份")

    print("[3] 三处都用了共享索引（静态断言）")
    src = io.open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check(src.count("_dlidx = {\"v\": None}") == 1, "delete_entries 用 _dlidx")
    check(src.count("_dlidx2 = {\"v\": None}") == 1, "ep_remove 用 _dlidx2")
    check(src.count("_dlidx3 = {\"v\": None}") == 1, "ep_prune 用 _dlidx3")
    check("_dl_locate(key, _frm, _dlidx[\"v\"])" in src, "delete_entries 传 idx")
    check("_dl_locate(key, _frm2, _dlidx2[\"v\"])" in src, "ep_remove 传 idx")
    check("_dl_locate(key, _frm3, _dlidx3[\"v\"])" in src, "ep_prune 传 idx")

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for m in FAILED:
            print("   - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
