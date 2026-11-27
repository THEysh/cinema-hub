#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发现页「翻页慢」的优化回归（纯离线，假 TMDB）。

现场（2026-11-11）：发现页滚到底会自动翻页（IntersectionObserver 直接点「加载更多」），
而每一页都是**新的物理页号** → 缓存必然未命中 → 2 个 TMDB 请求。TMDB 走 4 秒超时 +
最多 3 次重试，冷连接时整页实测 **11~14 秒**，用户体感就是「滚下去卡住」。

修法：
  1. 返回第 N 页时**后台预热第 N+1 页**（只一格、同组合只允许一个预热线程）；
  2. 命中缓存时也预热下一页（连续翻页场景）；
  3. 首次 TMDB 尝试用 2 秒短超时快速筛掉死连接，重试再给满额 4 秒。

本测试锁住前两条（第三条是时序行为，靠注释与实测说明）。

跑法：python tools/tests/test_discover_warm.py
"""

import importlib
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_warm_"))

import organizer as o                                          # noqa: E402

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


FAKE_CALLS = []


def fake_get(path_qs, timeout=None, retries=3):
    """假 TMDB：立刻返回一页 20 条，记下被请求的物理页号。"""
    qs = dict(p.split("=", 1) for p in path_qs.split("?", 1)[-1].split("&") if "=" in p)
    page = int(qs.get("page", 1))
    FAKE_CALLS.append(page)
    results = [{"id": page * 100 + i, "title": "p%d-%d" % (page, i),
                "media_type": "movie", "vote_average": 7.0,
                "vote_count": 100, "release_date": "2020-01-01",
                "poster_path": "/x.jpg", "overview": ""} for i in range(20)]
    return {"results": results, "total_pages": 30, "total_results": 600}, ""


def main():
    o._tmdb_get_json = fake_get
    o._tmdb_disc_cache.clear()
    o._DISC_WARM["keys"].clear()
    o._DISC_WARM["busy"] = 0
    o.TMDB_API_KEY = "test"          # 绕过「未配置」早退

    print("[1] 返回第 1 页后应该后台预热第 2 页")
    FAKE_CALLS.clear()
    p1 = o.tmdb_discover(kind="movie", mode="discover", sort="popularity",
                         genre="99", page=1, count=40)
    check(p1.get("cached") is False, "第 1 页是现场拉的")
    check(len(p1.get("items") or []) == 40, "第 1 页 40 条（2 个物理页）",
          str(len(p1.get("items") or [])))
    # 等预热完成（假 TMDB 是瞬时的，给足余量）
    for _ in range(30):
        if any(k[6] == 2 for k in o._tmdb_disc_cache):
            break
        time.sleep(0.1)
    check(any(k[6] == 2 for k in o._tmdb_disc_cache), "第 2 页已被预热进缓存")

    print("\n[2] 翻到第 2 页必须**命中缓存**（这才是不卡的关键）")
    FAKE_CALLS.clear()
    t0 = time.time()
    p2 = o.tmdb_discover(kind="movie", mode="discover", sort="popularity",
                         genre="99", page=2, count=40)
    ms = (time.time() - t0) * 1000
    check(p2.get("cached") is True, "第 2 页命中缓存", "cached=%r" % p2.get("cached"))
    check(len(p2.get("items") or []) == 40, "第 2 页数据完整")
    check(not FAKE_CALLS, "没有为了第 2 页再打 TMDB", str(FAKE_CALLS))
    check(ms < 200, "翻页耗时极低", "%.0fms" % ms)

    print("\n[3] 命中缓存时也要继续预热下一页（连续翻页）")
    FAKE_CALLS.clear()
    o._DISC_WARM["keys"].clear()
    for _ in range(30):
        if any(k[6] == 3 for k in o._tmdb_disc_cache):
            break
        time.sleep(0.1)
    check(any(k[6] == 3 for k in o._tmdb_disc_cache), "第 3 页也被预热")

    print("\n[4] 预热不能滚雪球")
    o._DISC_WARM["keys"].clear()
    o._DISC_WARM["busy"] = 0
    FAKE_CALLS.clear()
    o.tmdb_discover(kind="movie", mode="discover", sort="popularity",
                    genre="99", page=10, count=40)
    # 预热线程跑完后 busy 必须归零、keys 必须清空（否则后续永远不预热）
    for _ in range(40):
        if o._DISC_WARM["busy"] == 0 and not o._DISC_WARM["keys"]:
            break
        time.sleep(0.1)
    check(o._DISC_WARM["busy"] == 0, "busy 归零", str(o._DISC_WARM["busy"]))
    check(not o._DISC_WARM["keys"], "keys 清空", str(o._DISC_WARM["keys"]))
    check(len(FAKE_CALLS) <= 4, "一次调用最多再拉 1 页（不递归预热）",
          "物理页 %s" % FAKE_CALLS)

    print("\n[5] 最后一页不该预热（没有下一页）")
    o._tmdb_disc_cache.clear()
    FAKE_CALLS.clear()
    o._DISC_WARM["keys"].clear()
    # total_pages=30，逻辑页 = 15（每批 2 个物理页）→ 第 15 页是最后一页
    pl = o.tmdb_discover(kind="movie", mode="discover", sort="popularity",
                         genre="99", page=15, count=40)
    time.sleep(0.6)
    check(not any(k[6] == 16 for k in o._tmdb_disc_cache), "第 15 页之后不再预热")

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
