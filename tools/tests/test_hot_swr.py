#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""热门榜单必须有「先给旧值 / 冷未命中给预算」（C2）。

现场：`GET /api/hot` 是最后一个还同步傻等的聚合接口，跑测试套件时出现过
`29252ms`。热门页一进来就并发拉 7 个板块（见 hotLoadAll），只要其中几个
撞上 TMDB 的偶发超时（共享 key、多边缘 IP，单次最坏 10 秒），首屏就卡死。

现在与发现页（B16）同构：
  [1] 慢计算不许拖住请求：budget=0.3s 时必须 ≤0.6s 返回 `warming` 占位
  [2] 同一个 (board,page) 同一时刻只有一个在算（单飞），并发请求拿占位
  [3] 后台算完写进缓存，下一次请求毫秒级拿到真数据、warming 消失
  [4] 有旧值但过期 → 立刻回旧值（带 stale 秒数），并在后台刷新
  [5] `_force=True` 不受预算约束（后台刷新必须能真算，否则自我循环）
  [6] 前端真的处理 warming 并自动重问（静态契约）

跑法：python tools/tests/test_hot_swr.py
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

TMP = tempfile.mkdtemp(prefix="mpj_hot_swr_")
os.environ.update({
    "STATE_DIR": os.path.join(TMP, "state"),
    "TMDB_API_KEY": "test-key-for-unit-test",
    "FINDER_WARM": "0",
    "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1",
    "JELLYFIN_API_KEY": "",
    "FINDER_DISKS": TMP,
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o            # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def main():
    o.HOT_BUDGET_SEC = 0.3
    board = o.HOT_BOARDS and list(o.HOT_BOARDS)[0]
    calls = {"n": 0}

    def slow_impl(b, page=1, _force=False):
        """模拟「TMDB 这次很慢」：0.8 秒才算完，算完自己写缓存（跟真实现一样）。"""
        calls["n"] += 1
        time.sleep(0.8)
        payload = {"board": b, "items": [{"id": "1", "title": "慢榜单"}],
                   "page": page, "total_pages": 1, "cached": False, "error": ""}
        ckey = (b, page)
        if len(o._tmdb_hot_cache) >= o.TMDB_HOT_MAX:
            o._tmdb_hot_cache.pop(next(iter(o._tmdb_hot_cache)))
        o._tmdb_hot_cache[ckey] = (time.time(), payload)
        return payload

    real_impl = o._tmdb_hot_board_impl
    o._tmdb_hot_board_impl = slow_impl
    o._tmdb_hot_cache.clear()
    try:
        print("[1] 冷未命中：预算内等不到就先回占位")
        t0 = time.time()
        d = o.tmdb_hot_board(board, 1)
        dt = time.time() - t0
        check(dt <= 0.6, "budget=0.3s 时 ≤0.6s 返回（实测 %.2fs）" % dt, dt)
        check(d.get("warming") is True, "返回 warming 占位", d)
        check(d.get("items") == [], "占位里没有假数据", d.get("items"))

        print("[2] 单飞：算的过程中再来请求，不再开第二个")
        n_before = calls["n"]
        d2 = o.tmdb_hot_board(board, 1)
        check(d2.get("warming") is True, "并发请求拿占位", d2)
        check(calls["n"] == n_before, "没有重复开算（calls 仍为 %d）" % calls["n"], calls["n"])

        print("[3] 后台算完 → 下一次毫秒级命中")
        for _ in range(30):
            if (board, 1) not in o._HOT_INFLIGHT:
                break
            time.sleep(0.1)
        t0 = time.time()
        d3 = o.tmdb_hot_board(board, 1)
        dt3 = time.time() - t0
        check(dt3 < 0.1, "算完之后毫秒级（实测 %.3fs）" % dt3, dt3)
        check(not d3.get("warming"), "不再是 warming", d3.get("warming"))
        check((d3.get("items") or [{}])[0].get("title") == "慢榜单", "拿到了真数据", d3.get("items"))

        print("[4] 旧值过期 → 立刻回旧值 + 后台刷新")
        payload = dict(d3)
        payload["cached"] = False
        o._tmdb_hot_cache[(board, 1)] = (time.time() - o.TMDB_HOT_TTL - 5, payload)
        n_before = calls["n"]
        t0 = time.time()
        d4 = o.tmdb_hot_board(board, 1)
        dt4 = time.time() - t0
        check(dt4 < 0.1, "过期也立刻返回（实测 %.3fs）" % dt4, dt4)
        check(d4.get("stale") and d4["stale"] > o.TMDB_HOT_TTL, "带上 stale 秒数", d4.get("stale"))
        check(len(d4.get("items") or []) == 1, "回的是旧数据（页面不空）", d4.get("items"))
        time.sleep(0.15)
        check(calls["n"] == n_before + 1, "后台真的去刷新了", calls["n"])

        print("[5] _force=True 不受预算约束（后台刷新必须真算）")
        for _ in range(30):
            if (board, 1) not in o._HOT_INFLIGHT:
                break
            time.sleep(0.1)
        o._tmdb_hot_cache.pop((board, 1), None)
        t0 = time.time()
        d5 = o.tmdb_hot_board(board, 1, _force=True)
        dt5 = time.time() - t0
        check(dt5 >= 0.7, "_force 老老实实等算完（实测 %.2fs）" % dt5, dt5)
        check(not d5.get("warming"), "_force 不返回占位", d5.get("warming"))
    finally:
        o._tmdb_hot_board_impl = real_impl
        o._tmdb_hot_cache.clear()

    print("[6] 前端处理 warming 并自动重问")
    with open(os.path.join(TOOLS, "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    i = html.find("async function loadHotBoard")
    check(i > 0, "找得到 loadHotBoard")
    seg = html[i:i + 2600]
    check("d.warming" in seg, "loadHotBoard 处理 warming", seg[:80])
    check("hotSkeleton" in seg, "warming 时画骨架屏")
    check("setTimeout(() => loadHotBoard(id), 2000)" in seg, "2 秒后自动重问")
    check("HOT.warm <= 4" in seg, "重问有上限（最多 4 次）")
    check("HOT.warm = 0" in seg, "拿到数据后计数归零")

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for m in FAILED:
            print("   - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
