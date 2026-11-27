# -*- coding: utf-8 -*-
"""移库与扫描并发、以及「目标名已被别人占着」（长期测试第三十九轮）。

移库（`relocate`）是「先建新链 → 改记录 → 再摘旧链」，而扫描器每秒都在扫下载区。
另外三个建链接的地方（`renumber_episodes` / `relocate` / `relayout_by_source`）
都用 `hardlink(..., force=True)` —— 它遇到「目标路径上已经是**别人**的文件」
（同名但 inode 不同）会返回 `"conflict"`，而不是覆盖、也不是成功。

钉住三件事：
  1. 移库与扫描并发：只留一条记录、库内同一 inode 不重复、记录 kind 跟着变；
  2. 目标名被别人占着：**整批回滚**，记录不动、旧链接还在、不留半成品；
  3. 目标名就是同一份内容（同 inode）：算 `exists`，允许成功（幂等重跑）。

跑法：python tools/tests/test_relocate_race.py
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

TMP = tempfile.mkdtemp(prefix="mpj_reloc_")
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


def mkvid(path, fill=b"r"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + fill * 512)
    t = time.time() - 7200
    os.utime(path, (t, t))
    return os.path.normpath(path)


def setup(episodes=4):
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
    pack = os.path.join(dl, "tv", "某剧")
    for i in range(episodes):
        mkvid(os.path.join(pack, "某剧.S01E0%d.mkv" % (i + 1)))
    rec = o.organize_entry(pack, "tv")
    o._state["organized"][pack] = rec
    o._save_state()
    o._snap_refresh()
    return root, pack


def lib_scan(root):
    files, inos = [], {}
    for sub in ("tv", "movies", "adult", "other"):
        for dp, _d, fs in os.walk(os.path.join(root, "media", sub)):
            for f in fs:
                if f.startswith("."):
                    continue
                p = os.path.join(dp, f)
                files.append(p)
                try:
                    inos.setdefault(os.stat(p).st_ino, []).append(p)
                except OSError:
                    pass
    return files, {k: v for k, v in inos.items() if len(v) > 1}


def main():
    print("[1] 移库与扫描并发（重复 3 次）")
    for i in range(3):
        root, pack = setup(4)
        box = {}

        def run(tag, fn):
            try:
                box[tag] = fn()
            except BaseException as exc:  # noqa: BLE001
                box[tag] = exc
        t1 = threading.Thread(target=lambda: run("reloc", lambda: o.relocate(pack, "movies")))
        t2 = threading.Thread(target=lambda: run("scan", lambda: o.scan_once(force=True)))
        t1.start(); t2.start(); t1.join(20); t2.join(20)
        recs = dict(o._org_items())
        files, dup = lib_scan(root)
        check(not [k for k, v in box.items() if isinstance(v, BaseException)],
              "第 %d 次：两个操作都没抛异常" % (i + 1), box)
        check(len(recs) == 1, "第 %d 次：只留一条记录" % (i + 1),
              [os.path.basename(k) for k in recs])
        check(not dup, "第 %d 次：库内没有重复 inode" % (i + 1),
              [os.path.basename(p) for p in list(dup.values())[0]] if dup else "")
        rec = list(recs.values())[0] if recs else {}
        check(rec.get("kind") == "movies", "第 %d 次：记录 kind 变成 movies" % (i + 1),
              rec.get("kind"))
        dest = str(rec.get("dest") or "")
        check(os.path.normpath(dest) == os.path.normpath(os.path.join(root, "media", "movies")),
              "第 %d 次：记录 dest 也跟着换成新库根" % (i + 1), dest)

    print("\n[2] 目标名被另一个文件占着：整批回滚")
    root, pack = setup(3)
    rec0 = dict(o.get_entry(pack) or {})
    old_target = str(rec0.get("target") or "")
    clash = os.path.join(root, "media", "movies", "某剧", "某剧 S01E01.mkv")
    os.makedirs(os.path.dirname(clash), exist_ok=True)
    with open(clash, "wb") as fh:      # 同名、内容不同 → inode 不同
        fh.write(b"\x1a\x45\xdf\xa3" + b"X" * 700)
    clash_ino = os.stat(clash).st_ino
    res = o.relocate(pack, "movies", subdir="某剧")
    rec = o.get_entry(pack) or {}
    check(res.get("ok") is False, "如实报失败", res.get("error"))
    check("占着" in str(res.get("error") or ""), "并且说清是「目标名被占着」", res.get("error"))
    check(rec.get("kind") == "tv", "记录 kind 没被改", rec.get("kind"))
    check(old_target and os.path.exists(old_target), "旧链接还在", os.path.basename(old_target))
    check(os.stat(clash).st_ino == clash_ino, "别人的那个文件没被顶掉")
    extra = [f for f in os.listdir(os.path.dirname(clash))
             if not f.startswith(".") and f != os.path.basename(clash)]
    check(not extra, "没留下半成品文件", extra)

    print("\n[3] 目标名就是同一份内容（同 inode）：允许成功")
    root, pack = setup(2)
    rec0 = dict(o.get_entry(pack) or {})
    # 先把「电影库那份」手动建好（同 inode），模拟重复点两次移库
    first = os.path.join(root, "media", "movies", "某剧", "某剧 S01E01.mkv")
    os.makedirs(os.path.dirname(first), exist_ok=True)
    src0 = os.path.join(pack, "某剧.S01E01.mkv")
    try:
        os.link(src0, first)
    except OSError:
        check(True, "（这个盘不支持硬链接，跳过）")
    else:
        res = o.relocate(pack, "movies", subdir="某剧")
        check(res.get("ok") is True, "同 inode 不算冲突（幂等）", res.get("error"))
        files, dup = lib_scan(root)
        check(not dup, "库内仍无重复 inode", len(dup))

    print("\n[5] 条目在用户二级分类里、只改 kind 时，库根必须跟着 kind 走")
    root, pack = setup(2)
    if not o.is_user_cat("tv/日番"):
        o.register_user_cat("tv/日番")
    # 把这个包挪进 tv/日番 再入库（模拟真实布局），记录 category 就是 tv/日番
    sub = os.path.join(root, "downloads", "tv", "日番", "某剧")
    os.makedirs(sub, exist_ok=True)
    for f in os.listdir(pack):
        os.replace(os.path.join(pack, f), os.path.join(sub, f))
    os.rmdir(pack)
    # setup() 已经为旧路径入过库；同一批 inode 换了个位置会被 `duplicate_of` 拦下
    # （那是防重复入库的护栏，不是缺陷），所以这里先把旧记录与旧链接清掉。
    o._state["organized"].pop(pack, None)
    o._save_state()
    shutil.rmtree(os.path.join(root, "media", "tv", "某剧"), ignore_errors=True)
    o._snap_refresh()
    o.lib_drop()
    rec = o.organize_entry(sub, "tv/日番")
    o._state["organized"][sub] = rec
    o._save_state()
    o._snap_refresh()
    r = o.relocate(sub, kind="movies", subdir="电影收藏", preserve=True)
    o._snap_refresh()
    rec = o._state["organized"].get(sub) or {}
    tos = [f.get("to") or "" for f in rec.get("files") or []]
    check(r.get("ok"), "[5] 移库成功（%r）" % (r.get("error"),))
    check(all(os.path.normpath(os.path.join(root, "media", "movies")) in os.path.normpath(t)
              for t in tos),
          "[5] 文件落在电影库（%r）" % ([os.path.relpath(t, root) for t in tos],))
    check(os.path.normpath(str(rec.get("dest") or "")) ==
          os.path.normpath(os.path.join(root, "media", "movies")),
          "[5] 记录 dest 是电影库根（%r）" % (rec.get("dest"),))
    left = [p for p in (os.path.join(root, "media", "tv") and
                        [os.path.join(dp, f) for dp, _d, fs in
                         os.walk(os.path.join(root, "media", "tv")) for f in fs])]
    check(not left, "[5] 剧集库里没有残留（%d）" % len(left), left[:3])

    print("\n[6] 再移一次到同一个位置：如实说「无需移动」，且不重复建链")
    r2 = o.relocate(sub, kind="movies", subdir="电影收藏", preserve=True)
    check(r2.get("ok") is False, "[6] 第二次回 ok=False（幂等提示）")
    check("无需移动" in (r2.get("error") or ""), "[6] 原因说清是「已经在那个位置」",
          r2.get("error"))
    _files, dup2 = lib_scan(root)
    check(not dup2, "[6] 库内没有重复 inode")

    print("\n[7] 建链接失败（非跨卷）不许偷偷复制一份")
    root, pack = setup(1)
    src = os.path.join(pack, "某剧.S01E01.mkv")
    dst = os.path.join(root, "media", "movies", "不允许复制.mkv")
    real_link = os.link
    calls = {"n": 0}

    def boom(a, b, *args, **kw):
        if os.path.normcase(os.path.normpath(b)) == os.path.normcase(os.path.normpath(dst)):
            calls["n"] += 1
            raise PermissionError(13, "文件被占用（模拟并发/9p 抖动）")
        return real_link(a, b, *args, **kw)
    try:
        os.link = boom
        state = o.hardlink(src, dst)
    finally:
        os.link = real_link
    check(state == "failed", "[7] 返回 failed（%r）" % (state,))
    check(not os.path.exists(dst), "[7] 没有留下副本")
    check(calls["n"] == 1, "[7] 确实尝试过 os.link（%d 次）" % calls["n"])

    print("\n[8] 跨卷（EXDEV）才允许退化成复制，并留下日志")
    root, pack = setup(1)
    src = os.path.join(pack, "某剧.S01E01.mkv")
    dst = os.path.join(root, "media", "movies", "跨卷副本.mkv")
    real_link2 = os.link

    def exdev(a, b, *args, **kw):
        if os.path.normcase(os.path.normpath(b)) == os.path.normcase(os.path.normpath(dst)):
            raise OSError(18, "Invalid cross-device link")
        return real_link2(a, b, *args, **kw)
    try:
        os.link = exdev
        state = o.hardlink(src, dst)
    finally:
        os.link = real_link2
    check(state == "copied", "[8] 跨卷 → copied（%r）" % (state,))
    check(os.path.exists(dst), "[8] 副本真的建出来了")
    check(os.stat(dst).st_ino != os.stat(src).st_ino, "[8] 副本是另一个 inode")

    print("\n[4] 三处建链接的地方都检查了 conflict")
    src = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check(src.count('if state == "conflict"') >= 3,
          "三处（renumber / relocate / relayout_by_source）都拦了 conflict",
          src.count('if state == "conflict"'))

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
