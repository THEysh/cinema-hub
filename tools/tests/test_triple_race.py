# -*- coding: utf-8 -*-
"""第 73 轮：三种操作同时打到同一条记录上（收回 × 移库 × 三项删除）。

为什么单挑这三样：两两组合前面都测过（收回×删除、移库×删除、移库×扫描），但**三样一起**
没有。真实场景就是这样——手机上一个标签页点「收回某集」，电脑上另一个标签页「移库」，
同时第三个人（或自动清理）点了「三项删除」。

不变量（不管谁先谁后都必须成立）：
  1. 台账里不许有幽灵记录（跟踪着文件、盘上一个都没有）；
  2. 盘上不许留下没人认领的库内文件（记录已经没了、链接还在）——这是线上实测发现的
     那种残留：`/data/media/tv/zz_r73_moved/` 里剩 2 个文件，台账里一条记录都没有；
  3. 记录若还在，它跟踪的每个 `to` 都必须真的存在；
  4. 每个操作都要老实返回 ok/error，不许抛异常穿透；
  5. 不相干的集不许被牵连。

跑法：python tools/tests/test_triple_race.py
"""

import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_triple_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0", "SETTLE_SECONDS": "0", "STALE_GRACE": "0",
})

import organizer as o  # noqa: E402

FAILED = []
ROUNDS = 8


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
    root = tempfile.mkdtemp(prefix="t-", dir=TMP)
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


def run_three(fn_a, fn_b, fn_c):
    box = {}

    def wrap(tag, fn):
        def go():
            try:
                box[tag] = fn()
            except BaseException as exc:  # noqa: BLE001
                box[tag] = exc
        return go

    ts = [threading.Thread(target=wrap("a", fn_a)),
          threading.Thread(target=wrap("b", fn_b)),
          threading.Thread(target=wrap("c", fn_c))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    return box


def media_files(root):
    out = []
    for kind_dir in o.KIND_DIRS.values():
        for dp, _d, fs in os.walk(kind_dir):
            for f in fs:
                if f.startswith("."):
                    continue
                out.append(os.path.normpath(os.path.join(dp, f)))
    return out


def audit(root):
    """返回 (幽灵记录, 无人认领的库内文件, 记录里指向不存在路径的项)。"""
    recs = dict(o._org_items())
    tracked = set()
    ghosts, dangling = [], []
    for k, r in recs.items():
        files = [f for f in (r.get("files") or []) if isinstance(f, dict)]
        tos = [os.path.normpath(str(f.get("to") or "")) for f in files if f.get("to")]
        tracked.update(tos)
        if tos and not any(os.path.exists(t) for t in tos):
            ghosts.append(k)
        for t in tos:
            if not os.path.exists(t):
                dangling.append((k, t))
    orphan = [p for p in media_files(root) if os.path.normpath(p) not in tracked]
    return ghosts, orphan, dangling


def main():
    print("[1] 收回 × 移库 × 三项删除，%d 轮" % ROUNDS)
    bad_rounds = 0
    for i in range(ROUNDS):
        root, pack = fresh()
        res = run_three(
            lambda: o.ep_restore(pack, ["某剧 S01E02.mkv"]),
            lambda: o.relocate(pack, "movies"),
            lambda: o.delete_entries([pack], drop_files=True),
        )
        for tag in ("a", "b", "c"):
            v = res.get(tag)
            check(not isinstance(v, BaseException), "第 %d 轮 %s 没抛异常（%r）"
                  % (i + 1, tag, v if isinstance(v, BaseException) else ""))
        ghosts, orphan, dangling = audit(root)
        ok = (not ghosts) and (not orphan) and (not dangling)
        if not ok:
            bad_rounds += 1
            print("    第 %d 轮脏了：ghosts=%r orphan=%r dangling=%r"
                  % (i + 1, ghosts, [os.path.relpath(p, root) for p in orphan],
                     [(os.path.basename(k), os.path.relpath(t, root)) for k, t in dangling]))
        check(ok, "第 %d 轮收尾干净（记录/文件对得上）" % (i + 1))
        # 干净的判据只用「一致」，不要求记录一定被删掉：三种操作谁先谁后都可能
        rec = dict(o._org_items()).get(pack)
        if rec is not None:
            tos = [f.get("to") for f in (rec.get("files") or []) if f.get("to")]
            check(all(os.path.exists(t) for t in tos),
                  "第 %d 轮若记录还在，它跟踪的文件都存在" % (i + 1))
    check(bad_rounds == 0, "8 轮里没有一轮留下脏数据（脏了 %d 轮）" % bad_rounds)

    print("[2] 确定性复现：删到一半时另一个标签页点了「收回」")
    # 线上残留在 /data/media/tv/zz_r73_moved/ 留下了 2 个文件、台账里却没有记录。
    # 这里把那个时序做死：在 delete_entries 删库内链接的那一刻，让另一个线程跑
    # ep_restore（它自己会判断记录还在不在）。修法是把「摘记录」挪到「删链接」之前，
    # 于是对方的 kept 检查必然失败并回滚。断言：不留孤儿、不复活记录。
    root, pack = fresh()
    o.ep_remove(pack, ["某剧 S01E02.mkv"])          # 先把一集拿出去，才有得收回
    real_remove = o.os.remove
    fired = {"done": False}

    def racy_remove(path):
        if not fired["done"] and str(path).endswith(".mkv"):
            fired["done"] = True
            t = threading.Thread(target=lambda: o.ep_restore(pack, ["某剧 S01E02.mkv"]))
            t.start()
            t.join(10)
        return real_remove(path)

    o.os.remove = racy_remove
    try:
        o.delete_entries([pack], drop_files=True)
    finally:
        o.os.remove = real_remove
    check(fired["done"], "确实在删链接的中途插进了「收回」")
    ghosts, orphan, dangling = audit(root)
    check(not orphan, "没有留下无人认领的库内文件（%r）"
          % [os.path.relpath(p, root) for p in orphan])
    check(not ghosts, "没有复活出幽灵记录（%r）" % (ghosts,))
    check(not dangling, "没有指向不存在路径的记录项（%r）" % (dangling,))
    check(dict(o._org_items()).get(pack) is None, "记录确实删掉了（没被收回写回来）")

    print("ok=%d fail=%d" % (len(FAILED) and 0 or 0, len(FAILED)))
    print("失败项：%r" % (FAILED or None))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
