# -*- coding: utf-8 -*-
"""名字边界：分类名只差大小写、文件名/目录名超过 NTFS 的 255 字符上限。

2026-11-21（第四十三轮）实测出来的两件事：
  A. `tv/Anime` 与 `tv/anime` 在 NTFS 上是同一个目录，但注册表当两个分类 ——
     选择器两条几乎一样的项，扫描还按两个分类各扫一遍。
  B. 文件名超过 255 字符时不提前挡，一路带到 `os.link` 抛
     `OSError: [Errno 22] Invalid argument: '<整条长路径>'` —— 报错里把长名字
     重复两遍，Toast 与日志都被刷满，也看不出「是名字太长」。
"""
import os
import shutil
import sys
import tempfile

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)

import organizer as o  # noqa: E402

FAILED = []


def check(cond, msg):
    if cond:
        print("  ✓", msg)
    else:
        print("  ✗", msg)
        FAILED.append(msg)


def setup(tmp):
    dl = os.path.join(tmp, "downloads")
    media = os.path.join(tmp, "media")
    o.DISKS[:] = [{"id": "d1", "root": tmp, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(tmp, "temp_dl")
    for k in list(o.KIND_DIRS):
        o.KIND_DIRS[k] = os.path.join(media, k)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(tmp, "organized.json")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set()}
    o.SETTLE_SECONDS = 0
    os.makedirs(dl, exist_ok=True)
    for k in o.KIND_DIRS:
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o._USER_CATS.clear()
    o._CAT_REG.clear()
    o._CAT_REG.clear()
    o._CAT_REG.update(o.BUILTIN_CATS)
    return dl, media


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"\x00" * 4092)


def persist(rec, key):
    if rec:
        o._state["organized"][key] = rec
        o._snap_refresh()
        o._save_state()


def test_case_dup_cat():
    print("[1] 分类名只差大小写：注册要拒、qB 合并要跳过")
    tmp = tempfile.mkdtemp(prefix="bounds-")
    setup(tmp)
    try:
        ok1, err1 = o.register_user_cat("tv/anime")
        check(ok1, "先注册 tv/anime（%s）" % err1)
        ok2, err2 = o.register_user_cat("tv/Anime")
        check(not ok2, "只差大小写的再注册要被拒（%r）" % err2)
        check("只差大小写" in err2, "话术说清是大小写的问题（%s）" % err2)
        same = [c for c in o.cats() if c.lower() == "tv/anime"]
        check(len(same) == 1, "注册表里只留下一项（%s）" % same)

        # qB 分类表里给一个只差大小写的名字 → 不许再登记一份
        o.set_cat_provider(lambda: {"tv/Anime": "/data/downloads/tv/Anime",
                                    "tv/新分类": "/data/downloads/tv/新分类"})
        o.sync_categories(force=True)
        same2 = [c for c in o.cats() if c.lower() == "tv/anime"]
        check(len(same2) == 1, "qB 合并后仍然只有一项（%s）" % same2)
        check("tv/新分类" in o.cats(), "真正不同的新分类照旧并入")
    finally:
        o.set_cat_provider(None)
        o._USER_CATS.clear()
        shutil.rmtree(tmp, ignore_errors=True)


def test_name_length():
    print("[2] 文件名/目录名的 255 字符上限：提前挡，且回滚干净")
    tmp = tempfile.mkdtemp(prefix="bounds-")
    dl, media = setup(tmp)
    try:
        name255 = "A" * 251 + ".mkv"
        fn, err = o._safe_filename(name255, os.path.join(media, "movies", "x.mkv"))
        check(err is None and fn == name255, "255 字符放行（%s）" % err)
        fn2, err2 = o._safe_filename("B" * 252 + ".mkv",
                                     os.path.join(media, "movies", "x.mkv"))
        check(bool(err2) and "255" in err2, "256 字符被拒且说清上限（%s）" % err2)
        long_dir = "剧" * 300
        rel, derr = o._safe_subdir(long_dir, os.path.join(media, "movies"))
        check(bool(derr) and "太长" in derr, "超长目录名被拒（%s）" % derr)
        rel2, derr2 = o._safe_subdir("剧" * 60, os.path.join(media, "movies"))
        check(derr2 is None and len(rel2) == 60, "正常长度的中文目录放行")

        # 走真接口：超长文件名要返回人话，且记录与磁盘都不动
        pack = os.path.join(dl, "movies", "TooLong")
        mkvid(os.path.join(pack, "TooLong.2026.mkv"))
        rec = o.organize_entry(pack, "movies")
        persist(rec, pack)
        before = rec.get("target")
        res = o.relocate("TooLong", kind="movies", filename="B" * 296 + ".mkv")
        check(res.get("ok") is False, "接口回失败（%s）" % res.get("ok"))
        check("文件名太长" in (res.get("error") or ""),
              "报错是人话而不是 OSError 原文（%s）" % (res.get("error") or "")[:40])
        now = o.get_entry("TooLong") or {}
        check(now.get("target") == before, "记录没被改动")
        check(bool(before) and os.path.exists(before), "旧文件还在原位")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_case_dup_cat()
    test_name_length()
    print("")
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  -", m)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
