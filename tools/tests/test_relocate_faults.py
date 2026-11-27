#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""relocate（换库/搬目录）的失败回滚：任何一步失败都不许留下半成品。

背景：relocate 是「先建新链接 → 校验 → 再摘旧链接」的顺序。已有测试只钉住了
「全部冲突 → 整条失败」（test_multi_disk_paths 第 5 段），**没有钉住中途中止**：
前 1 个文件建好了、第 2 个失败时，第 1 个新链接必须被摘掉 —— 否则媒体库里
留下一份没人认领的文件（台账里没有它），下一轮「找漏」会把它报成孤儿，
用户一删就是删掉真文件。

这个文件补的就是这条：中途中止（返回 failed）、中途抛异常、源与副本都不在。
跑法：python tools/tests/test_relocate_faults.py
"""

import os
import sys
import time
import shutil
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

TMP = tempfile.mkdtemp(prefix="mpj_reloc_")
os.environ["STATE_DIR"] = os.path.join(TMP, "state")
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer                                             # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  → " + str(extra)) if extra and not cond else ""))


def mkvid(path, tag=b"A"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + tag * 2044)
    old = time.time() - 7200
    os.utime(path, (old, old))


def linked_under(root):
    out = []
    for base, _dirs, names in os.walk(root):
        out += [os.path.join(base, n) for n in names]
    return out


def main():
    d1 = os.path.join(TMP, "d1")
    for sub in ("media/tv", "media/movies", "downloads/tv"):
        os.makedirs(os.path.join(d1, sub), exist_ok=True)

    organizer.SETTLE_SECONDS = 0
    organizer.DISKS = [{"id": "d1", "root": d1, "media": os.path.join(d1, "media")}]
    organizer._state["organized"] = {}
    organizer._snap_refresh()

    pack = os.path.join(d1, "downloads", "tv", "某剧合集")
    mkvid(os.path.join(pack, "某剧 S01E01.mkv"), b"A")
    mkvid(os.path.join(pack, "某剧 S01E01.srt"), b"S")
    rec = organizer.organize_entry(pack, "tv")
    organizer._state["organized"][pack] = rec
    organizer._save_state()
    organizer._snap_refresh()
    check(bool(rec.get("files")) and len(rec["files"]) == 2,
          "准备：两条文件已入库", {k: rec.get(k) for k in ("ok", "error")})
    tgt0 = str(rec.get("target") or "")
    old_paths = [f.get("to") for f in (rec.get("files") or [])]

    real_link = organizer.hardlink

    # [1] 正常搬迁：新路径在、旧路径没了、还是同一个 inode
    print("\n[1] 正常搬迁（基准）")
    res = organizer.relocate(pack, kind="movies")
    check(res.get("ok") is True, "relocate 成功", {k: res.get(k) for k in ("ok", "error") if k in res})
    rec1 = organizer._state["organized"].get(pack) or {}
    new_paths = [f.get("to") for f in (rec1.get("files") or [])]
    check(all(p and os.path.isfile(p) for p in new_paths), "新路径都在", new_paths)
    check(all(str(p).startswith(os.path.join(d1, "media", "movies")) for p in new_paths),
          "落在电影库里", new_paths)
    check(not any(p and os.path.exists(p) for p in old_paths), "旧路径都摘掉了", old_paths)
    _same = []
    for f, p in zip(rec1.get("files") or [], new_paths):
        srcp = os.path.join(pack, f.get("from") or "")
        try:
            _same.append(os.path.samefile(srcp, p))
        except OSError:
            _same.append(False)
    check(all(_same), "与下载源仍是同一个 inode（没有偷偷复制）", _same)

    # 搬回 tv，回到「一个 tv 条目」的初始形态，供后续用例复用
    organizer.relocate(pack, kind="tv")
    rec = organizer._state["organized"].get(pack) or {}
    old_paths = [f.get("to") for f in (rec.get("files") or [])]
    check(all(p and os.path.exists(p) for p in old_paths), "搬回 tv 成功", old_paths)

    # [2] 中途中止：第 2 个文件返回 failed
    print("\n[2] 中途中止（第 2 个文件建链失败）→ 已建的新链接必须全部摘掉")
    for tag, behaviour in (("2a", "failed"), ("2b", "raise"), ("2c", "conflict")):
        calls = {"n": 0}

        def faulty(src, dst, force=False, why=None, _b=behaviour, _c=calls):
            # why：hardlink 的失败原因出口，relocate 会传（桩必须收下）
            _c["n"] += 1
            if _c["n"] >= 2:
                if _b == "raise":
                    raise OSError(28, "No space left on device (injected)")
                if _b == "failed" and why is not None:
                    why["error"] = "OSError: [Errno 28] No space left on device (injected)"
                return _b
            return real_link(src, dst, force, why)

        organizer.hardlink = faulty
        try:
            r = organizer.relocate(pack, kind="movies")
        finally:
            organizer.hardlink = real_link
        leaked = linked_under(os.path.join(d1, "media", "movies"))
        check(r.get("ok") is False, "[%s] relocate 报失败" % tag,
              {k: r.get(k) for k in ("ok", "error") if k in r})
        check(not leaked, "[%s] 媒体库里没有留下半成品" % tag, leaked)
        rec2 = organizer._state["organized"].get(pack) or {}
        check(str(rec2.get("target") or "") == str(rec.get("target") or ""),
              "[%s] 记录里的 target 没被改" % tag, rec2.get("target"))
        check(all(p and os.path.exists(p) for p in old_paths),
              "[%s] 旧的库文件一个没少" % tag)

    # [3] 源与库副本都不在 → 明确失败、不留新链接
    print("\n[3] 文件既不在库也不在下载源 → 失败且不留新链接")
    victim = old_paths[0]
    os.remove(victim)                      # 摘掉一条旧链接，模拟「库里的那份丢了」
    src_victim = os.path.join(pack, os.path.basename(victim))
    os.remove(src_victim)                  # 下载源也没了
    r3 = organizer.relocate(pack, kind="movies")
    leaked = linked_under(os.path.join(d1, "media", "movies"))
    check(r3.get("ok") is False, "报失败", {k: r3.get(k) for k in ("ok", "error") if k in r3})
    check(not leaked, "没留下新链接", leaked)
    check(bool(r3.get("missing")), "明确说出哪个文件找不到", r3.get("missing"))
    rec3 = organizer._state["organized"].get(pack) or {}
    check(str(rec3.get("target") or "") == str(rec.get("target") or ""), "记录没被改")

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   ✗ " + m)
    shutil.rmtree(TMP, ignore_errors=True)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
