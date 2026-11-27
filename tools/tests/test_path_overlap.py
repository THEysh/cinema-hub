# -*- coding: utf-8 -*-
"""路径重叠：同一份内容被两条路径同时看到（长期测试第三十八轮）。

真实场景两种：
  1. qB 换了保存位置 / 分类（`tv/某剧` → `adult/OnlyFans/某剧`）；
  2. 同一个包被硬链接到另一处（下载根 vs 分类目录同时能扫到）。

两种都会让扫描器把**同一批 inode** 当成新条目再入库一次 → 库里同一个文件被链两份，
Jellyfin 出现两个条目，而两条记录都「有效」，谁也清不掉谁（第 19 轮修过「链两份」的
同类问题，那是同一条记录内部；这里是两条记录之间）。

修法：入库前先确认「这批 inode 是不是已经有一条记录在跟」。只在**同名**记录之间比，
再按 inode 全等确认（不做全库 stat：9p 上一次 2.3 毫秒，全库要 7 秒）。

跑法：python tools/tests/test_path_overlap.py
"""

import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_ovl_")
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
        fh.write(b"\x1a\x45\xdf\xa3" + b"k" * 512)
    t = time.time() - 7200
    os.utime(path, (t, t))
    return os.path.normpath(path)


def setup():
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
    open(os.path.join(media, "adult", ".keep"), "w").write("x")
    return root, dl


def lib_inodes(root):
    seen = {}
    for sub in ("tv", "adult", "movies", "other"):
        base = os.path.join(root, "media", sub)
        for dp, _d, fs in os.walk(base):
            for f in fs:
                if f.startswith("."):
                    continue
                p = os.path.join(dp, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                seen.setdefault((st.st_dev, st.st_ino), []).append(p)
    return seen


def records():
    return {k: r for k, r in o._org_items()}


def main():
    print("[1] 同一批 inode 硬链接到下载根：第二次扫描不许重复入库")
    root, dl = setup()
    pa = os.path.join(dl, "tv", "某剧")
    for i in range(2):
        mkvid(os.path.join(pa, "某剧.S01E0%d.mkv" % (i + 1)))
    o.scan_once(force=True)
    check(len(records()) == 1, "先入库 1 条（%d）" % len(records()))

    pb = os.path.join(dl, "某剧")
    os.makedirs(pb, exist_ok=True)
    for i in range(2):
        os.link(os.path.join(pa, "某剧.S01E0%d.mkv" % (i + 1)),
                os.path.join(pb, "某剧.S01E0%d.mkv" % (i + 1)))
    t = time.time() - 7200
    os.utime(pb, (t, t))
    o.lib_drop()
    added = o.scan_once(force=True)
    check(len(records()) == 1, "仍然只有 1 条记录（%d）" % len(records()))
    check(o.scan_duplicate() == 1, "并且记下了「1 个是同一份内容」（%d）" % o.scan_duplicate())
    dup = {k: v for k, v in lib_inodes(root).items() if len(v) > 1}
    check(not dup, "库里同一个 inode 只链了一份", len(dup))
    check(len(added) <= 1, "本轮没有新增重复记录（added=%d）" % len(added))

    print("\n[2] 整包换分类（move）：不许变成两条记录")
    root, dl = setup()
    o.register_user_cat("adult/OnlyFans")
    pa = os.path.join(dl, "tv", "某剧")
    for i in range(3):
        mkvid(os.path.join(pa, "某剧.S01E0%d.mkv" % (i + 1)))
    o.scan_once(force=True)
    check(len(records()) == 1, "先入库 1 条（%d）" % len(records()))

    pb = os.path.join(dl, "adult", "OnlyFans", "某剧")
    os.makedirs(os.path.dirname(pb), exist_ok=True)
    shutil.move(pa, pb)
    t = time.time() - 7200
    os.utime(pb, (t, t))
    o.lib_drop()
    o.scan_once(force=True)
    check(len(records()) == 1, "换分类后仍然只有 1 条记录（%d）" % len(records()))
    dup = {k: v for k, v in lib_inodes(root).items() if len(v) > 1}
    check(not dup, "库里同一个 inode 只链了一份", len(dup))
    stale = o._detect_stale()
    check(stale.get("某剧") == "orphan", "旧位置被认成 orphan（等清理）", stale)

    print("\n[3] 收掉旧记录之后，新位置要能正常入库")
    old_key = [k for k in records() if k.endswith(os.path.join("tv", "某剧"))]
    for k in old_key:
        o.delete_entries([k], drop_files=True)
    o.lib_drop()
    o.scan_once(force=True)
    recs = records()
    check(len(recs) == 1, "新位置入库 1 条（%d）" % len(recs))
    check(any(k.endswith("某剧") for k in recs), "键是新位置", list(recs)[:2])
    dup = {k: v for k, v in lib_inodes(root).items() if len(v) > 1}
    check(not dup, "库内 inode 仍然唯一", len(dup))

    print("\n[4] 同名但内容不同：不许误拦")
    root, dl = setup()
    pa = os.path.join(dl, "tv", "某剧")
    pb = os.path.join(dl, "movies", "某剧")
    mkvid(os.path.join(pa, "某剧.S01E01.mkv"))
    mkvid(os.path.join(pb, "某剧.2024.mkv"))
    o.scan_once(force=True)
    check(len(records()) == 2, "两个同名但不同内容的包都入库了（%d）" % len(records()))
    check(o.scan_duplicate() == 0, "也没被记成重复（%d）" % o.scan_duplicate())

    print("\n[5] 同名且真复制（内容一样但 inode 不同）：允许并存，不拦")
    root, dl = setup()
    pa = os.path.join(dl, "tv", "某剧")
    mkvid(os.path.join(pa, "某剧.S01E01.mkv"))
    o.scan_once(force=True)
    pb = os.path.join(dl, "movies", "某剧")
    mkvid(os.path.join(pb, "某剧.S01E01.mkv"))     # 新 inode（另存的副本）
    o.lib_drop()
    o.scan_once(force=True)
    check(len(records()) == 2, "两份真副本各自入库（%d）" % len(records()))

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
