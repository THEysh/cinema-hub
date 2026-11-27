# -*- coding: utf-8 -*-
"""时间阈值的边界（长期测试第四十轮）。

程序里到处是「N 秒之后才算数」。差一秒的两边必须符合文档，否则用户会遇到
「明明删了却没反应」或者「明明还在却被清掉」。这轮把三条最要紧的边界钉成回归：

  * `STALE_GRACE`（默认 180 秒）：库侧文件全没了多久才认「被外部删了」；
  * 续播的 `RESUME_MIN`（15 秒）与 `RESUME_MAX_T`（24 小时）。

  （SCAN_MIN_STUCK 一节随 2026-11-26 的旧找漏链下线一并移除。）

跑法：python tools/tests/test_threshold_edges.py
"""

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_edge_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0", "SETTLE_SECONDS": "0",
})

import organizer as o        # noqa: E402
import server                 # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"e" * 512)
    t = time.time() - 7200
    os.utime(path, (t, t))
    return os.path.normpath(path)


def setup(episodes=2):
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
    rec = o.organize_entry(pack, "tv")
    o._state["organized"][pack] = rec
    o._save_state()
    o._snap_refresh()
    return root, pack


def stale_at(age):
    """把「库侧文件全删掉」并让记录的时间戳落在 age 秒前，返回本轮判定。"""
    root, pack = setup()
    rec = o.get_entry(pack) or {}
    for f in rec.get("files") or []:
        p = str(f.get("to") or "")
        if p and os.path.exists(p):
            os.remove(p)
    rec = o.get_entry(pack)
    rec["ts"] = time.time() - age
    o._state["organized"][pack] = rec
    o._save_state()
    o.lib_drop()
    o._snap_refresh()
    got = o._detect_stale()
    return bool(got)


def main():
    grace = int(o.STALE_GRACE)
    print("[1] STALE_GRACE = %d 秒：差一秒的两边" % grace)
    check(stale_at(grace - 1) is False, "少 1 秒：还不判（刚动过的中间态）")
    check(stale_at(grace + 1) is True, "多 1 秒：判失联")

    print("\n[2] 续播的两个门槛")
    from streamerlib import hls as H
    H.RESUME.clear()
    check(H.resume_set("h" * 40, 0, 14.9, 1200) == 0.0, "14.9 秒不记（RESUME_MIN=15）")
    check(H.resume_set("h" * 40, 0, 15.5, 1200) == 15.5, "15.5 秒记下")
    check(H.resume_set("h" * 40, 0, 1200 - 2, 1200) == 0.0, "差 2 秒算看完，清掉")
    check(H.resume_set("h" * 40, 0, 90000, 0) == 0.0,
          "没有时长时的上限是 24 小时（填 25 小时要拒绝）")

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
