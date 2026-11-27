#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B40：媒体库 inode 索引 —— 孪生别名（硬链接兄弟）不再每次删除都全库 walk。

背景：`_twin_media_links()` 的作用是找出「库里跟这条记录同一份数据的其它名字」
（整理前落在 `other/<原始下载名>`、整理后落在 `movies/<中文名>/`，是同一个 inode）。
不摘掉的话，删完记录会留下一条 nlink=1、没人引用的孤儿 —— 空间不返还。

它原来是**每次删除**都整棵媒体库 walk + 逐个 stat。库小的时候是「一秒」，
现在 5722 个文件、9P 上 3.4ms/stat 就是二三十秒，而删除还持着 organizer 的锁。
所以这一轮把它换成带 TTL 的 inode 索引（`twin_index()`）。

★ 为什么敢缓存：它只用来「**多删**几条同 inode 的别名」，不是判断文件在不在。
缓存过期最多漏摘一条别名（下一轮删除/回收还会再扫到），绝不会误删别人的文件。

跑法：python tools/tests/test_twin_index.py
"""
import json
import os
import shutil
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)

fails = []


def check(cond, name, detail=""):
    if cond:
        print("  ✓ %s" % name)
    else:
        print("  ✗ %s %s" % (name, detail))
        fails.append(name)


def big(path, nbytes):
    with open(path, "wb") as fh:
        fh.write(b"\0" * nbytes)


def main():
    tmp = tempfile.mkdtemp(prefix="twin-")
    root = os.path.join(tmp, "lib")
    for kind in ("movies", "tv", "adult", "music"):
        os.makedirs(os.path.join(root, "media", kind), exist_ok=True)
    state = os.path.join(root, ".finder")
    os.makedirs(state, exist_ok=True)
    os.environ.update({
        "STATE_DIR": state, "FINDER_DISKS": root,
        "MEDIA_ROOT": os.path.join(root, "media"),
        "MOVIE_DIR": os.path.join(root, "media", "movies"),
        "TV_DIR": os.path.join(root, "media", "tv"),
        "ADULT_DIR": os.path.join(root, "media", "adult"),
        "MUSIC_DIR": os.path.join(root, "media", "music"),
        "TWIN_INDEX_SEC": "300",
    })
    for k in ("D2_ROOT", "D3_ROOT"):
        os.environ.pop(k, None)

    import organizer as O
    media = os.path.join(root, "media", "movies")
    other = os.path.join(media, "other")
    os.makedirs(os.path.join(other, "原始名"), exist_ok=True)
    os.makedirs(os.path.join(media, "中文名 (2026)"), exist_ok=True)

    src = os.path.join(other, "原始名", "片子.mkv")
    big(src, 60 * 1024 * 1024)                       # 60MB：过 _TWIN_SCAN_MIN(50MB)
    dst = os.path.join(media, "中文名 (2026)", "中文名.mkv")
    os.link(src, dst)                                 # 同一个 inode
    small = os.path.join(other, "原始名", "字幕.srt")
    big(small, 1024)                                  # 太小，不进索引
    alone = os.path.join(media, "中文名 (2026)", "单独.mkv")
    big(alone, 60 * 1024 * 1024)

    print("[1] 索引只收大文件，同 inode 归到一组")
    idx = O.twin_index(force=True)
    keys = [k for k, v in idx.items() if any("片子.mkv" in p for p in v)]
    check(len(keys) == 1, "同一 inode 只有一条键", keys)
    group = idx[keys[0]] if keys else []
    check(len(group) == 2, "组里两条路径", group)
    check(any(p.endswith("片子.mkv") for p in group) and
          any(p.endswith("中文名.mkv") for p in group), "两条路径都对", group)
    check(not any(p.endswith("字幕.srt") for v in idx.values() for p in v),
          "小文件没进索引", "")
    st = O.twin_stats()
    check(st["built"] is True and st["groups"] >= 2, "统计可用", st)
    check(st["secs"] > 0, "记了建索引耗时", st)

    print("[2] 孪生查询：给一条，找到另一条（不重复、不含自己）")
    twins = O._twin_media_links([src])
    check(len(twins) == 1, "找到 1 条孪生", twins)
    check(twins[0].endswith("中文名.mkv"), "找到的是另一个名字", twins)
    check(O._twin_media_links([dst])[0].endswith("片子.mkv"), "反过来也能找到", "")
    check(O._twin_media_links([alone]) == [], "没有孪生的返回空", "")

    print("[3] 缓存：第二次不再走盘（秒回），force 才会重建")
    t0 = time.time()
    O._twin_media_links([src])
    fast = time.time() - t0
    check(fast < 0.2, "走缓存很快（<0.2s）", round(fast, 3))
    before = O.twin_stats()["age"]
    O.twin_index()                                    # 仍命中缓存
    check(O.twin_stats()["age"] == before, "age 没变（没重建）", O.twin_stats())
    O.twin_index(force=True)
    check(O.twin_stats()["age"] < 1.0, "force 后重建了（age 归零）", O.twin_stats())

    print("[4] lib_drop() 会作废孪生索引（搬完家/删完文件必须重扫）")
    O.lib_drop()
    check(O.twin_stats()["built"] is False, "索引作废", O.twin_stats())

    print("[5] TTL 到期后自动重建")
    O.twin_index(force=True)
    O.TWIN_INDEX_SEC = 0.01
    time.sleep(0.05)
    O.twin_index()
    check(O.twin_stats()["built"] is True, "按 TTL 重建（不报错）", O.twin_stats())

    print("[6] 索引里没有的 inode 不会瞎报")
    ghost = os.path.join(media, "中文名 (2026)", "不存在.mkv")
    check(O._twin_media_links([ghost]) == [], "不存在的路径 → 空", "")

    print("[7] delete_entries 仍会摘掉孪生别名（真跑）")
    O.TWIN_INDEX_SEC = 300
    O.twin_index(force=True)
    dl = os.path.join(root, "downloads", "movies", "片子")
    os.makedirs(dl, exist_ok=True)
    src2 = os.path.join(dl, "片子.mkv")
    big(src2, 60 * 1024 * 1024)
    lib_a = os.path.join(other, "整理前", "片子.mkv")
    os.makedirs(os.path.dirname(lib_a), exist_ok=True)
    O.hardlink(src2, lib_a)
    lib_b = os.path.join(media, "整理后", "片子.mkv")
    os.makedirs(os.path.dirname(lib_b), exist_ok=True)
    O.hardlink(src2, lib_b)
    O._state["organized"][dl] = {
        "src": "片子", "kind": "movies", "hash": "", "target": lib_b,
        "files": [{"from": "片子.mkv", "to": lib_b, "state": "linked"}],
    }
    O.find_key = lambda s: dl if s in (dl, "片子") else None
    O.lib_drop()                 # 新加了文件，索引要重建
    res = O.delete_entries(["片子"], drop_files=True)
    check(res.get("deleted") == ["片子"], "条目删掉了", res)
    check(not os.path.exists(lib_a) and not os.path.exists(lib_b),
          "库内两条别名都摘掉了（孪生没漏）", (os.path.exists(lib_a), os.path.exists(lib_b)))

    print("[8] 服务端/文档契约")
    srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('if path == "/api/library/twins"' in srv, "server 有 /api/library/twins", "")
    check("organizer.twin_stats()" in srv, "接口回索引体检数字", "")
    doc = open(os.path.join(TOOLS, "doctor.py"), encoding="utf-8").read()
    check("孪生索引" in doc, "doctor 有一条孪生索引", "")
    check("twin_stats()" in doc, "doctor 读的是同一份统计", "")

    shutil.rmtree(tmp, ignore_errors=True)
    if fails:
        print("\nFAILED %d 项：%r" % (len(fails), fails))
        return 1
    print("\nOK 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
