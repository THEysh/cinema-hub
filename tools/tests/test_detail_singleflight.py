# -*- coding: utf-8 -*-
"""第 59 轮回归：详情预取的「同一个 id 只算一次」。

`/api/tmdb/details` 一次最多 60 个 id，多开标签页 / 页面重连 / 滚动时连发，都会并发要同一批。
修前实测：4 个并发要同一批 10 个 id → TMDB 被问 **17 次**；60 个 id × 4 个标签就是几百次，
共享 key 直接 429。

还要保住三条：某一条失败不能拖死整批、客户端中途断开不炸、缓存热了不再请求。
"""
import io
import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_det_"))
os.environ["TMDB_API_KEY"] = "k"
os.environ["FINDER_WARM"] = "0"

import organizer as o   # noqa: E402
import server           # noqa: E402

_OK = [0, 0]
N = {"n": 0, "fail_id": ""}
LK = threading.Lock()


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def fake_get(path, tmo=8.0):
    with LK:
        N["n"] += 1
    if N["fail_id"] and N["fail_id"] in path:
        return None, "URLError: boom"          # 本体把「取不到」当降级处理
    time.sleep(0.1)
    return {"id": 1, "title": "x", "genres": []}, None


def batch(pairs):
    return list(server.detail_stream(pairs))


def main():
    o._tmdb_get_json = fake_get
    pairs = [("movie", str(i)) for i in range(10)]

    # [1] 4 个并发同一批 → 只算一遍
    o._tmdb_detail_cache.clear()
    N["n"], N["fail_id"] = 0, ""
    outs = []
    ths = [threading.Thread(target=lambda: outs.append(batch(pairs))) for _ in range(4)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    check(N["n"] == 10, "4 个并发同一批只问 10 次（实际 %d）" % N["n"])
    check(all(o_ and o_[-1].get("done") for o_ in outs), "每份都正常收尾")
    check(all(o_[-1].get("n") == 10 for o_ in outs), "每份都报了 n=10")
    ok_rows = [r for r in outs[0] if r.get("k")]
    check(len(ok_rows) == 10 and all("d" in r for r in ok_rows), "10 条详情逐条吐出")

    # [2] 缓存热了：不再请求
    N["n"] = 0
    batch(pairs)
    check(N["n"] == 0, "缓存命中不再请求（%d）" % N["n"])

    # [3] 某一条失败：整批照常收尾，只那一行是 err
    o._tmdb_detail_cache.clear()
    N["n"], N["fail_id"] = 0, "movie/3"
    rows = batch(pairs)
    check(rows[-1].get("done") is True, "有失败项也照常 done")
    errs = [r for r in rows if r.get("k") == "movie:3"]
    # 取不到时本体给的是「降级详情」（degraded=True），不是 error —— 前端照样能渲染占位卡。
    # 两条路都算合格：只要不是整批挂掉。
    bad_row = errs[0] if errs else {}
    check(len(errs) == 1 and ("err" in bad_row
                              or (bad_row.get("d") or {}).get("degraded") is True),
          "失败那条给 err 或降级详情（%r）" % (list(bad_row.keys()),))
    oks = [r for r in rows if r.get("k") and r["k"] != "movie:3"]
    check(len(oks) == 9 and all("d" in r for r in oks), "其余 9 条照常")

    # [4] 客户端中途断开：只取前两行就不取了，不能炸、也不能把后续请求算重
    o._tmdb_detail_cache.clear()
    N["n"], N["fail_id"] = 0, ""
    gen = server.detail_stream(pairs)
    first = [next(gen), next(gen)]
    gen.close()
    check(len(first) == 2, "先取到两行")
    time.sleep(0.4)                      # 让被放弃的 future 算完
    N["n"] = 0
    batch(pairs)
    check(N["n"] == 0, "断开后重连直接吃缓存（%d 次请求）" % N["n"])

    # [5] 静态：入口/本体分离，超时有上限
    src = io.open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check("def _tmdb_detail_impl(" in src, "本体在 _tmdb_detail_impl")
    check("ev.wait(20)" in src, "等别人算完有 20 秒上限")
    check(src.count("def tmdb_detail(") == 1, "对外只有一个 tmdb_detail")

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
