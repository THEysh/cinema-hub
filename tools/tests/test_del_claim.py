# -*- coding: utf-8 -*-
"""同一路径的删除要「一人一次」（长期测试第 51 轮）。

`tests/test_concurrency.py` 在整套跑时偶发「十次调用总共只删 1 个」变红 —— 复现方法：
带 CPU/IO 负载跑 12～16 轮，大约每 10 轮崩一次。根因不是测试写错，而是 `reclaim()`
的两个线程都通过了 `os.path.isfile(sp)`，于是两次 `os.remove()` 都"成功"（Windows 上
删 delete-pending 的文件尤其如此）→ **统计里删了 2 个、实际只有 1 个**。

修法：删源前先在 `_DEL_INFLIGHT` 里认领这个路径（`_claim_del`），删完 `_release_del`；
认领失败的线程直接跳过，不重复记账。

跑法：python tools/tests/test_del_claim.py
"""

import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_delclaim_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0", "SETTLE_SECONDS": "0",
    "STALE_GRACE": "0",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

ok = 0
bad = 0


def check(cond, msg):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s" % msg)


def mkvid(p):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"k" * 2040)
    t = time.time() - 7200
    os.utime(p, (t, t))


def main():
    root = os.path.join(BASE, "d1")
    for k in ("movies", "tv", "adult", "books", "music", "other"):
        os.makedirs(os.path.join(root, "media", k), exist_ok=True)
    with open(os.path.join(root, "media", "tv", ".keep"), "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3")
    o.DISKS[:] = [{"id": "d1", "root": root, "label": "d1"}]
    o.DISK_DL.clear()

    # ---- [1] 认领机制本身
    p1 = os.path.join(BASE, "x.bin")
    check(o._claim_del(p1) is True, "[1] 第一次认领成功")
    check(o._claim_del(p1) is False, "[1] 同一路径第二次认领失败")
    check(o._claim_del(p1.upper()) is False, "[1] 大小写不同的同一条路径也算已认领")
    o._release_del(p1)
    check(o._claim_del(p1) is True, "[1] 释放后可以再认领")
    o._release_del(p1)

    # ---- [2] 10 个线程同时回收同一批：总共只删 1 个（正是那个偶发红）
    pack = os.path.join(root, "downloads", "tv", "包甲")
    v1 = os.path.join(pack, "包甲.S01E01.mkv")
    v2 = os.path.join(pack, "包甲.S01E02.mkv")
    mkvid(v1)
    mkvid(v2)
    rec = o.organize_entry(pack, "tv")
    with o._lock:
        o._state["organized"][pack] = rec
        o._save_state()
    o._snap_refresh()
    tos = [f["to"] for f in (o.get_entry(pack) or {}).get("files") or []]
    if tos and os.path.exists(tos[0]):
        os.unlink(tos[0])                 # 模拟「用户在 Jellyfin 删了一集」
    o.lib_drop()
    items = [r for r in o.missing_files() if r.get("key") == pack]
    check(len(items) == 1, "[2] 认出少了一集（%d）" % len(items))

    res, errs = [], []
    bar = threading.Barrier(10)

    def run():
        try:
            bar.wait()
            res.append(o.reclaim(pack, list(items)))
        except Exception as exc:                       # noqa: BLE001
            errs.append("%s: %s" % (type(exc).__name__, exc))

    ts = [threading.Thread(target=run) for _ in range(10)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    check(not errs, "[2] 并发回收不抛异常")
    total = sum(int(r.get("deleted") or 0) for r in res if isinstance(r, dict))
    check(total == 1, "[2] 十次调用总共只删 1 个（实际 %d）" % total)
    check(not os.path.exists(v1) and os.path.exists(v2), "[2] 只删被删那一集的源")
    check(len((o.get_entry(pack) or {}).get("files") or []) == 1, "[2] 记录只少一条")
    check(not o._DEL_INFLIGHT, "[2] 认领表跑完是空的（没有泄漏）")

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(BASE, ignore_errors=True)
