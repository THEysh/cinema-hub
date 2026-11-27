#!/usr/bin/env python3
"""实测 Prowlarr 索引器对指定关键词的覆盖情况。

用法:
    python tools/movie_probe.py "Stalker 1979" "Paprika" ...
    python tools/movie_probe.py --nocat "关键词" ...   # 不带分类（宽搜）
"""
import json
import sys
import urllib.parse
import urllib.request

from envport import base as _envbase  # 宿主机端口随机化，见 .env（PROWLARR_PORT）
from envport import value as _envval
PROWLARR = _envbase("PROWLARR_PORT", 9696)
KEY = _envval("PROWLARR_API_KEY")


def search(keyword, categories=None, timeout=120):
    params = {"query": keyword, "type": "search", "limit": 200}
    if categories:
        params["categories"] = categories
    qs = urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(
        f"{PROWLARR}/api/v1/search?{qs}", headers={"X-Api-Key": KEY}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "[]")


def main():
    args = sys.argv[1:]
    cats = None
    if args and args[0] == "--nocat":
        cats = None
        args = args[1:]
    else:
        cats = [2000]  # Movies

    for kw in args:
        print(f"\n=== {kw}   (categories={cats}) ===")
        try:
            rows = search(kw, cats)
        except Exception as e:
            print(f"  ERR {type(e).__name__}: {str(e)[:90]}")
            continue
        print(f"  总计 {len(rows)} 条")
        if not rows:
            continue
        stat = {}
        for i in rows:
            site = i.get("indexer") or i.get("indexerId")
            s = stat.setdefault(site, {"n": 0, "max": 0, "sample": ""})
            s["n"] += 1
            seed = i.get("seeders") or 0
            if seed > s["max"]:
                s["max"] = seed
                s["sample"] = (i.get("title") or "")[:60]
        for site, s in sorted(stat.items(), key=lambda x: -x[1]["max"]):
            print(f"    {str(site):20s} n={s['n']:>3} maxseed={s['max']:>5} | {s['sample']}")


if __name__ == "__main__":
    main()
