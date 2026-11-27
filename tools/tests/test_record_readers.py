# -*- coding: utf-8 -*-
"""第 79 轮：把「读记录」的入口排成表，用同一份脏数据一次打遍。

第 77/78 轮连着发现同一类问题：**读取路径只守一半**。同一个状态文件，有的消费者
逐条 `isinstance`，有的直接下标取；一脏就崩，而崩的位置决定了用户看到「某张卡出错」
还是「整页空白」。逐个碰运气太慢，所以这轮先把入口列成表，再一次性打完。

脏记录覆盖所有字段的坏法：标量类型错（hash/target/dest/ts/year 是数字或 None）、
集合类型错（files/dropped 不是列表）、嵌套类型错（meta/poster 不是对象）、
值域错（kind/category 是陌生字符串、ok 是 "yes"）。

判据只有两条：
  1. 任何一个入口都不许抛；
  2. 好记录在这一堆脏数据旁边必须照旧可用。

跑法：python tools/tests/test_record_readers.py
"""

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_readers_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "SETTLE_SECONDS": "0", "STALE_GRACE": "0", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
})

import organizer as o  # noqa: E402
import server as S     # noqa: E402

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


def setup():
    root = tempfile.mkdtemp(prefix="rd-", dir=TMP)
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
    return root, dl, media


class FakeQB:
    def __init__(self, rows=None, boom=False):
        self.rows, self.boom = rows or [], boom

    def files(self, h, *a, **k):
        if self.boom:
            raise OSError("Connection refused")
        return self.rows

    def one(self, h, *a, **k):
        return {}

    def jobs(self, *a, **k):
        return []


DIRT = {
    "src": 42, "hash": 12345, "target": 999, "dest": ["x"], "kind": 7,
    "category": {"a": 1}, "ok": "yes", "ts": "昨天", "year": None,
    "files": [None, {"to": 5}, {"from": None}, "x"],
    "dropped": "某剧.S01E01.mkv", "meta": "不是对象", "poster": 1,
    "naming": [], "reid_tries": "很多", "reid_next": "以后",
}


def main():
    root, dl, media = setup()
    pack = os.path.join(dl, "tv", "好剧")
    for i in (1, 2):
        mkvid(os.path.join(pack, "好剧.S01E0%d.mkv" % i))
    t = time.time() - 7200
    os.utime(pack, (t, t))
    good = o.organize_entry(pack, "tv")
    o._state["organized"][pack] = good
    # 把所有坏法塞进一条记录（一部分字段保留可用的 to，验证「能读的照读」）
    dirty = {"src": "脏剧", "files": [{"to": str(os.path.join(media, "tv", "脏剧 S01E01.mkv")),
                                       "from": "脏剧.S01E01.mkv", "state": "ok"}]}
    dirty.update(DIRT)
    dirty["files"] = [{"to": str(os.path.join(media, "tv", "脏剧 S01E01.mkv")),
                       "from": "脏剧.S01E01.mkv", "state": "ok"}] + DIRT["files"]
    o._state["organized"]["/downloads/tv/脏剧"] = dirty
    o._save_state()
    o._snap_refresh()

    real_qb = S.QB_CLIENT
    S.QB_CLIENT = FakeQB()
    readers = [
        ("organizer.get_entry", lambda: o.get_entry(pack)),
        ("organizer._org_items", lambda: o._org_items()),
        ("organizer.snapshot", lambda: o.snapshot(limit=50)),
        ("organizer.missing_files", lambda: o.missing_files(include_orphans=True)),
        ("organizer.dead_entries", lambda: o.dead_entries()),
        ("organizer.stale_now", lambda: o.stale_now()),
        ("organizer.organized_count", lambda: o.organized_count()),
        ("organizer.find_key(名字)", lambda: o.find_key("好剧")),
        ("server.eps_payload(好剧)", lambda: S.eps_payload(pack)),
        ("server.eps_payload(脏剧)", lambda: S.eps_payload("/downloads/tv/脏剧")),
        ("server.library_payload", lambda: S.library_payload()),
        ("server.reclaim_preview", lambda: S.reclaim_preview(fresh=True)),
        ("organizer.snapshot(slim=False)", lambda: o.snapshot(limit=50, slim=False)),
    ]
    try:
        print("[1] 每个读入口都不许抛")
        for name, fn in readers:
            try:
                fn()
                check(True, name)
            except BaseException as exc:      # noqa: BLE001
                check(False, "%s → %s: %s" % (name, type(exc).__name__, exc))

        print("[2] 脏记录旁边，好记录必须照旧可用")
        snap = o.snapshot(limit=50)
        recent = snap.get("recent") or []
        names = [r.get("src") for r in recent]
        check("好剧" in names, "snapshot 里还有好剧（%r）" % (names,))
        rows = S.eps_payload(pack).get("files") or []
        check(len(rows) == 2, "好剧集列表仍是 2 集（%d）" % len(rows))
        lib = S.library_payload()
        titles = [g.get("title") for g in (lib.get("groups") or [])]
        check(any("好剧" in str(t) for t in titles), "库卡片里还有好剧（%r）" % (titles,))

        print("[3] 台账列表（/api/organized 的数据源）不许被脏记录带崩")
        org = o.snapshot(limit=50, slim=False)
        check(isinstance(org.get("recent"), list), "recent 是列表")
        paths = [r.get("src") for r in org["recent"]]
        check("好剧" in paths, "列表里还有好剧（%r）" % (paths,))
    finally:
        S.QB_CLIENT = real_qb

    print("ok=%d fail=%d" % (len(FAILED) and 0 or 0, len(FAILED)))
    print("失败项：%r" % (FAILED or None))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
