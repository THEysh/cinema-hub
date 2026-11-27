# -*- coding: utf-8 -*-
"""第 68 轮：搜索页预取（`/api/meta/batch`）在用户划走之后还在算。

一轮预取最多 24 条，每条一次 TMDB 请求（`meta_lookup`：解析 + 搜索 + 详情，跨境
0.5~1.5 秒）。用户在 1 秒内换页/关标签时，以前**照旧把 24 条算完** —— 白烧额度，
而 TMDB 的 key 是共享的（被限流时整页海报/简介都出不来）。

修法：`meta_batch_stream(titles, cancel=None)` + `_ndjson(gen, cancel=)`。
断开时置位，生成器停止等待，并把**还没被 worker 拿走**的 future `cancel()` 掉。
已经发出去的 HTTP 撤不回（和搜索那条链一个道理）。
"""
import io
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import server as S  # noqa: E402

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def main():
    # [1] 不取消：全部跑完，顺序按完成先后，最后一条是 done
    calls = []

    def slow(t):
        calls.append(t)
        time.sleep(0.02)
        return {"parsed": {"show": t}, "match": None, "alts": []}

    real = S.meta_lookup
    S.meta_lookup = slow
    try:
        evs = list(S.meta_batch_stream(["a", "b", "c"]))
        check(len(evs) == 4, "3 条 + done（%d 条事件）" % len(evs))
        check(evs[-1].get("done") is True and evs[-1].get("n") == 3, "收尾 done n=3")
        check(all("meta" in e for e in evs[:-1]), "每条都带 meta")

        # [2] 一开始就取消：一条识别都不该跑
        calls.clear()
        ev = threading.Event()
        ev.set()
        evs = list(S.meta_batch_stream(["x", "y", "z"], cancel=ev))
        check(len(calls) == 0, "已取消 → 一条识别都不发（实际 %d）" % len(calls))
        check(evs and evs[-1].get("done") is True, "仍然以 done 收尾（前端不会卡住）")

        # [3] 中途取消：剩下的不再等（当前这条算完就停）
        calls.clear()
        ev = threading.Event()

        def slow2(t):
            calls.append(t)
            time.sleep(0.15)
            if len(calls) >= 2:
                ev.set()          # 第 2 条跑完时「用户划走了」
            return {"parsed": {}, "match": None, "alts": []}

        S.meta_lookup = slow2
        t0 = time.time()
        got = []
        for e in S.meta_batch_stream([str(i) for i in range(12)], cancel=ev):
            got.append(e)
        dt = time.time() - t0
        metas = [e for e in got if "meta" in e]
        check(len(metas) <= 4, "取消后不再等剩下的（只回了 %d 条）" % len(metas))
        check(dt < 1.2, "整串在 1.2 秒内结束（%.2fs，12 条 × 0.15s 至少要 1.8s）" % dt)
        check(got[-1].get("done") is True, "取消后仍然发 done")

        # [4] 撤掉的是「还没开始」的那些（在跑的撤不回，别假装能撤）
        calls.clear()
        ev = threading.Event()
        ev.set()
        S.meta_lookup = slow
        list(S.meta_batch_stream(["p", "q"], cancel=ev))
        check(len(calls) == 0, "全取消时一条都不进队列")
    finally:
        S.meta_lookup = real


    # [6] 详情预取（/api/tmdb/details）走同一套取消契约 —— 第 68 轮只补了种子名那条
    calls2 = []

    def slow_detail(tid, kind="movie"):
        calls2.append((kind, tid))
        time.sleep(0.02)
        return {"detail": {"id": tid, "title": "x"}}

    real_d = S.organizer.tmdb_detail
    S.organizer.tmdb_detail = slow_detail
    try:
        pairs = [("movie", str(100 + i)) for i in range(5)]
        evs = list(S.detail_stream(pairs, cancel=None))
        check(len([e for e in evs if "d" in e]) == 5, "详情不取消时五条都回（%d）" % len([e for e in evs if "d" in e]))
        check(evs[-1].get("done") is True, "详情流以 done 收尾")

        calls2.clear()
        ev = threading.Event()
        ev.set()
        evs = list(S.detail_stream([("movie", str(200 + i)) for i in range(5)], cancel=ev))
        check(len(calls2) == 0, "详情：已取消 → 一条都不发（%d）" % len(calls2))
        check(evs and evs[-1].get("done") is True, "详情：取消后仍发 done")

        calls2.clear()
        ev = threading.Event()

        def slow_detail2(tid, kind="movie"):
            calls2.append(tid)
            time.sleep(0.12)
            if len(calls2) >= 2:
                ev.set()
            return {"detail": {"id": tid}}

        S.organizer.tmdb_detail = slow_detail2
        t0 = time.time()
        got = list(S.detail_stream([("movie", str(300 + i)) for i in range(12)], cancel=ev))
        dt = time.time() - t0
        check(len([e for e in got if "d" in e]) <= 4,
              "详情：取消后不再等剩下的（回 %d 条）" % len([e for e in got if "d" in e]))
        check(dt < 1.2, "详情：整串 1.2 秒内结束（%.2fs）" % dt)
    finally:
        S.organizer.tmdb_detail = real_d

    check("detail_stream(pairs, cancel=_c)" in io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read(),
          "handler 给详情流也传了取消事件")

    # [5] 接线：handler 里建了 Event 并传给 _ndjson
    src = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check("threading.Event()" in src and "meta_batch_stream(ts, cancel=_c)" in src,
          "handler 建 cancel 事件并传下去")
    check("def _ndjson(self, gen, cancel=None)" in src, "_ndjson 接收 cancel")
    check("gen.close()" in src, "断开时关闭生成器（让 finally 立刻跑）")
    check("预取被取消" in src and "条还没开始的识别" in src,
          "撤掉时打日志（观测得到）")

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
