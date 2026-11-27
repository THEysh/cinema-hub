# -*- coding: utf-8 -*-
"""入库建链接失败的分类（长期测试第 6 轮）。

现场（故障注入实测）：hardlink 对 ENOSPC 返回 failed，但调用方把
("conflict", "failed") 混成一个 conflicts 列表，于是磁盘满被写成
「⚠ 「xxx」有 N 个文件目标重名、没进库（这些路径属于别的条目）」——
用户照着去改名也修不好，真正的原因是盘满。更糟的是：主视频没链上、
nfo 链上了，target 就落到 nfo 上，记录仍 ok:True，媒体库留下一个
打不开的条目，而且记录存在就算「已入库」，再也不会重试。

这个文件钉住五条：
  [1] 视频链上了、nfo 因 ENOSPC 没链上 -> ok True，但 error 原因准确、
      rec["link_fails"] 记下来、日志绝不能说「重名」；
  [2] 视频因 EACCES 没链上、nfo 链上了 -> ok False，刚建的链接被摘掉，
      媒体目录里不留任何东西（否则就是那个打不开的条目）；
  [3] 视频目标被别的条目占着（真 conflict）-> ok False、conflicts 有记录、
      媒体目录只剩那个别人的文件；
  [4] 纯图片包（没有视频）nfo 失败 -> ok True（不能把没视频的包当失败）；
  [5] 失败一律带 next_try，到点会重试（不许静默永久失败）。

跑法：python tools/tests/test_link_faults.py
"""

import contextlib
import errno
import io
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_linkfail_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "SETTLE_SECONDS": "0",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

OK, BAD = [], []
REAL_LINK = o.os.link


def check(cond, msg, extra=""):
    (OK if cond else BAD).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


def mkvid(p, tag=b"A"):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + tag * 2044)
    t = time.time() - 7200
    os.utime(p, (t, t))


def fresh_disk(tag):
    """每个用例一块干净盘，避免上一条的 state 互相干扰。"""
    root = os.path.join(BASE, tag)
    media = os.path.join(root, "media")
    for sub in ("media/movies", "media/tv", "downloads/movies", "downloads/tv"):
        os.makedirs(os.path.join(root, sub), exist_ok=True)
    o.SETTLE_SECONDS = 0
    o.DISKS = [{"id": tag, "root": root, "media": media}]
    o._state["organized"] = {}
    o._snap_refresh()
    return root, media


def fail_on(suffix, exc):
    """让 os.link 在目标名以 suffix 结尾时抛 exc（其余照常硬链）。"""
    def _link(src, dst, *a, **kw):
        if str(dst).lower().endswith(suffix):
            raise exc
        return REAL_LINK(src, dst, *a, **kw)
    return _link


def run(pack, cat="movies"):
    """跑一次入库，把 stdout 收下来一起断言。"""
    buf = io.StringIO()
    o.os.link = _link_hook
    try:
        with contextlib.redirect_stdout(buf):
            rec = o.organize_entry(pack, cat) or {}
    finally:
        o.os.link = REAL_LINK
    return rec, buf.getvalue()


def media_files(media):
    out = []
    for base, _d, names in os.walk(media):
        for n in names:
            out.append(os.path.relpath(os.path.join(base, n), media).replace("\\", "/"))
    return sorted(out)


_link_hook = REAL_LINK


def case_aux_fail():
    print("\n[1] 视频链上、nfo 因 ENOSPC 没链上")
    global _link_hook
    root, media = fresh_disk("c1")
    pack = os.path.join(root, "downloads", "movies", "AuxFail.2026.1080p")
    mkvid(os.path.join(pack, "AuxFail.2026.1080p.mkv"))
    mkvid(os.path.join(pack, "AuxFail.2026.1080p.nfo"), b"N")
    _link_hook = fail_on(".nfo", OSError(errno.ENOSPC, "No space left on device"))
    rec, out = run(pack)
    files = media_files(media)
    check(rec.get("ok") is True, "整条仍算成功（主视频进库了）", rec)
    check(any(f.endswith(".mkv") for f in files), "主视频在库里", files)
    check(not any(f.endswith(".nfo") for f in files), "nfo 确实没进库", files)
    lf = rec.get("link_fails") or []
    check(len(lf) == 1 and "No space left" in str(lf[0].get("error") or ""),
          "rec[link_fails] 记下了真实原因", lf)
    check("建链接失败" in out, "日志说「建链接失败」", out[-400:])
    check("目标重名、没进库" not in out,
          "日志不许把盘满报成「目标重名、没进库」", out[-400:])
    check(rec.get("target", "").lower().endswith(".mkv"), "target 仍指向主视频", rec.get("target"))


