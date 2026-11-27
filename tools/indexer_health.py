#!/usr/bin/env python3
"""逐站健康检查：区分「真搜了没结果」与「根本没被查询」。

判据：
  - HTTP 400 "all selected indexers being unavailable" -> 被 Prowlarr 禁用
  - 秒回 0 条（<1s）                                    -> 被跳过（分类不支持或禁用）
  - 耗时长返回 0 条                                      -> 真的查了但没结果
  - 返回 >0 条                                          -> 正常
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from envport import base as _envbase  # 宿主机端口随机化，见 .env（PROWLARR_PORT）
from envport import value as _envval
PROWLARR = _envbase("PROWLARR_PORT", 9696)
KEY = _envval("PROWLARR_API_KEY")


def probe(keyword, iid, cats=None, limit=100, timeout=150):
    p = {"query": keyword, "indexerIds": iid, "type": "search", "limit": limit}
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
            code = r.status
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        code = e.code
    except Exception as e:
        return {"code": -1, "n": -1, "t": time.time() - t, "err": str(e)[:70], "rel": 0}
    el = time.time() - t
    try:
        data = json.loads(body)
    except Exception:
        return {"code": code, "n": -1, "t": el, "err": body[:70], "rel": 0}
    if code != 200:
        msg = (data.get("message") or "")[:60] if isinstance(data, dict) else str(data)[:60]
        return {"code": code, "n": -1, "t": el, "err": msg, "rel": 0}
    rel = len([x for x in data if keyword.lower() in (x.get("title") or "").lower()])
    return {"code": 200, "n": len(data), "t": el, "err": None, "rel": rel}


def verdict(r):
    """把一次探测结果翻成一句人话。

    ★ 2026-11-25：`n` 是 -1 表示「HTTP 200 但 body 不是 JSON 列表」（反代返回了
      一张错误页、Prowlarr 换了响应格式）。以前这种一律落进「真查无结果」，于是
      真正坏掉的站点在报告里显示成「这个站没有这个片」，看起来一切正常。
    """
    if r["code"] == 400:
        return "禁用/不可用"
    if r["code"] != 200:
        return f"错误 {r['code']}"
    if int(r.get("n", -1)) < 0:
        return "响应异常（不是 JSON 列表）"
    if r["n"] == 0 and r["t"] < 1.0:
        return "被跳过"
    if r["n"] == 0:
        return "真查无结果"
    return "正常"


def main():
    keyword = sys.argv[1] if len(sys.argv) > 1 else "Frieren"
    cat_arg = sys.argv[2] if len(sys.argv) > 2 else "5000,8000"
    cats = [int(x) for x in cat_arg.split(",")] if cat_arg != "none" else None

    indexers = json.load(open("_idx.json", encoding="utf-8"))
    print(f"关键词：{keyword}   分类：{cats if cats else '无'}\n")
    print(f"{'站名':20s} {'HTTP':>5s} {'条数':>5s} {'相关':>5s} {'耗时':>7s}  判定")
    print("-" * 78)
    bad = []
    for idx in indexers:
        r = probe(keyword, idx["id"], cats)
        v = verdict(r)
        if v not in ("正常", "真查无结果"):
            bad.append((idx["name"], v, r.get("err")))
        print(
            f"{idx['name']:20s} {r['code']:>5d} {r['n']:>5d} {r['rel']:>5d} {r['t']:>6.1f}s  {v}"
            + (f"  [{r['err']}]" if r.get("err") else "")
        )
    print()
    if bad:
        print("需要处理：")
        for n, v, e in bad:
            print(f"  {n:20s} {v}" + (f"  {e}" if e else ""))
    else:
        print("全部正常。")


if __name__ == "__main__":
    main()
