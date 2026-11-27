# -*- coding: utf-8 -*-
"""根目录/other 目录「靠识别反推媒体类型」的探针回归（2026-11-25）。

跑法：python tools/tests/test_infer_probe.py

背景（生产实测事故）：_infer_kind 以前把「包名 + 前 2 个文件名」无条件当 TMDB 查询词。
一份 onlyfans 合集（目录名 onlyfans阿黑颜博主…，里面只有 p/P1.jpg、p/P2.jpg 两张图）
于是拿 "P1" 去搜 TMDB，命中了 2007 年的恐怖片《P2》，整包被按电影入库到
media/movies/P2 (2007)/ —— 之后每个文件都报「建链接失败 FileNotFoundError」
（源在合集子目录里、目标按电影目录算），72 小时日志里同一条重试了 16 次。

现在文件名要先过 _probe_ok：海报 / 封面 / 截图 / 分卷卷号 / 纯数字一律不当查询词；
包名这一路不受限（"Up"、"Her" 这种真片名都在包名里）。

这个文件钉住三件事：
  1. _probe_ok 的判据（该挡的挡住）；
  2. 端到端：垃圾文件名不再把整包搬进电影库；
  3. 不倒洗澡水：包名认不出、文件名认得出时，识别**仍然要生效**。
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import organizer as o                                          # noqa: E402

OK, FAILED = [], []


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if cond:
        OK.append(msg)
    else:
        FAILED.append(msg)


def with_fake_tmdb(movie_map, show_map=None):
    """把 TMDB 换成查表：键是 _query_name 之后的查询词（小写）。"""
    o.tmdb_show = lambda name: (show_map or {}).get(o._query_name(name).lower())
    o._tmdb_movie = lambda name: movie_map.get(o._query_name(name).lower())


def main():
    # [1] _probe_ok：该挡的挡住
    print("\n[1] _probe_ok 判据")
    junk = ["P1.jpg", "P2.jpg", "CD1.jpg", "01.mp4", "poster.jpg", "folder.jpg",
            "Cover.PNG", "img_1234.jpg", "IMG1234.JPG", "screenshot.png",
            "sample.mkv", "disc1.jpg", "p.jpg"]
    for n in junk:
        check(o._probe_ok(n) is False, "挡掉垃圾文件名 %s" % n)
    good = ["Dune.Part.Two.2024.2160p.WEB-DL.mkv", "海贼王 第1156话.mp4",
            "The.Message.2009.mkv", "凡人修仙传.E183.1080p.mp4"]
    for n in good:
        check(o._probe_ok(n) is True, "留着像片名的文件名 %s" % n)

    # [2] 端到端：海报图不再把成人合集变成电影（本次事故的原样复现）
    print("\n[2] 垃圾文件名不得反推出媒体类型")
    with_fake_tmdb({"p1": {"title": "P2", "year": "2007", "tmdb_id": "1", "kind": "movies"},
                    "p2": {"title": "P2", "year": "2007", "tmdb_id": "1", "kind": "movies"}})
    kind, meta = o._infer_kind(
        "onlyfans_creator_sample_pack【2.3G_419套】",
        ["/data/downloads/other/pack/p/P1.jpg", "/data/downloads/other/pack/p/P2.jpg"])
    check(kind == "other", "认不出就留在 other（实际 %r）" % kind)
    check(not meta, "不采信任何元数据（实际 %r）" % (meta,))

    # [3] 包名认得出 → 照旧按识别结果入库
    print("\n[3] 包名认得出时识别不退化")
    with_fake_tmdb({"dune part two": {"title": "沙丘2", "year": "2024",
                                      "tmdb_id": "693134", "kind": "movies"}})
    kind, meta = o._infer_kind("Dune.Part.Two.2024.2160p.WEB-DL.mkv", [])
    check(kind == "movies", "电影包识别为 movies（实际 %r）" % kind)
    check((meta or {}).get("tmdb_id") == "693134", "带上 tmdb_id")

    # [4] 剧集包仍走剧集分支
    print("\n[4] 剧集分支不受影响")
    with_fake_tmdb({}, {"葬送的芙莉莲": {"title": "葬送的芙莉莲", "tmdb_id": "209867",
                                        "kind": "tv"}})
    kind, meta = o._infer_kind("葬送的芙莉莲 S01E05 1080p.mkv", [])
    check(kind == "tv", "剧集包识别为 tv（实际 %r）" % kind)

    # [5] 不倒洗澡水：包名认不出、文件名认得出 → 仍要能认出来
    print("\n[5] 文件名探针仍能救回认不出的包名")
    _msg = {"title": "风声", "year": "2009", "tmdb_id": "32582", "kind": "movies"}
    with_fake_tmdb({"the message": _msg, "the message 2009": _msg})
    kind, meta = o._infer_kind(
        "新建文件夹 (3)",
        ["/data/downloads/other/x/The.Message.2009.1080p.BluRay.mkv"])
    check(kind == "movies", "文件名像片名时仍然采信（实际 %r）" % kind)

    # ★ run_all.py 用 ^\s*(FAIL|失败) 判失败（tools/tests/run_all.py:28），
    #   所以汇总行必须以「通过」开头 —— 原来单起一行「失败 0 项」会被判成整份失败。
    print("\n通过 %d 项，失败 %d 项" % (len(OK), len(FAILED)))
    for m in FAILED:
        print("  \u2717 " + m)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
