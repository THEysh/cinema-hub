#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发现页冷未命中必须有时间预算（2026-11-26 第 11 轮，实盘 39 秒的收口）。

现场（容器日志，重启后仅有的两条慢请求）：
    [slow] [lan] GET /api/discover 6175ms 200
    [slow] [lan] GET /api/discover 39046ms 200
TMDB 走共享 key、多边缘 IP，实测单次请求偶发挂到 10 秒（2+4+4 三次超时），
一批 4 个物理页虽并发，但整批要等最慢那页；一冷就是几十秒。SWR 只救「有旧值」
的情况，**从没成功过的组合**第一次打开仍要干等。

现在：冷未命中的计算放到后台线程，前台最多等 DISCOVER_BUDGET_SEC（默认 8 秒），
超时先回 `warming: true` 的空壳，算完落缓存；前端拿到 warming 过 2 秒自动重问。

本测试钉住：
  [1] 慢计算不许拖住请求：budget=0.3s 时必须 ≤0.6s 返回 warming 占位
  [2] 同一个 key 同一时刻只有一个在算（单飞），并发请求直接拿占位/旧值
  [3] 后台算完后写进缓存，下一次请求毫秒级拿到真数据、warming 消失
  [4] _force=True（后台刷新）不受预算约束，照常同步算
  [5] 前端真的处理 warming 并自动重试（静态契约）

跑法：python tools/tests/test_discover_budget.py
"""

import os
import re
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_disc_budget_")
os.environ.update({
    "STATE_DIR": os.path.join(TMP, "state"),
    "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "QB_URL": "http://127.0.0.1:1", "JELLYFIN_URL": "http://127.0.0.1:1",
    "JELLYFIN_API_KEY": "", "FINDER_DISKS": TMP,
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o            # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def main():
    o.DISCOVER_BUDGET_SEC = 0.3
    calls = {"n": 0}
    real_impl = o._tmdb_discover_impl

    def slow_impl(kind="movie", mode="discover", sort="popularity", genre="",
                  lang="", vote=0.0, page=1, query="", count=20,
                  _warm=True, _force=False):
        """模拟「TMDB 这次很慢」：2 秒才算完，算完自己写缓存（跟真实现一样）。"""
        ck = o._disc_norm(kind, mode, sort, genre, lang, vote, page, query, count)
        hit = None if _force else o._tmdb_disc_cache.get(ck)
        if hit and time.time() - hit[0] < o.TMDB_DISC_TTL:
            payload = dict(hit[1])
            payload["cached"] = True
            return payload          # 真实现里缓存命中在 impl 内部，这里照抄
        calls["n"] += 1
        time.sleep(2.0)
        payload = {"items": [{"id": "1", "title": "真数据"}], "page": page,
                   "total_pages": 3, "total_results": 60, "cached": False, "error": ""}
        o._tmdb_disc_cache[ck] = (time.time(), payload)
        return dict(payload)

    o._tmdb_discover_impl = slow_impl
    o._tmdb_disc_cache.clear()
    o._DISC_INFLIGHT.clear()

    print("[1] budget=0.3s：慢计算不许拖住请求")
    t0 = time.time()
    d1 = o.tmdb_discover(kind="movie", mode="discover", sort="popularity", count=40,
                         _warm=False)
    spent = time.time() - t0
    check(spent < 0.6, "第一次请求 ≤0.6 秒就返回（不等满 2 秒）", "%.2fs" % spent)
    check(bool(d1.get("warming")), "返回 warming 占位", d1)
    check(not d1.get("items"), "占位里没有假数据", d1.get("items"))

    print("[2] 单飞：同一个 key 不会算两遍")
    t0 = time.time()
    d2 = o.tmdb_discover(kind="movie", mode="discover", sort="popularity", count=40,
                         _warm=False)
    spent2 = time.time() - t0
    check(spent2 < 0.3, "并发的第二个请求立刻返回（不排队等后台线程）", "%.2fs" % spent2)
    check(calls["n"] == 1, "真实计算只起了一次", calls["n"])

    print("[3] 后台算完后，下一次就是缓存命中")
    time.sleep(2.4)
    t0 = time.time()
    d3 = o.tmdb_discover(kind="movie", mode="discover", sort="popularity", count=40,
                         _warm=False)
    spent3 = time.time() - t0
    check(spent3 < 0.3, "第三次毫秒级返回", "%.2fs" % spent3)
    check(bool(d3.get("items")), "拿到的是真数据", d3)
    check(not d3.get("warming"), "warming 标记消失", d3.get("warming"))
    check(calls["n"] == 1, "没有再算一遍", calls["n"])

    print("[4] _force=True（后台刷新）不受预算约束")
    calls["n"] = 0
    o._tmdb_disc_cache.clear()
    o._DISC_INFLIGHT.clear()
    t0 = time.time()
    d4 = o.tmdb_discover(kind="tv", mode="trending", count=40, _warm=False, _force=True)
    spent4 = time.time() - t0
    check(spent4 >= 2.0, "_force 同步等算完（后台刷新要的就是真结果）", "%.2fs" % spent4)
    check(bool(d4.get("items")), "_force 返回真数据", d4)

    o._tmdb_discover_impl = real_impl

    print("[5] 前端处理 warming 并自动重试")
    with open(os.path.join(TOOLS, "index.html"), encoding="utf-8") as f:
        html = f.read()
    check("if (d.warming)" in html, "前端识别 warming 标记")
    check("DISC.warm" in html and "setTimeout(() => { DISC.busy = false; loadDisc(reset); }, 2000)" in html,
          "过 2 秒自动重问（最多 4 次）")
    check(re.search(r"DISC\.warm <= 4", html) is not None, "重试有上限，不会无限转")
    with open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8") as f:
        org = f.read()
    check("DISCOVER_BUDGET_SEC" in org and "_disc_warming_stub" in org,
          "预算与占位构造函数都在后端")
    check("_DISC_INFLIGHT" in org, "单飞表在（同一 key 只算一次）")

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for f in FAILED:
            print("   -", f)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
