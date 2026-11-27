# -*- coding: utf-8 -*-
"""分类覆盖体检（tools/cat_coverage.py）—— 2026-11-25 的加固。

这个工具回答的是「为什么这个站永远 0 条」：Prowlarr 收到带 categories 的搜索时
会先在本地按索引器声明的分类过滤，声明里没有请求分类的站**根本不发请求**，也
不报错。所以它是排查「某站搜不到东西」的第一站。

原来两个问题：
① 文件头注释写 MOVIE -> [2000, 8000]，而 GET_CAT 表里是 [2000, 5000, 8000]
   —— 两个真相，谁对说不清（5000 就是动画，判断标准变了没人知道该信哪个）。
② Prowlarr 没起 / key 没配时直接 traceback，一行结论都没有；索引器对象缺
   name 时 KeyError。排查工具在最该给结论的时候崩掉，等于没这工具。

现在纯函数拆开（parse_cats / coverage_row / blind_map），可以直接断言。
"""
import os
import sys
import io
import contextlib
import importlib

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import cat_coverage as cc                                             # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def ix(name, *cats, subs=None):
    caps = {"categories": [{"id": c, "name": str(c),
                            "subCategories": (subs or {}).get(c, [])}
                           for c in cats]}
    return {"id": 1, "name": name, "enable": True, "capabilities": caps}


