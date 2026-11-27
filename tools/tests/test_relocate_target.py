#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""relocate 的两处真缺陷（2026-11-25）：

① 记录里的 target 是「主文件」，不是 files[0]
   _relocate_impl 迁移完写的是 rec["target"] = linked[0]["to"]。单文件种子里
   files[0] 恰好就是主文件，看不出问题；但整季包/合集包的 files 是按遍历顺序
   排的（poster.jpg、.nfo 可能排在最前面），入库时 target 由 _store_entry 单独
   挑「第一条视频」。于是一次「移动」就能把 target 指到封面图上：界面上显示成
   一张图片、path_disk 算到错的盘、三向删除也把封面当主文件处理。
   线上 22 条记录里目前恰好都 files[0]==target，所以这是颗定时炸弹。

② 建链失败的原因被吞成「日志里有具体原因」
   hardlink 早就会把 OSError 原文写进 why["error"]（盘满 / 没权限），入库那条
   路径已经用上了，但 relocate / relayout_by_source / _migrate_flat 三处都没传
   why，于是盘满时用户看到的是「建链接失败（x.nfo），已回滚；日志里有具体原因」。
   要他自己去 docker logs 里翻。

跑法：python tools/tests/test_relocate_target.py
"""

import os
import sys
import time
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

TMP = tempfile.mkdtemp(prefix="mpj_reloc_tgt_")
os.environ["STATE_DIR"] = os.path.join(TMP, "state")
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer                                             # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg
          + (("  → " + str(extra)) if extra and not cond else ""))


def mkvid(path, tag=b"A"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + tag * 2044)
    old = time.time() - 7200
    os.utime(path, (old, old))


def mkaux(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\xff\xd8\xff\xe0" + b"J" * 100)
    old = time.time() - 7200
    os.utime(path, (old, old))


def linked_under(root):
    out = []
    for base, _dirs, names in os.walk(root):
        out += [os.path.join(base, n) for n in names]
    return out


def main():
    d1 = os.path.join(TMP, "d1")
    for sub in ("media/tv", "media/movies", "media/other", "downloads/tv"):
        os.makedirs(os.path.join(d1, sub), exist_ok=True)

    organizer.SETTLE_SECONDS = 0
    organizer.DISKS = [{"id": "d1", "root": d1, "media": os.path.join(d1, "media")}]
    organizer._state["organized"] = {}
    organizer._snap_refresh()

    pack = os.path.join(d1, "downloads", "tv", "某剧 S01")
    mkvid(os.path.join(pack, "某剧 S01E01.mkv"), b"A")
    mkaux(os.path.join(pack, "poster.jpg"))
    mkvid(os.path.join(pack, "某剧 S01E01.nfo"), b"N")
    rec = organizer.organize_entry(pack, "other")
    organizer._state["organized"][pack] = rec
    organizer._save_state()
    organizer._snap_refresh()
    if not rec.get("files"):
        print("准备失败：organize_entry 没入库 → %r" % (rec.get("error"),))
        sys.exit(1)

    video = [f for f in rec["files"] if str(f.get("to")).endswith(".mkv")]
    check(bool(video), "准备：条目里有一条 .mkv 视频",
          [f.get("to") for f in rec["files"]])
    main_path = str(video[0]["to"])

    print("\n[1] 主文件不是 files[0]：移动之后 target 仍要指着主文件")
    aux = [f for f in rec["files"] if str(f.get("to")) != main_path]
    rec["files"] = list(reversed(aux)) + [video[0]]
    rec["target"] = main_path
    organizer._state["organized"][pack] = rec
    organizer._save_state()
    organizer._snap_refresh()
    check(str(rec["files"][0].get("to")) != main_path,
          "准备：files[0] 已经不是主文件了", rec["files"][0].get("to"))

    res = organizer.relocate(pack, kind="movies")
    check(res.get("ok") is True, "relocate 成功",
          {k: res.get(k) for k in ("ok", "error") if k in res})
    rec1 = organizer._state["organized"].get(pack) or {}
    tgt = str(rec1.get("target") or "")
    check(tgt.endswith(".mkv"), "target 还指着视频（不是封面图）", tgt)
    check(os.path.isfile(tgt), "target 指向的文件真的存在", tgt)
    check(os.path.splitext(tgt)[1].lower() in organizer.VIDEO_EXT,
          "target 的扩展名是视频", tgt)
    check(str(res.get("new_target") or "") == tgt,
          "返回的 new_target 和记录一致", (res.get("new_target"), tgt))
    check(tgt.startswith(os.path.join(d1, "media", "movies")), "target 在新库里", tgt)
    all_new = [f.get("to") for f in (rec1.get("files") or [])]
    check(all(p and os.path.isfile(p) for p in all_new), "所有文件都在新位置", all_new)
    check(len(all_new) == 3, "三个文件一个不少", all_new)

    print("\n[2] 建链失败（盘满）：错误里要直接有原因，不许只说「日志里有具体原因」")
    real_link = organizer.hardlink

    def full_disk(src, dst, force=False, why=None):
        if why is not None:
            why["error"] = "OSError: [Errno 28] No space left on device (injected)"
        return "failed"

    organizer.hardlink = full_disk
    try:
        r2 = organizer.relocate(pack, kind="tv")
    finally:
        organizer.hardlink = real_link
    err2 = str(r2.get("error") or "")
    check(r2.get("ok") is False, "报失败", err2)
    check("No space left" in err2, "原因被带出来了（盘满）", err2)
    check("日志里有具体原因" not in err2, "不再是「见日志」这种空话", err2)
    check("已回滚" in err2, "说明了已经回滚", err2)
    rec2 = organizer._state["organized"].get(pack) or {}
    check(str(rec2.get("target") or "") == tgt, "失败后记录没被改", rec2.get("target"))
    leaked = linked_under(os.path.join(d1, "media", "tv"))
    check(not leaked, "tv 库里没留下半成品", leaked)

    print("\n[3] 三处建链失败都传了 why、target 用 main_idx（静态）")
    src = open(os.path.join(os.path.dirname(HERE), "organizer.py"),
               encoding="utf-8").read()
    check(src.count("hardlink(base, new, force=True, why=why)") == 3,
          "三个调用点都带 why",
          src.count("hardlink(base, new, force=True, why=why)"))
    check("why.get('error')" in src, "失败消息里用了 why")
    check('rec["target"] = linked[main_idx]["to"]' in src,
          "relocate 用 main_idx 定 target")
    check('rec["target"] = linked[0]["to"]' not in src, "不再写死 linked[0]")

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   ✗ " + m)
    import shutil
    if TMP.startswith(tempfile.gettempdir()):
        shutil.rmtree(TMP, ignore_errors=True)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
