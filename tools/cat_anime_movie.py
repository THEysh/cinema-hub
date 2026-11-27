#!/usr/bin/env python3
"""验证「只声明 5000 的动漫站，在电影类型下被跳过」是否真的丢了资源。

动漫剧场版（君の名は、劇場版 鬼滅…）在 Mikan / Anime Tosho / ShanaProject
这批站里通常被归到 5000(TV) 而不是 2000(Movies)。如果插件搜电影时只发
[2000,8000]，这些站会被 Prowlarr 整体跳过，表现为「搜电影搜不到动漫电影」。

对比法：对同一关键词，分别用
  A) categories=2000,8000   （当前 MOVIE 行为）
  B) 不带 categories          （全分类，作为天花板）
看 B 有结果而 A 为 0 的站 —— 就是被分类挡掉的真实资源。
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

# 只声明 5000 / 无 2000 的动漫站
SITES = {
    4: "Anibt",
    29: "Anime Tosho",
    7: "Mikan",
    8: "MioBT",
    23: "ShanaProject",
    24: "nekoBT",
    21: "SubsPlease",
}

KEYWORDS = sys.argv[1:] or ["君の名は", "劇場版"]


def probe(keyword, iid, cats=None, timeout=90):
    p = {"query": keyword, "indexerIds": iid, "type": "search", "limit": 100}
    if cats:
        p["categories"] = cats
    qs = urllib.parse.urlencode(p, doseq=True)
    req = urllib.request.Request(
        f"{PROWLARR}/api/v1/search?{qs}", headers={"X-Api-Key": KEY}
    )
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode()
    except Exception as e:
        return {"n": -1, "t": time.time() - t, "err": str(e)[:60]}
    el = time.time() - t
    try:
        data = json.loads(body)
        if isinstance(data, list):
            rel = [x for x in data if x.get("indexerId") == iid]
        else:
            rel = []
    except Exception:
        rel = []
    return {"n": len(rel), "t": el, "titles": [x.get("title", "")[:60] for x in rel[:3]]}


def main():
    print(f"关键词: {KEYWORDS}")
    print(f"{'索引器':<16}{'关键词':<12}{'带2000,8000':<16}{'无分类':<16}结论")
    print("-" * 78)
    lost_total = 0
    for kw in KEYWORDS:
        for iid, name in SITES.items():
            a = probe(kw, iid, [2000, 8000])
            b = probe(kw, iid, None)
            if a["n"] < 0 or b["n"] < 0:
                verdict = "ERR"
            elif b["n"] == 0:
                verdict = "站上确实没有"
            elif a["n"] == 0:
                verdict = f"!! 丢了 {b['n']} 条"
                lost_total += b["n"]
            elif a["n"] < b["n"]:
                verdict = f"少 {b['n'] - a['n']} 条"
                lost_total += b["n"] - a["n"]
            else:
                verdict = "一致"
            print(
                f"{name:<16}{kw:<12}{str(a['n']) + ' / ' + format(a['t'], '.1f') + 's':<16}"
                f"{str(b['n']) + ' / ' + format(b['t'], '.1f') + 's':<16}{verdict}"
            )
    print(f"\n合计被分类挡掉的资源条数: {lost_total}")


if __name__ == "__main__":
    main()