def main():
    print("[1] 注释与表只有一个真相")
    src = open(os.path.join(TOOLS, "cat_coverage.py"), encoding="utf-8").read()
    check("MOVIE -> [2000, 8000]" not in src, "注释里不再另抄一份分类表")
    check("唯一真相" in src, "文件头说明表是唯一真相")
    check(cc.GET_CAT["电影 MOVIE"] == [2000, 5000, 8000], "电影含 5000（动画）",
          cc.GET_CAT["电影 MOVIE"])

    print("[2] parse_cats：子分类算进来、脏数据跳过")
    cats = cc.parse_cats(ix("A", 2000, subs={2000: [{"id": 2040}, {"id": 2045}]}))
    check(cats == {2000, 2040, 2045}, "子分类被摊平", cats)
    dirty = {"capabilities": {"categories": [
        {"id": "2010"}, {"id": None}, "不是字典", {"no_id": 1},
        {"id": 5000, "subCategories": "坏掉"}, {"id": 8000, "subCategories": [None, {"id": "8010"}]}]}}
    got = cc.parse_cats(dirty)
    check(got == {2010, 5000, 8000, 8010}, "字符串 id 认得出、坏的跳过", got)
    check(cc.parse_cats(None) == set() and cc.parse_cats({}) == set(),
          "没有 capabilities 时是空集（不抛）")
    check(cc.parse_cats({"capabilities": None}) == set(), "capabilities 为 None 也不抛")

    print("[3] coverage_row：命中 / 靠千位前缀命中 / 被跳过")
    r = cc.coverage_row(ix("影站", 2000, 2040))
    check(r["name"] == "影站", "名字带出来")
    check(r["top"] == [2000], "顶层分类", r["top"])
    check(r["电影 MOVIE"] == [2000], "电影命中 2000", r["电影 MOVIE"])
    check(r["剧集 TV"] == [] and r["音乐 MUSIC"] == [], "剧集/音乐没命中")
    r2 = cc.coverage_row(ix("动画站", 5070))
    # 千位前缀命中：命中集合里给的是**期望集合里的那个 id**（5000），
    # 不是索引器声明的子分类 id（5070）—— 因为真正发给 Prowlarr 的是 5000。
    check(r2["剧集 TV"] == [5000], "子分类 5070 按千位前缀算作剧集命中",
          r2["剧集 TV"])
    check(r2["电影 MOVIE"] == [5000], "同一站电影档也算命中（5000 在 5xxx）",
          r2["电影 MOVIE"])
    r3 = cc.coverage_row(ix("只有漫画", 7030))
    check(not r3["电影 MOVIE"], "7030 不该算电影")

    print("[4] coverage_row：索引器缺名字 / 不是 dict")
    r4 = cc.coverage_row({"capabilities": {"categories": [{"id": 2000}]}})
    check(r4["name"] == "?", "缺 name 时用 ? 而不是 KeyError", r4["name"])
    r5 = cc.coverage_row(None)
    check(r5["name"] == "?" and r5["cats"] == [], "None 也不抛", r5)

    print("[5] blind_map：谁会被整站跳过")
    rows = [cc.coverage_row(ix("影站", 2000)), cc.coverage_row(ix("音乐站", 3000))]
    blind = cc.blind_map(rows)
    check(blind["剧集 TV"] == ["影站", "音乐站"], "两个站都进不了剧集", blind["剧集 TV"])
    check(blind["音乐 MUSIC"] == ["影站"], "影站进不了音乐", blind["音乐 MUSIC"])

    print("[6] main()：没有 key → 退出码 2，不算通过")
    old_key, old_fetch = cc.KEY, cc.fetch_indexers
    buf = io.StringIO()
    try:
        cc.KEY = ""
        with contextlib.redirect_stdout(buf):
            rc = cc.main()
    finally:
        cc.KEY = old_key
    check(rc == 2, "退出码 2", rc)
    check("没验，不算通过" in buf.getvalue(), "说清楚是「没验」", buf.getvalue()[:80])

    print("[7] main()：Prowlarr 连不上 → 退出码 2 + 一行原因（不 traceback）")
    def boom(timeout=30):
        raise OSError("[Errno 111] Connection refused")
    buf2 = io.StringIO()
    try:
        cc.KEY, cc.fetch_indexers = "k", boom
        with contextlib.redirect_stdout(buf2):
            rc2 = cc.main()
    finally:
        cc.KEY, cc.fetch_indexers = old_key, old_fetch
    out2 = buf2.getvalue()
    check(rc2 == 2, "退出码 2", rc2)
    check("连不上 Prowlarr" in out2 and "Connection refused" in out2,
          "原因写出来了", out2[:100])
    check("PROWLARR_API_KEY" in out2 or "PROWLARR_PORT" in out2,
          "提示该查什么", out2[:160])

    print("[8] main()：返回不是列表 / 索引器字段残缺")
    buf3 = io.StringIO()
    try:
        cc.KEY, cc.fetch_indexers = "k", lambda timeout=30: {"error": "nope"}
        with contextlib.redirect_stdout(buf3):
            rc3 = cc.main()
    finally:
        cc.KEY, cc.fetch_indexers = old_key, old_fetch
    check(rc3 == 2, "不是列表 → 退出码 2", rc3)

    buf4 = io.StringIO()
    try:
        cc.KEY = "k"
        cc.fetch_indexers = lambda timeout=30: [
            {"name": "全开站", "enable": True,
             "capabilities": {"categories": [{"id": 2000}, {"id": 5000},
                                            {"id": 3000}, {"id": 8000}]}},
            {"enable": True},                       # 没有 name / capabilities
            {"name": "关掉的站", "enable": False},   # 不参与
            "不是字典",
        ]
        with contextlib.redirect_stdout(buf4):
            rc4 = cc.main()
    finally:
        cc.KEY, cc.fetch_indexers = old_key, old_fetch
    out4 = buf4.getvalue()
    check(rc4 == 0, "退出码 0", rc4)
    check("启用索引器 2 个" in out4, "只算启用的", out4[:60])
    # 那条 {"enable": True} 没有 name 也没有 capabilities：不能让它把整轮打崩，
    # 它会被当成「? 站一个分类都没声明」列进每个媒体类型的盲区。
    check("永久 0 条：?" in out4, "缺字段的站被当成 ? 站列进盲区", out4[-160:])

    print("[9] _brief：长列表截断（Knaben 有两百多个分类）")
    check(cc._brief([1, 2, 3]) == "1,2,3", "短列表原样")
    long_ids = list(range(20))
    b = cc._brief(long_ids)
    check(b.endswith("…(+12)"), "超出部分计数", b)
    check(len(b) < 40, "长度可控", b)

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   ✗ " + m)
    return 0 if not FAILED else 1


sys.exit(main())
