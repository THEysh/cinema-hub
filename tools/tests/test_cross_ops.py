# -*- coding: utf-8 -*-
"""两种不同操作同时打到同一条记录上（长期测试第三十六轮）。

此前的并发测试都是「同一种操作并发」（两个 reclaim、两个 scan）。真实使用里更常见的
是**两种不同操作撞在一起**：一间标签页点「删条目」，另一间在集列表里点「收回」；
或者扫描正在补集时，有人点了「移库」。

不变量（不管谁先谁后都必须成立）：
  1. 台账里不许有「跟踪着文件、盘上一个都没有」的幽灵记录；
  2. 盘上不许留下没人认领的文件（记录被删了、链接还在）；
  3. 每个操作都要老实返回 `ok`/`error`，不许抛异常穿透；
  4. 不相干的集不许被牵连。

跑法：python tools/tests/test_cross_ops.py
"""

import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_cross_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0", "SETTLE_SECONDS": "0", "STALE_GRACE": "0",
})

import organizer as o  # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"z" * 512)
    t = time.time() - 7200
    os.utime(path, (t, t))
    return os.path.normpath(path)


def fresh(episodes=3):
    root = tempfile.mkdtemp(prefix="r-", dir=TMP)
    dl = os.path.join(root, "downloads")
    media = os.path.join(root, "media")
    o.DISKS[:] = [{"id": "d1", "root": root, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(root, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(media, k)
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(root, "organized.json")
    o.TRASH_DIR = os.path.join(root, ".trash")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._miss.clear()
    o.set_disk_walker(lambda roots: (
        {os.path.normpath(os.path.join(dp, f)) for r in roots
         for dp, _d, fs in os.walk(r) for f in fs}, []))
    o.lib_drop()
    open(os.path.join(media, "tv", ".keep"), "w").write("x")
    pack = os.path.join(dl, "tv", "某剧")
    for i in range(episodes):
        mkvid(os.path.join(pack, "某剧.S01E0%d.mkv" % (i + 1)))
    t = time.time() - 7200
    os.utime(pack, (t, t))
    rec = o.organize_entry(pack, "tv")
    o._state["organized"][pack] = rec
    o._save_state()
    o._snap_refresh()
    return root, pack


def race(f1, f2):
    box = {}

    def wrap(tag, fn):
        def go():
            try:
                box[tag] = fn()
            except BaseException as exc:  # noqa: BLE001
                box[tag] = exc
        return go

    a = threading.Thread(target=wrap("a", f1))
    b = threading.Thread(target=wrap("b", f2))
    a.start()
    b.start()
    a.join(20)
    b.join(20)
    return box


def audit():
    recs = dict(o._org_items())
    tracked, on_disk = set(), set()
    for _k, r in recs.items():
        for f in (r.get("files") or []):
            tracked.add(os.path.normpath(str(f.get("to") or "")))
    for d in o.DISKS:
        for sub in ("tv", "movies", "adult", "other"):
            base = os.path.join(d["root"], "media", sub)
            for dp, _d, fs in os.walk(base):
                for f in fs:
                    if f.startswith("."):
                        continue
                    on_disk.add(os.path.normpath(os.path.join(dp, f)))
    ghost = [t for t in tracked if not os.path.exists(t)]
    orphan = [p for p in on_disk if p not in tracked]
    return recs, ghost, orphan


def no_raise(box, name):
    bad = [k for k, v in box.items() if isinstance(v, BaseException)]
    check(not bad, "%s：两个操作都没有抛异常" % name,
          ["%s=%r" % (k, box[k]) for k in bad])
    return not bad


def main():
    print("[1] 集级「收回」 vs 整条「删除」（重复 3 次，抓时序）")
    for i in range(3):
        root, pack = fresh(3)
        o.ep_remove(pack, ["某剧 S01E02.mkv"])
        box = race(lambda: o.ep_restore(pack, ["某剧 S01E02.mkv"]),
                   lambda: o.delete_entries([pack], drop_files=True))
        no_raise(box, "收回+删除")
        recs, ghost, orphan = audit()
        live = []
        if pack in recs:
            live = [f for f in recs[pack].get("files") or []
                    if os.path.exists(str(f.get("to") or ""))]
        check(not (pack in recs and recs[pack].get("files") and not live),
              "第 %d 次：没有「记录还在、文件全没了」的幽灵" % (i + 1),
              "记录 %d 条 / 活着的文件 %d" % (len(recs), len(live)))
        check(not ghost, "第 %d 次：台账里指向不存在文件的条目 0 个" % (i + 1), len(ghost))

    print("\n[2] 回收（库侧已删） vs 整条删除")
    root, pack = fresh(3)
    rec = o.get_entry(pack) or {}
    for f in (rec.get("files") or [])[:-1]:
        p = str(f.get("to") or "")
        if os.path.exists(p):
            os.remove(p)
    o.lib_drop()
    o._snap_refresh()
    items = o.missing_files(include_orphans=False)
    box = race(lambda: o.reclaim("某剧", items, trash=True),
               lambda: o.delete_entries([pack], drop_files=True))
    no_raise(box, "回收+删除")
    recs, ghost, orphan = audit()
    check(not ghost, "台账里没有幽灵条目", len(ghost))
    check(not orphan, "盘上没留下没人认领的文件", len(orphan))

    print("\n[3] 扫描补集 vs 整条删除")
    root, pack = fresh(2)
    mkvid(os.path.join(pack, "某剧.S01E03.mkv"))
    t = time.time() - 7200
    os.utime(pack, (t, t))
    box = race(lambda: o.organize_entry(pack, "tv"),
               lambda: o.delete_entries([pack], drop_files=True))
    no_raise(box, "补集+删除")
    recs, ghost, orphan = audit()
    check(not ghost, "台账里没有幽灵条目", len(ghost))
    check(not orphan, "盘上没留下没人认领的文件", len(orphan))

    print("\n[4] 移库 vs 整条删除")
    root, pack = fresh(3)
    box = race(lambda: o.relocate(pack, "movies"),
               lambda: o.delete_entries([pack], drop_files=True))
    no_raise(box, "移库+删除")
    recs, ghost, orphan = audit()
    check(not ghost, "台账里没有幽灵条目", len(ghost))
    check(not orphan, "盘上没留下没人认领的文件", len(orphan))

    print("\n[5] 集级摘除 vs 集级收回（同一集）")
    root, pack = fresh(3)
    box = race(lambda: o.ep_remove(pack, ["某剧 S01E02.mkv"]),
               lambda: o.ep_restore(pack, ["某剧 S01E02.mkv"]))
    no_raise(box, "摘+收")
    recs, ghost, orphan = audit()
    rec = recs.get(pack) or {}
    names = [os.path.basename(str(f.get("to") or "")) for f in rec.get("files") or []]
    check("某剧 S01E03.mkv" in names, "不相干的第三集没被牵连", names)
    check(not ghost, "台账里没有幽灵条目", len(ghost))
    check(not orphan, "盘上没留下没人认领的文件", len(orphan))

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
