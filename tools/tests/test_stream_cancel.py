# -*- coding: utf-8 -*-
"""流式搜索的「客户端走了就别再干活」。

第 61 轮实测：模拟连续输入 6 个词、每个都读到 meta 就断 —— 线程 32 → 73、fd 8 → 47，
12 秒后才回到基线。那 41 个线程里绝大部分是「已经发出去、没法撤回」的 urllib 请求
（阻塞式，只能等它超时），但有两件事是可以立刻停的：

1. **不要再开下一路**：扩展词 lane（英/日文再敲一遍所有源）和 dmhy 兜底，
   在前端已经走掉的情况下纯属浪费配额（馒头有限速，白敲会把自己推进冷却）。
2. **不要让请求线程等**：`ThreadPoolExecutor.__exit__` 是 `shutdown(wait=True)`，
   会把请求线程吊在那儿等满 SRC_TIMEOUT 才回。

这里用假源把这两条钉住：不碰网络，只看「被调用了几次」和「close 用了多久」。
"""
import io
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import server  # noqa: E402

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


class Rec(object):
    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()

    def add(self, name):
        with self.lock:
            self.calls.append(name)

    def n(self):
        with self.lock:
            return len(self.calls)


def setup(calls, sleep=0.0, sources=None, dmhy_hits=None):
    """把 search_stream 依赖的几处换成假的，返回 patch 前的原值。"""
    srcs = sources or [
        {"id": "1337x", "name": "1337x"},
        {"id": "knaben", "name": "Knaben"},
    ]

    def fake_lanes(only=None):
        return list(srcs)

    def fake_pro(p_term, p_per, ids, timeout=0, retries=0):
        calls.add("pro:" + str(ids))
        if sleep:
            time.sleep(sleep)
        return []

    def fake_mt(term, per, mode="normal", pages=1, want_rng=None, stats=None,
                alt_query=None):
        calls.add("mt:" + mode)
        if sleep:
            time.sleep(sleep)
        return []

    def fake_dmhy(q):
        if dmhy_hits is not None:
            dmhy_hits.add("dmhy")
        return []

    saved = (server._search_lanes, server._prowlarr_search, server.search_mteam,
             server.search_dmhy, server._resolve_for_stream)
    server._search_lanes = fake_lanes
    server._prowlarr_search = fake_pro
    server.search_mteam = fake_mt
    server.search_dmhy = fake_dmhy
    server._resolve_for_stream = lambda q: ({"zh": q, "en": "", "ja": ""}, [])
    return saved


def restore(saved):
    (server._search_lanes, server._prowlarr_search, server.search_mteam,
     server.search_dmhy, server._resolve_for_stream) = saved


def drain(gen, limit=200):
    out = []
    for ev in gen:
        out.append(ev)
        if len(out) >= limit:
            break
    return out


def main():
    # [1] 没取消 → 两路都跑（对照组，证明测量有效）
    calls = Rec()
    saved = setup(calls)
    try:
        evs = drain(server.search_stream("凡人修仙传"))
    finally:
        restore(saved)
    check(calls.n() >= 2, "不取消时源被真调用（%d 次）" % calls.n())
    check(any(e.get("type") == "done" for e in evs), "不取消时以 done 收尾")

    # [2] 取消后不再开下一路：先收第一个 src，置位，继续收
    calls = Rec()
    cancel = threading.Event()
    saved = setup(calls, sources=[
        {"id": "1337x", "name": "1337x"},
        {"id": "knaben", "name": "Knaben"},
    ])
    try:
        gen = server.search_stream("凡人修仙传", cancel=cancel)
        first = None
        for ev in gen:
            if ev.get("type") == "src":
                first = ev
                break
        check(first is not None, "收到第一个 src 事件")
        n_before = calls.n()
        cancel.set()
        rest = drain(gen)
        gen.close()
    finally:
        restore(saved)
    check(calls.n() == n_before, "置位后没有再发出新请求（%d → %d）"
          % (n_before, calls.n()))
    check(not any(e.get("type") == "extend" for e in rest),
          "置位后没有 extend（扩展词 lane）事件")

    # [3] 已经取消再开始 → 一个请求都不发
    calls = Rec()
    cancel = threading.Event()
    cancel.set()
    saved = setup(calls)
    try:
        evs = drain(server.search_stream("凡人修仙传", cancel=cancel))
    finally:
        restore(saved)
    check(calls.n() == 0, "一开始就取消 → 一个源都没敲（%d）" % calls.n())
    check(evs and evs[0].get("type") == "meta", "仍然先发 meta（前端好显示）")

    # [4] close 不被慢请求吊住：假源每次睡 2 秒，close 必须立刻返回
    calls = Rec()
    saved = setup(calls, sleep=2.0)
    try:
        gen = server.search_stream("凡人修仙传")
        for ev in gen:
            if ev.get("type") == "src":
                break
        t0 = time.time()
        gen.close()
        dt = time.time() - t0
    finally:
        restore(saved)
    check(dt < 0.8, "close 不等在跑的请求（%.2fs）" % dt)

    # [5] dmhy 兜底也受 cancel 管：prowlarr 全挂（私有站）时
    calls = Rec()
    hits = Rec()
    cancel = threading.Event()
    cancel.set()
    saved = setup(calls, sources=[{"id": "mteam", "name": "馒头", "private": True}],
                  dmhy_hits=hits)
    try:
        drain(server.search_stream("凡人修仙传", cancel=cancel))
    finally:
        restore(saved)
    check(hits.n() == 0, "取消后不走 dmhy 兜底")

    # [6] 接线：_stream_search 建 Event、传下去、断开时置位、finally 关生成器
    src = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    i = src.find("def _stream_search")
    body = src[i:i + 2600]
    check("cancel = threading.Event()" in body, "_stream_search 建 cancel 事件")
    check("search_stream(q, only, cancel=cancel)" in body, "把 cancel 传给 search_stream")
    check("cancel.set()" in body, "断开时置位")
    check("gen.close()" in body, "finally 里关掉生成器")
    j = src.find("def search_stream(")
    seg = src[j:j + 16000]
    check("pool.shutdown(wait=False, cancel_futures=True)" in seg,
          "线程池 shutdown(wait=False, cancel_futures=True)")
    check("if not alive():" in seg, "phase 开头看 cancel")
    check("if alive() and extra[\"lanes\"]" in seg, "扩展词 lane 看 cancel")
    check("if alive() and not has_prowlarr" in seg, "dmhy 兜底看 cancel")

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
