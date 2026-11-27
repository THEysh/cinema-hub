#!/usr/bin/env python3
"""分类覆盖体检：验证插件 get_cat() 的返回值对每个索引器是否「命中」。

原理：Prowlarr 收到带 categories 的搜索请求时，会在本地先过滤索引器 ——
定义里没声明任一请求分类的站**根本不会发请求**，直接跳过。
所以只要 caps.categories 与 get_cat() 交集为空，这个站在该媒体类型下
就是「永久 0 条」，且不会有任何报错。

待验证的期望集合就是下面的 GET_CAT 表（唯一真相）：插件侧改了计划表，
要同步改这里，别再在注释里另抄一份 —— 以前注释写 MOVIE=[2000,8000]、表里
却是 [2000,5000,8000]，两个真相谁也说不清哪个对。

用法：python tools/cat_coverage.py
退出码：0 = 结论出来了；2 = 连不上 Prowlarr / 没有 key（没验，不算通过）
"""
import json
import sys
import urllib.request

from envport import base as _envbase  # 宿主机端口随机化，见 .env（PROWLARR_PORT）
from envport import value as _envval

PROWLARR = _envbase("PROWLARR_PORT", 9696)
KEY = _envval("PROWLARR_API_KEY")

GET_CAT = {
    "电影 MOVIE": [2000, 5000, 8000],
    "剧集 TV": [5000, 8000],
    "音乐 MUSIC": [3000, 8000],
    "未知 fallback": [2000, 3000, 5000, 8000],
}


def fetch_indexers(timeout=30):
    req = urllib.request.Request(
        f"{PROWLARR}/api/v1/indexer", headers={"X-Api-Key": KEY}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def parse_cats(ix):
    """把索引器 capabilities 里的分类摊平成 id 集合（含子分类）。

    Prowlarr 的 schema 不保证每个字段都在、也不保证 id 是 int（导出过 json
    的人会手改成字符串），所以这里逐个容错：坏掉的一条跳过，不影响其它站。
    """
    cats = set()
    caps = (ix or {}).get("capabilities") or {}
    for c in (caps.get("categories") or []):
        if not isinstance(c, dict):
            continue
        try:
            cats.add(int(c.get("id")))
        except (TypeError, ValueError):
            pass
        for sc in (c.get("subCategories") or []):
            if not isinstance(sc, dict):
                continue
            try:
                cats.add(int(sc.get("id")))
            except (TypeError, ValueError):
                pass
    return cats


def coverage_row(ix, wanted_map=None):
    """一个索引器 × 每个媒体类型：命中哪些分类（空 = 会被整体跳过）。"""
    cats = parse_cats(ix)
    row = {"name": str((ix or {}).get("name") or "?"),
           "id": (ix or {}).get("id"),
           "cats": sorted(cats),
           "top": sorted({c // 1000 * 1000 for c in cats})}
    for label, wanted in (wanted_map or GET_CAT).items():
        hit = sorted(set(wanted) & cats)
        # 子分类也算命中：声明了 2010（电影-外语）的站，2000 这一档要算过
        if not hit:
            hit = sorted({w for w in wanted
                          for c in cats if c // 1000 == w // 1000})
        row[label] = hit
    return row


def _brief(ids, limit=8):
    """长分类列表缩成一行：Knaben 一个站两百多个分类，整排上去会把表格冲散。"""
    ids = [str(x) for x in (ids or [])]
    if len(ids) <= limit:
        return ",".join(ids)
    return ",".join(ids[:limit]) + "…(+%d)" % (len(ids) - limit)


def blind_map(rows, wanted_map=None):
    """哪个站在哪个媒体类型下会被整站跳过（永久 0 条）。"""
    out = {k: [] for k in (wanted_map or GET_CAT)}
    for r in rows:
        for k in out:
            if not r.get(k):
                out[k].append(r.get("name") or "?")
    return out


def main():
    if not KEY:
        print("没有 PROWLARR_API_KEY（.env 里没配？）——没验，不算通过")
        return 2
    try:
        indexers = fetch_indexers()
    except Exception as exc:                                  # noqa: BLE001
        print("连不上 Prowlarr（%s）：%s: %s"
              % (PROWLARR, type(exc).__name__, exc))
        print("先确认它在线（.env 的 PROWLARR_PORT、PROWLARR_API_KEY），"
              "以及 tools/prowlarr_guard.py 是不是把它暂停了。")
        return 2
    if not isinstance(indexers, list):
        print("Prowlarr 返回的不是索引器列表：%r" % (indexers,))
        return 2

    indexers = [i for i in indexers if isinstance(i, dict) and i.get("enable")]
    indexers.sort(key=lambda x: str(x.get("name") or "").lower())

    rows = [coverage_row(ix) for ix in indexers]

    print(f"启用索引器 {len(rows)} 个\n")
    hdr = f"{'索引器':<22}{'声明顶层分类':<22}" + "".join(f"{k:<16}" for k in GET_CAT)
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        cells = []
        for k in GET_CAT:
            h = r[k]
            cells.append(("OK " + ",".join(map(str, h))) if h else "!! 被跳过")
        print(f"{r['name']:<22}{_brief(r['top']):<22}"
              + "".join(f"{c:<16}" for c in cells))

    print()
    blind = blind_map(rows)
    any_blind = False
    for label, names in blind.items():
        if names:
            any_blind = True
            print(f"[{label}] 会被整体跳过、永久 0 条：{', '.join(names)}")
    if not any_blind:
        print("全部索引器在四个媒体类型下都至少命中一个分类 —— get_cat() 覆盖完整。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
