#!/usr/bin/env python3
"""A/B 对比：带分类 vs 不带分类，全站搜索。

背景：Prowlarr 收到带 categories 的请求时，定义里没声明该分类的索引器
会被**整体跳过**。删掉 categories 就等于拆掉这道门槛，但代价是
①每站返回更多无关类型 ②解析更久 ③后续过滤压力变大。
量化三项：总条数、耗时、分类分布。

用法：
    python tools/cat_ab_test.py                 # 默认词表
    python tools/cat_ab_test.py Dune Barbie     # 自定义关键词（按电影测）
"""
import json
import sys
import time
import urllib.parse
import urllib.request

from envport import base as _envbase  # 宿主机端口随机化，见 .env（PROWLARR_PORT）
from envport import value as _envval
P = _envbase("PROWLARR_PORT", 9696)
K = _envval("PROWLARR_API_KEY")

# 与插件当前实现一致
CASES = {"MOVIE": [2000, 5000, 8000], "TV": [5000, 8000]}

DEFAULT = [
    ("Dune", "MOVIE"),
    ("你的名字", "MOVIE"),
    ("Barbie", "MOVIE"),
    ("葬送的芙莉莲", "TV"),
    ("凡人修仙传", "TV"),
]

# Newznab 一级分类中文名
CAT_NAME = {
    1000: "Console", 2000: "Movies", 3000: "Audio", 4000: "PC",
    5000: "TV", 6000: "XXX", 7000: "Books", 8000: "Other",
}


def search(keyword, cats=None, timeout=300):
    p = {"query": keyword, "type": "search", "limit": 100}
    if cats:
        p["categories"] = cats
    qs = urllib.parse.urlencode(p, doseq=True)
    req = urllib.request.Request(f"{P}/api/v1/search?{qs}", headers={"X-Api-Key": K})
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
        return (data if isinstance(data, list) else []), time.time() - t
    except Exception as e:
        print("   查询异常:", str(e)[:80])
        return None, time.time() - t


def summarize(items):
    sites, cats = {}, {}
    for it in items:
        s = it.get("indexer") or it.get("indexerName") or "?"
        sites[s] = sites.get(s, 0) + 1
        cs = it.get("categories") or []
        cid = cs[0].get("id") if cs else 0
        top = cid // 1000 * 1000 if cid else 0
        cats[top] = cats.get(top, 0) + 1
    return sites, cats


def fmt_cats(cats):
    return ", ".join(f"{CAT_NAME.get(k, k)}:{v}" for k, v in sorted(cats.items()))


def main():
    cases = DEFAULT
    if len(sys.argv) > 1:
        cases = [(a, "MOVIE") for a in sys.argv[1:]]

    for kw, mt in cases:
        a_items, a_t = search(kw, CASES[mt])
        b_items, b_t = search(kw, None)
        if a_items is None or b_items is None:
            continue
        na, nb = len(a_items), len(b_items)
        as_, acats = summarize(a_items)
        bs, bcats = summarize(b_items)

        print(f"\n【{kw} / {mt}】")
        print(f"  带分类   : {na} 条 / {a_t:.1f}s | {fmt_cats(acats)}")
        print(f"  不带分类 : {nb} 条 / {b_t:.1f}s | {fmt_cats(bcats)}")
        print(f"  差异     : {'+' if nb >= na else ''}{nb - na} 条，耗时 {'+' if b_t >= a_t else ''}{b_t - a_t:.1f}s")

        missing = {k: v for k, v in bs.items() if k not in as_}
        if missing:
            print(f"  ★ 带分类时整站缺席: {missing}")
        extra = {k: v for k, v in bcats.items() if k not in acats}
        if extra:
            print(f"  ★ 不带分类多出的类型: {fmt_cats(extra)}")


if __name__ == "__main__":
    main()
