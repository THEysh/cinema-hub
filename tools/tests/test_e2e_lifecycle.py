#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端回归：一条资源从「入库」到「移动」到「删除」到「回收站还原」的完整生命周期。

为什么要有这个测试（2026-11-26 第 6 轮）：用户在真实环境报的「移动/删除坏了」
「adult/movies 文件夹被弄没了」这类问题，单元测试都覆盖不到 —— 它们是**多个函数
串起来的后果**（organize_entry → relocate → delete_entries → trash_paths/restore），
而且现场的路径全是 9P 挂载上的真实结构。这里用真函数（不 mock 业务逻辑）在临时
目录里把整条链路跑一遍，把 B1/B2 两次事故的**数据安全不变量**钉死：

  [1] 入库：媒体库里有硬链接（同 inode，不占双份空间），下载源原封不动
  [2] 移动（改子目录 + 改名）：落在正确位置，**不出现 movies/movies 双层**（B2）
  [3] 移动（换库）：库根跟着走到新类型，记录同步，旧链接清干净
  [4] 移动失败（撞名）：整条回滚 —— 记录不动、旧链接还在（不留半成品）
  [5] 删除：库内链接与记录都清掉，下载源基本不归我们管
  [6] ★ B1 回归：把条目全删光之后，用户分类的**媒体库根仍然存在**
      （不能像事故里那样把 /data/media/adult/movies 整棵剪掉）
  [7] 回收站：挪进回收站 → 原路径消失 → 还原 → 文件回来、内容一致

