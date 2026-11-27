# -*- coding: utf-8 -*-
"""成人合集封面维护（`tools/adult_poster.py`）—— 388 行、此前零测试覆盖。

★ 为什么值得单独测：这个模块**在媒体库里建硬链接、覆盖 folder.jpg、还会让 Jellyfin
  重新抓图**（`replaceAllImages=true`）。它出错不是「页面打不开」，而是「封面被换成别人的」
  或者「一圈图变成两份」。

第 45 轮实测到三个真缺陷（下面 `[4]` 就是它们）：
  · `os.link` 撞上竞态抛 `FileExistsError` 时，`copy2` 把**别人刚建好的图覆盖掉**；
  · 权限/占用这类非跨盘错误也退到 `copy2` —— 体积翻倍，还把真实问题藏起来
    （`tools/organizer.py::hardlink()` 早就只对 EXDEV 复制，这里没对齐）；
  · 盘没挂上时只报 `collections: 0`，与「真的没有合集」分不清（红线 R2）。
"""
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
BASE = Path(tempfile.mkdtemp(prefix="mpj_ap_"))
os.environ.update({"ADULT_MEDIA_ROOT": str(BASE), "ADULT_POSTER_SUBLIB": "里番",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": ""})
sys.path.insert(0, TOOLS)

import adult_poster as A                                       # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def mk(coll, videos=("x.mp4",), covers=("a.png",), sub="10月海报", make_cover_dir=True):
    d = BASE / "里番" / coll
    d.mkdir(parents=True, exist_ok=True)
    for v in videos:
        (d / v).write_bytes(b"V" * 64)
    if make_cover_dir:
        (d / sub).mkdir(exist_ok=True)
        for c in covers:
            (d / sub / c).write_bytes(b"P" * 64)
    return d


def png(path, size=(60, 84), color=(200, 30, 30)):
    from PIL import Image
    Image.new("RGB", size, color).save(path, "PNG")


def main():
    print("[1] 哪些算「这个合集里的视频」")
    d = mk("01月作品")
    (d / "CHS").mkdir()
    (d / "CHS" / "x.chs.mp4").write_bytes(b"V" * 64)
    (d / "预告").mkdir()
    (d / "预告" / "next.mp4").write_bytes(b"V" * 64)
    (d / "10月海报" / "cover-note.txt").write_text("x")
    names = sorted(p.name for p in A.videos(d))
    check(names == ["x.chs.mp4", "x.mp4"], "直属 + 一级子目录，跳过「预告」目录", names)

    print()
    print("[2] 一个封面喂给 CHS/CHT/RAW 三份（按标题分组，不是 1:1）")
    d = mk("02月作品", videos=(), covers=())
    for v in ("某作 第1話.mp4", "某作 第1話.chs.mp4", "某作 第1話.cht.mp4"):
        (d / v).write_bytes(b"V" * 64)
    png(d / "10月海报" / "某作 第1話.png")
    pairs, missed = A.match_episodes(d)
    check(len(pairs) == 3, "三份都配上", len(pairs))
    check(len({str(c) for _v, c in pairs}) == 1, "用的是同一张封面")
    check(missed == [], "没有漏的", missed)

    print()
    print("[3] 尾号不一致要否决（「田舎 ＃1」的封面不许盖到 ＃2）")
    d = mk("03月作品", videos=(), covers=())
    (d / "田舎 ＃1.mp4").write_bytes(b"V" * 64)
    (d / "田舎 ＃2.mp4").write_bytes(b"V" * 64)
    png(d / "10月海报" / "田舎 ＃1.png")
    pairs, missed = A.match_episodes(d)
    got = sorted(v.name for v, _c in pairs)
    check(got == ["田舎 ＃1.mp4"], "只有 ＃1 配上", got)
    check("田舎 ＃2" in " ".join(missed) or "田舎 ＃2" in str(missed), "＃2 记为没配上", missed)

    print()
    print("[4] 建链接：竞态 / 权限 / 跨盘的三种结局（第 45 轮修的）")
    d = mk("04月作品")
    src = d / "10月海报" / "a.png"
    dst = d / "x.png"
    dst.write_bytes(b"USER" * 8)
    check(A._hardlink(src, dst, dry=False) is False, "目标已存在 → 不动")
    check(dst.read_bytes() == b"USER" * 8, "用户那张图没被覆盖")

    real_link = os.link

    def race(s, t, **kw):
        Path(t).write_bytes(b"OTHER" * 8)
        raise FileExistsError(17, "File exists", str(t))
    os.link = race
    try:
        d2 = d / "race.png"
        ok = A._hardlink(src, d2, dry=False)
        check(ok is False, "竞态（FileExistsError）→ 返回 False，不复制")
        check(d2.read_bytes() == b"OTHER" * 8, "别人刚建的那份没被覆盖", d2.read_bytes()[:5])
    finally:
        os.link = real_link

    def denied(s, t, **kw):
        raise PermissionError(13, "Access denied", str(t))
    os.link = denied
    try:
        d3 = d / "denied.png"
        check(A._hardlink(src, d3, dry=False) is False, "权限/占用 → 返回 False")
        check(not d3.exists(), "不退回 copy2（否则体积翻倍、还藏住真问题）")
    finally:
        os.link = real_link

    def exdev(s, t, **kw):
        raise OSError(18, "Invalid cross-device link", str(t))
    os.link = exdev
    try:
        d4 = d / "cross.png"
        check(A._hardlink(src, d4, dry=False) is True, "真跨盘（EXDEV）→ 允许复制")
        check(d4.exists() and d4.read_bytes() == src.read_bytes(), "复制内容正确")
    finally:
        os.link = real_link

    print()
    print("[5] 老名字 poster.jpg → folder.jpg")
    d = mk("05月作品", make_cover_dir=False)
    (d / "poster.jpg").write_bytes(b"OLD")
    check(A._migrate_poster(d, dry=False) is True, "迁移发生")
    check((d / "folder.jpg").exists() and not (d / "poster.jpg").exists(), "换成 folder.jpg")
    check(A._migrate_poster(d, dry=False) is False, "再跑一次什么都不做（幂等）")

    print()
    print("[6] 拼九宫格 folder.jpg")
    try:
        import PIL  # noqa: F401
        has_pil = True
    except ImportError:
        has_pil = False
    d = mk("06月作品", videos=(), covers=())
    for i in range(3):
        png(d / "10月海报" / ("c%d.png" % i), color=(i * 60, 40, 40))
    made = A._build_poster(d, A.cover_pool(d), dry=False)
    if has_pil:
        check(made is True and (d / "folder.jpg").exists(), "生成了 folder.jpg")
        m1 = (d / "folder.jpg").stat().st_mtime
        check(A._build_poster(d, A.cover_pool(d), dry=False) is False, "已是最新就不动")
        check((d / "folder.jpg").stat().st_mtime == m1, "mtime 没变")
    else:
        check(made is False, "没有 Pillow 时安静跳过")
    check(A._build_poster(d, [], dry=False) is False, "没有封面图 → 不动")

    print()
    print("[7] 盘不在 / 子库不在：必须报出来，不能装成「没有合集」")
    shutil.rmtree(BASE / "里番")
    rep = A.sync_all(dry=True)
    check(rep.get("collections") == 0, "合集数 0")
    check(rep.get("missing") == str(BASE / "里番"), "报出缺失路径", rep.get("missing"))
    check("缺失" in (rep.get("refresh_skipped") or "") or "不在" in (rep.get("refresh_skipped") or ""),
          "并说明为什么没刷新", rep.get("refresh_skipped"))

    print()
    print("[8] 有 JF_KEY 但连不上 Jellyfin：要把「没刷新」讲清楚")
    d = mk("07月作品", make_cover_dir=False)
    png(d / "07月作品 第1話.png")
    (d / "07月作品 第1話.mp4").write_bytes(b"V" * 64)
    old_key = A.JF_KEY
    A.JF_KEY = "fake-key"
    try:
        rep = A.sync_all(dry=False)
        check(rep.get("refresh") == [], "refresh 为空")
        check("连不上" in (rep.get("refresh_skipped") or ""), "说清是 Jellyfin 连不上",
              rep.get("refresh_skipped"))
    finally:
        A.JF_KEY = old_key

    print()
    print("[9] 报告与幂等：第二遍不该再动任何东西")
    d = mk("08月作品", videos=(), covers=())
    png(d / "10月海报" / "08月作品 第1話.png")
    (d / "08月作品 第1話.mp4").write_bytes(b"V" * 64)
    r1 = A.sync_all(dry=False)
    r2 = A.sync_all(dry=False)
    check(r1.get("links") == 1, "第一遍建了 1 个链接", r1.get("links"))
    check(r2.get("links") == 0, "第二遍不再建（幂等）", r2.get("links"))
    check(r2.get("poster") == [], "封面也不再重拼", r2.get("poster"))

    print()
    print("[10] Jellyfin 侧：翻页取 id、刷新失败要说出来、下一轮必须重试")
    d = mk("09月作品", videos=("09月作品 第1話.mp4",))
    (d / "CHS").mkdir()
    (d / "CHS" / "a.mp4").write_bytes(b"V" * 64)
    png(d / "10月海报" / "09月作品 第1話.png")      # 有配对 → 会建链接 → 进入 touched
    A._PENDING.clear()
    keep = (A.JF_KEY, A._jf, A._jf_post, A._jf_paths)
    A.JF_KEY = "fake-key"
    try:
        real = [(A._jf_side(d), "collid"), (A._jf_side(d / "CHS"), "subid")]
        all_items = [("/media/adult/填充%03d" % i, "pad%d" % i) for i in range(501)] + real

        def fake_jf(path):
            if path.startswith("/Library/VirtualFolders"):
                return [{"ItemId": "lib1", "Locations": ["/media/adult"]}]
            start = int(re.search(r"StartIndex=(\d+)", path).group(1))
            return {"Items": [{"Path": p, "Id": i} for p, i in all_items[start:start + 500]]}
        A._jf = fake_jf
        ids = A._jf_paths()
        check(len(ids) == 503, "超过 500 条会继续翻页（以前只取一页，多的静默丢掉）", len(ids))
        check(ids.get(A._jf_side(d / "CHS")) == "subid", "落在第二页里的那条也拿到了", len(ids))

        A._jf_post = lambda path: 500                  # Jellyfin 回 500
        rep = A.sync_all(dry=False)
        check(rep.get("refresh") == [], "不再谎报「刷新成功」", rep.get("refresh"))
        check(rep.get("refresh_failed"), "失败写进报告", rep.get("refresh_failed"))
        check(str(d) in A._PENDING, "失败的合集记进待重试", sorted(A._PENDING))

        calls = []
        A._jf_post = lambda path: (calls.append(path), 204)[1]
        ids_map = {A._jf_side(d): "collid", A._jf_side(d / "CHS"): "subid"}
        A._jf_paths = lambda: ids_map
        rep2 = A.sync_all(dry=False)
        check(calls != [], "第二轮照样去刷新（文件没人动过也要重试）", calls[:2])
        check(rep2.get("refresh_failed") in (None, []), "这次没有失败", rep2.get("refresh_failed"))
        check(str(d) not in A._PENDING, "成功之后从待重试里摘掉")
        check(any("CHS" in x for x in rep2.get("refresh") or []),
              "子目录用的是 replaceAllImages 那条路径", rep2.get("refresh"))
    finally:
        A.JF_KEY, A._jf, A._jf_post, A._jf_paths = keep
        A._PENDING.clear()

    print("[11] 日志：没配上的那一行不许把几百个文件名全倒出来")
    many = {n: ["v%d" % i for i in range(40)] for n in ["合集%d" % i for i in range(9)]}
    line = A.brief_missed(many)
    check(len(line) < 400, "9 个合集 × 40 个名字也不许超过 400 字", len(line))
    check("等 40 个" in line, "每个合集给「等 N 个」总数")
    check("…共 9 个合集" in line, "合集太多时收尾说明总数")
    check(line.count("：") <= 7, "最多列 6 个合集", line.count("："))
    one = A.brief_missed({"某合集": ["a", "b", "c", "d", "e", "f"]})
    check("等 6 个" in one and "e" not in one, "前 4 个点名，其余只给总数", one)
    check(A.brief_missed({}) == "" and A.brief_missed(None) == "", "空的不抛")
    long_name = "片名" * 60
    check(len(A.brief_missed({long_name: [long_name]})) < 200, "超长名字/文件名也会截断")
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "adult_poster.py"), encoding="utf-8").read()
    check("brief_missed(rep['missed'])" in src, "循环里用的是压缩后的版本")
    check("：{rep['missed']}" not in src, "不再有直接倒整个 dict 的写法")


try:
    main()
finally:
    shutil.rmtree(BASE, ignore_errors=True)

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