def case_video_fail():
    print("\n[2] 视频 EACCES 没链上、nfo 链上了")
    root, media = fresh_disk("c2")
    pack = os.path.join(root, "downloads", "movies", "VidFail.2026.1080p")
    mkvid(os.path.join(pack, "VidFail.2026.1080p.mkv"))
    mkvid(os.path.join(pack, "VidFail.2026.1080p.nfo"), b"N")
    global _link_hook
    _link_hook = fail_on(".mkv", PermissionError(errno.EACCES, "Permission denied"))
    rec, out = run(pack)
    files = media_files(media)
    check(rec.get("ok") is False, "整条算失败（主视频没进库）", rec)
    check("主视频没进库" in str(rec.get("error") or ""), "错误说明是主视频的问题", rec.get("error"))
    check(files == [], "刚建的 nfo 链接被摘掉，库里不留半成品", files)
    check(bool(rec.get("next_try")), "带 next_try，到点会重试", rec)
    check((rec.get("link_fails") or [{}])[0].get("error"), "失败原因留在记录里", rec.get("link_fails"))


def case_conflict_video():
    print("\n[3] 视频目标被别的条目占着（真 conflict）")
    root, media = fresh_disk("c3")
    pack = os.path.join(root, "downloads", "movies", "Clash.2026.1080p")
    mkvid(os.path.join(pack, "Clash.2026.1080p.mkv"))
    mkvid(os.path.join(pack, "Clash.2026.1080p.nfo"), b"N")
    foreign = os.path.join(media, "movies", "Clash.2026.1080p", "Clash.2026.1080p.mkv")
    mkvid(foreign, b"Z")          # 别人的文件（inode 不同）
    before = os.stat(foreign).st_ino
    global _link_hook
    _link_hook = REAL_LINK
    rec, out = run(pack)
    files = media_files(media)
    check(rec.get("ok") is False, "整条算失败（主视频的目标被别人占着）", rec)
    check(rec.get("conflicts"), "conflicts 有记录", rec.get("conflicts"))
    check(files == ["movies/Clash.2026.1080p/Clash.2026.1080p.mkv"],
          "库里只剩那个别人的文件（nfo 被摘掉）", files)
    check(os.stat(foreign).st_ino == before, "别人的文件一个字节都没动", before)


def case_image_pack():
    print("\n[4] 纯图片包（没有视频）nfo 失败")
    root, media = fresh_disk("c4")
    pack = os.path.join(root, "downloads", "movies", "ImagePack")
    mkvid(os.path.join(pack, "pic01.jpg"), b"J")
    mkvid(os.path.join(pack, "pack.nfo"), b"N")
    global _link_hook
    _link_hook = fail_on(".nfo", OSError(errno.ENOSPC, "No space left on device"))
    rec, out = run(pack)
    files = media_files(media)
    check(rec.get("ok") is True, "没视频的包不能因为 nfo 没链上就判失败", rec)
    check(any(f.endswith(".jpg") for f in files), "图片进库了", files)


def case_topup():
    print("\n[6] 增量入库（_topup_flat）：新文件建链接失败")
    root, media = fresh_disk("c6")
    pack = os.path.join(root, "downloads", "movies", "Topup.2026")
    old_src = os.path.join(pack, "Topup.2026.mkv")
    mkvid(old_src)
    dest = os.path.join(media, "movies", "Topup.2026", "Topup.2026.mkv")
    prev = {"src": "Topup.2026", "ok": True, "kind": "movies", "target": dest,
            "dest": os.path.join(media, "movies", "Topup.2026"),
            "files": [{"from": "Topup.2026.mkv", "to": dest, "state": "linked"}]}
    new_src = os.path.join(pack, "Topup.2026.extra.mkv")
    mkvid(new_src, b"E")
    global _link_hook
    _link_hook = fail_on(".mkv", OSError(errno.ENOSPC, "No space left on device"))
    o.os.link = _link_hook
    try:
        rec = o._topup_flat(pack, prev, [new_src])
    finally:
        o.os.link = REAL_LINK
    check(rec is None, "一个新文件都没补上时保持原记录（下一轮重试）", rec)
    lf = prev.get("link_fails") or []
    check(len(lf) == 1 and "No space left" in str(lf[0].get("error") or ""),
          "失败原因写进记录，不是静默「没有新文件」", lf)
    check(not any(f.get("to", "").lower().endswith("extra.mkv")
                  for f in (prev.get("files") or [])),
          "没链上的文件绝不记成自己的", prev.get("files"))
    check(not prev.get("conflicts"), "建链接失败不许混进 conflicts", prev.get("conflicts"))


def case_static():
    print("\n[5] 静态断言：conflict/failed 必须分开处理")
    src = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check('if state == "conflict":' in src and 'if state == "failed":' in src,
          "主入库路径按 conflict / failed 两种状态分别处理")
    check("plan_has_video and not video_linked" in src,
          "主视频没进库时不许留半成品（摘链 + 失败）")
    check("link_fails" in src and "rec[\"link_fails\"]" in src,
          "失败原因写进记录，界面/日志能看见")


def main():
    for fn in (case_aux_fail, case_video_fail, case_conflict_video,
               case_image_pack, case_topup, case_static):
        try:
            fn()
        except Exception as exc:  # 用例自己炸了也算失败
            check(False, fn.__name__ + " 抛异常", "%s: %s" % (type(exc).__name__, exc))
    print("\n通过 %d 项，失败 %d 项" % (len(OK), len(BAD)))
    for m in BAD:
        print("  \u2717 " + m)
    return 0 if not BAD else 1


if __name__ == "__main__":
    code = main()
    shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(code)
