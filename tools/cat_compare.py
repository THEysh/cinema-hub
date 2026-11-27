#!/usr/bin/env python3
"""对比每个索引器「带分类」与「不带分类」的返回条数。

用途：检测 Prowlarr 分类映射导致的结果丢失。
判定：带分类条数 << 不带分类条数 且 不带分类里有相关结果 => 该站分类声明有问题。
"""
import json
import sys
import time
import urllib.parse
import urllib.request

from envport import base as _envbase  # 宿主机端口随机化，见 .env（PROWLARR_PORT）
from envport import value as _envval
PROWLARR = _envbase("PROWLARR_PORT", 9696)
KEY = _envval("PROWLARR_API_KEY")


def search(keyword, indexer_id, cats=None, limit=100, timeout=120):
    p = {"query": keyword, "indexerIds": indexer_id, "type": "search", "limit": limit}
    if cats:
        p["categories"] = cats
    qs = urllib.parse.urlencode(p, doseq=True)
    req = urllib.request.Request(
        f"{PROWLARR}/api/v1/search?{qs}", headers={"X-Api-Key": KEY}
    )
    t = time.time()
    try:
        data = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())
    except Exception as e:
        return None, time.time() - t, str(e)[:60]
    return data, time.time() - t, None


def main():
    indexers = json.load(open("_idx.json", encoding="utf-8"))
    keywords = sys.argv[1:] or ["空枪"]
    results = []

    for kw in keywords:
        print(f"\n{'='*104}")
        print(f"关键词：{kw}")
        print(f"{'='*104}")
        print(f"{'站名':18s} {'无分类':>7s} {'[2000,8000]':>12s} {'[5000,8000]':>12s} {'[3000,8000]':>12s}")
        print("-" * 104)
        for idx in indexers:
            name = idx["name"]
            iid = idx["id"]
            row = {"kw": kw, "name": name, "id": iid}

            d0, _, e0 = search(kw, iid, None)
            row["none"] = len(d0) if d0 is not None else -1
            row["none_rel"] = (
                len([x for x in d0 if kw.lower() in (x.get("title") or "").lower()])
                if d0
                else 0
            )

            for lbl, cats in [
                ("m", [2000, 8000]),
                ("t", [5000, 8000]),
                ("a", [3000, 8000]),
            ]:
                d, _, e = search(kw, iid, cats)
                row[lbl] = len(d) if d is not None else -1
                row[lbl + "_rel"] = (
                    len([x for x in d if kw.lower() in (x.get("title") or "").lower()])
                    if d
                    else 0
                )

            results.append(row)
            flag = ""
            if row["none_rel"] > 0 and row["m_rel"] == 0 and row["none"] > 0:
                flag = "  <<< 电影分类吞掉相关结果"
            print(
                f"{name:18s} {row['none']:>7d} {row['m']:>12d} {row['t']:>12d} {row['a']:>12d}{flag}"
            )

    json.dump(results, open("_cat_compare.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("\n详细数据已存 _cat_compare.json")


if __name__ == "__main__":
    main()
