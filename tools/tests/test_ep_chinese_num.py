# -*- coding: utf-8 -*-
"""第 65 轮：中文数字集号（「第一话」「第十二话」）以前解析不出来。

国漫/日番的合集大量用中文数字命名。以前只认阿拉伯数字：
  · 集管理面板里集号空着，排序退化成字符串 —— 「第十话」排在「第二话」前面；
  · 入库时没有集号 → 不建「剧名/Season NN」目录 → 平铺进库，Jellyfin 剧集库认不出来
    （就是第 17 轮那个「平铺入库」的形态）。
这里钉住：转换函数、解析矩阵、季号不误伤、面板排序、以及「认不出就老实说认不出」。
"""
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import organizer as O  # noqa: E402
import server  # noqa: E402

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def main():
    # [1] 中文数字转换
    cases = [("一", 1), ("两", 2), ("十", 10), ("十一", 11), ("十二", 12),
             ("二十", 20), ("二十一", 21), ("二十二", 22), ("一百", 100),
             ("一百零五", 105), ("两百", 200), ("九百九十九", 999), ("〇", 0)]
    bad = [(s, want, O.cn_number(s)) for s, want in cases if O.cn_number(s) != want]
    check(not bad, "中文数字转换全对（错 %d 个）%s" % (len(bad), bad[:3]))
    for junk in ("", "一二三", "abc", "第", "十十十十十十十"):
        check(O.cn_number(junk) is None, "认不出就返回 None（%r）" % junk)

    # [2] 解析矩阵
    matrix = {
        "某剧 第一话.mp4": 1, "某剧 第二话.mp4": 2, "某剧 第十话.mp4": 10,
        "某剧 第十二话.mp4": 12, "某剧 第二十话.mp4": 20, "某剧 第二十二话.mp4": 22,
        "某剧 第一百零五话.mp4": 105,
        "某剧 第一話.mkv": 1,
        "某剧 第十期.mp4": 10,
        "某剧 第一到三话.mp4": 1,
    }
    wrong = []
    for name, want in matrix.items():
        got = (O.parse_episode(name) or {}).get("ep_start")
        if got != want:
            wrong.append((name, want, got))
    check(not wrong, "中文集号都解析对（错 %d 个）%s" % (len(wrong), wrong[:3]))

    # [3] 区间
    d = O.parse_episode("某剧 第一到三话.mp4")
    check((d.get("ep_start"), d.get("ep_end")) == (1, 3),
          "区间「第一到三话」→ 1-3（%r-%r）" % (d.get("ep_start"), d.get("ep_end")))
    d = O.parse_episode("某剧 第十二-十五话.mp4")
    check((d.get("ep_start"), d.get("ep_end")) == (12, 15),
          "区间「第十二-十五话」→ 12-15（%r-%r）" % (d.get("ep_start"), d.get("ep_end")))

    # [4] 阿拉伯数字照旧（别被新规则抢走）
    for name, want in (("某剧 第10话.mp4", 10), ("某剧 S01E02.mkv", 2),
                       ("某剧 第2集.mp4", 2)):
        check((O.parse_episode(name) or {}).get("ep_start") == want,
              "阿拉伯数字不受影响：%s → %s" % (name, want))

    # [5] 季号不能误伤：「第一季」不是集号
    d = O.parse_episode("某剧 第一季 合集.mp4")
    check(d.get("ep_start") is None, "「第一季」不当成第 1 集")
    d = O.parse_episode("某剧 第二季 第十话.mp4")
    check(d.get("ep_start") == 10, "「第二季 第十话」→ 集 10")

    # [6] 面板排序：第十话排在第二话之后
    rows = [{"ep": e, "name": n} for e, n in ((10, "某剧 第十话.mp4"),
                                              (2, "某剧 第二话.mp4"),
                                              (1, "某剧 第一话.mp4"))]
    rows.sort(key=lambda r: (r["ep"] is None, r["ep"] or 0, r["name"]))
    check([r["name"] for r in rows] == ["某剧 第一话.mp4", "某剧 第二话.mp4",
                                       "某剧 第十话.mp4"], "按集号排序（不是按字符串）")

    # [7] 面板取集号走 parse_episode，所以中文集号也能显示
    ep, season = server._ep_of_name("某剧 第十二话.mp4")
    check((ep, season) == (12, None), "_ep_of_name 认得中文集号（%r）" % (ep,))

    # [8] 认不出的仍然老实返回 None（不许瞎猜）
    for name in ("某剧 OVA.mp4", "某剧 SP1.mp4", "某剧 特别篇.mp4"):
        check(server._ep_of_name(name) == (None, None), "不瞎猜：%s" % name)

    # [9] 两份解析表必须同口径（server.episode_info 与 organizer.parse_episode）
    #     —— 删掉 organizer 的这条规则时 server 那份会不同步，以前就因此出过
    #     「面板显示的集号和入库的对不上」。
    names = ("某剧 第一话.mp4", "某剧 第十二话.mp4", "某剧 第一到三话.mp4",
             "某剧 第10话.mp4", "某剧 第二十二话.mp4", "某剧 S01E02.mkv")
    diff = []
    for n in names:
        a = (O.parse_episode(n) or {}).get("ep_start")
        b = (server.episode_info(n) or {}).get("ep_start")
        if a != b:
            diff.append((n, a, b))
    check(not diff, "两份解析表口径一致（不一致 %d 个）%s" % (len(diff), diff[:2]))

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