跑法：python tools/tests/test_e2e_lifecycle.py
"""

import os
import sys
import time
import shutil
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_e2e_")
os.environ["STATE_DIR"] = os.path.join(TMP, "state")
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def mkvid(path, tag=b"A"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + tag * 2044)
    old = time.time() - 7200
    os.utime(path, (old, old))


def main():
    d1 = os.path.join(TMP, "d1")
    for sub in ("media/tv", "media/movies", "media/adult",
                "downloads/adult/movies", "downloads/tv"):
        os.makedirs(os.path.join(d1, sub), exist_ok=True)

    organizer.SETTLE_SECONDS = 0
    organizer.DISKS = [{"id": "d1", "root": d1,
                        "media": os.path.join(d1, "media")}]
    organizer._state["organized"] = {}
    organizer._snap_refresh()
    organizer.register_user_cat("adult/movies")

    entry = os.path.join(d1, "downloads", "adult", "movies", "某片合集")
    src_main = os.path.join(entry, "某片 CD1.mkv")
    src_aux = os.path.join(entry, "某片 CD1.srt")
    mkvid(src_main, b"A")
    mkvid(src_aux, b"S")

    print("[1] 入库：库内是硬链接，下载源不动")
    rec = organizer.organize_entry(entry, "adult/movies")
    check(bool(rec.get("files")), "入库成功", rec.get("error"))
    organizer._state["organized"][entry] = rec
    organizer._save_state()
    organizer._snap_refresh()
    target = str(rec.get("target") or "")
    cat_root = organizer.user_cat_media_root("adult/movies", disk_id="d1")
    check(os.path.isfile(target), "主文件已在媒体库", target)
    check(os.path.realpath(target).startswith(os.path.realpath(cat_root) + os.sep),
          "落在用户分类库根之下", target)
    check(os.stat(target).st_ino == os.stat(src_main).st_ino,
          "库内文件与下载源同一 inode（硬链接，没占双份空间）")
    check(os.path.isfile(src_main), "下载源还在")

    print("[2] 移动：改子目录 + 改名，不能出现 movies/movies 双层（B2）")
    res = organizer.relocate(entry, kind="adult", cat="adult/movies",
                             subdir="movies", filename="新名 CD1.mkv")
    check(res.get("ok") is True, "relocate 成功",
          {k: res.get(k) for k in ("ok", "error") if k in res})
    rec = organizer._state["organized"].get(entry) or {}
    new_target = str(rec.get("target") or "")
    check(os.path.isfile(new_target), "新位置有文件", new_target)
    check(os.path.basename(new_target) == "新名 CD1.mkv", "主文件已改名", new_target)
    check("/movies/movies/" not in new_target.replace("\\", "/"),
          "没有 movies/movies 双层路径", new_target)
    check(not os.path.exists(target), "旧位置的链接已摘掉", target)
    check(os.stat(new_target).st_ino == os.stat(src_main).st_ino,
          "移动后仍是硬链接（不是复制）")
    aux_to = [f["to"] for f in (rec.get("files") or [])
              if str(f.get("to") or "").endswith(".srt")]
    check(aux_to and os.path.isfile(aux_to[0]), "字幕跟着搬过去了", aux_to)
    check(aux_to and os.path.basename(aux_to[0]) == "新名 CD1.srt",
          "字幕跟着改名（否则 Jellyfin 找不到字幕）", aux_to)
    old_target = new_target

    print("[3] 移动：换库（adult → movies）")
    res = organizer.relocate(entry, kind="movies", subdir="")
    check(res.get("ok") is True, "换库成功",
          {k: res.get(k) for k in ("ok", "error") if k in res})
    rec = organizer._state["organized"].get(entry) or {}
    moved_to = str(rec.get("target") or "")
    movie_root = organizer.disk_media_root("d1", "movies")
    check(os.path.isfile(moved_to), "文件在新库里", moved_to)
    check(os.path.realpath(moved_to).startswith(os.path.realpath(movie_root) + os.sep),
          "确实落在电影库根下", moved_to)
    check(rec.get("kind") == "movies", "记录里的 kind 同步了", rec.get("kind"))
    check(not os.path.exists(old_target), "旧库里的链接已清掉", old_target)

    print("[4] 移动失败（撞名）→ 整条回滚")
    rec_before = dict(organizer._state["organized"].get(entry) or {})
    tgt_before = str(rec_before.get("target") or "")
    real_link = organizer.hardlink
    organizer.hardlink = lambda src, dst, force=False, why=None: "conflict"
    try:
        bad = organizer.relocate(entry, kind="adult", cat="adult/movies",
                                 subdir="撞名", filename="撞名.mkv")
    finally:
        organizer.hardlink = real_link
    check(bad.get("ok") is False, "冲突时报失败",
          {k: bad.get(k) for k in ("ok", "error") if k in bad})
    rec_now = organizer._state["organized"].get(entry) or {}
    check(str(rec_now.get("target") or "") == tgt_before, "记录没被改", rec_now.get("target"))
    check(os.path.isfile(tgt_before), "旧链接还在", tgt_before)
    check(not os.path.exists(os.path.join(cat_root, "撞名")), "没留下半成品目录")

    print("[5] 删除条目：库内链接 + 记录一起清")
    res = organizer.delete_entries([entry])
    check(res is None or res.get("ok") is not False, "delete_entries 没报失败", res)
    check(entry not in (organizer._state["organized"] or {}), "记录已摘掉")
    check(not os.path.exists(tgt_before), "库内链接已删", tgt_before)
    check(organizer.find_key(entry) == "", "find_key 找不到它了")

    print("[6] ★ B1 回归：条目全删光后，用户分类库根仍然存在")
    check(os.path.isdir(cat_root), "分类库根还在（事故里是被整棵剪掉的）", cat_root)
    check(os.path.isdir(os.path.join(d1, "media", "adult")), "kind 根还在")

    print("[7] 回收站：挪进去 → 原路径消失 → 还原回来")
    keep = os.path.join(entry, "还原测试.mkv")
    mkvid(keep, b"K")
    got = organizer.trash_paths([keep])
    check(got.get("moved") == 1, "进回收站 1 个", got)
    check(not os.path.exists(keep), "原路径已消失")
    back = organizer.trash_restore(batch=got.get("batch"))
    check(back.get("ok") is not False and back.get("restored", 0) >= 1,
          "还原成功", back)
    check(os.path.isfile(keep), "文件回到原位", keep)
    with open(keep, "rb") as fh:
        check(fh.read()[:4] == b"\x1a\x45\xdf\xa3", "内容没坏")

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for f in FAILED:
            print("   -", f)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    raise SystemExit(rc)
