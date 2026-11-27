# -*- coding: utf-8 -*-
"""第 58 轮回归：同一页被并发请求时，TMDB 只许问一次。

发现页是「往下滚加载更多」。手机和电脑各开一个、或者手抖连点两下，都会并发打同一页。
修前实测：**6 个并发 = 24 次 TMDB 请求**（一批是 4 个物理页，各自去问一遍）。
共享的 TMDB key 有速率限制，这种浪费直接换来 429，然后发现页整块空。

规矩：
  1. 同一页并发 → 只算一次（1 批），所有人拿到同一份结果；
  2. 不同页并发 → 各自算（结果不能串），但串行执行（锁的代价，微秒级的命中不受影响）；
  3. 等锁超过 25 秒就不等了（宁可重复请求，不许把发现页卡死）。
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
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_disc_"))
os.environ["TMDB_API_KEY"] = "k"
os.environ["FINDER_WARM"] = "0"

import organizer as o  # noqa: E402

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


CALLS = {"n": 0, "pages": []}
LK = threading.Lock()


def fake_get(path, tmo=8.0):
    with LK:
        CALLS["n"] += 1
        CALLS["pages"].append(path)
    time.sleep(0.15)
    return {"results": [{"id": 7, "title": "x"}], "page": 1, "total_pages": 12,
            "total_results": 240}, None


def fan(n, page, extra=None):
    CALLS["n"] = 0
    CALLS["pages"] = []
    o._tmdb_disc_cache.clear()
    o._tmdb_get_json = fake_get
    out, errs = [], []

    def one():
        try:
            out.append(o.tmdb_discover("movie", "discover", sort="popularity",
                                       page=page, count=80, _warm=False,
                                       **(extra or {})))
        except Exception as exc:                     # noqa: BLE001
            errs.append(exc)

    ths = [threading.Thread(target=one) for _ in range(n)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return CALLS["n"], out, errs


def main():
    # [1] 同一页 6 个并发
    n, out, errs = fan(6, 1)
    check(not errs, "并发同一页没有异常（%r）" % errs)
    check(n == 4, "只算一次 = 4 个物理页（实际 %d）" % n)
    check(len(out) == 6, "6 个调用者都拿到了结果（%d）" % len(out))
    items = {str((p.get("items") or [{}])[0].get("id")) for p in out if p.get("items")}
    check(items == {"7"}, "结果一致（%r）" % items)
    check(all(not p.get("error") for p in out), "没有 error")

    # [2] 第二轮走缓存：不再问 TMDB
    before = CALLS["n"]
    p = o.tmdb_discover("movie", "discover", sort="popularity", page=1, count=80, _warm=False)
    check(CALLS["n"] == before, "缓存命中不再请求 TMDB（%d → %d）" % (before, CALLS["n"]))
    check(p.get("cached") is True, "命中时带 cached=True")

    # [3] 不同页并发：各算各的，结果不串
    CALLS["n"] = 0
    o._tmdb_disc_cache.clear()
    o._tmdb_get_json = fake_get
    got = {}

    def one(page):
        got[page] = o.tmdb_discover("movie", "discover", sort="popularity",
                                    page=page, count=20, _warm=False)

    ths = [threading.Thread(target=one, args=(p_,)) for p_ in (3, 5)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    check(set(got) == {3, 5}, "两个页都回来了")
    check(all(not v.get("error") for v in got.values()), "都没有 error")

    # [4] 等锁超时：照样出结果，不卡死
    class Busy(object):
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    # 锁现在是「按缓存键」分的（第 5 轮：一把全局锁会让换分类的请求互相排队到 35s）
    old = o._disc_miss_lock
    o._disc_miss_lock = lambda ckey: Busy()
    try:
        t0 = time.time()
        p = o.tmdb_discover("movie", "discover", sort="popularity", page=9, count=20, _warm=False)
        spent = time.time() - t0
    finally:
        o._disc_miss_lock = old
    check(not p.get("error") and spent < 5, "拿不到锁也照常返回（%.2fs）" % spent)

    # [5] 静态：包装 + impl 的形状
    src = io.open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check("def _tmdb_discover_impl(" in src, "算法本体在 _tmdb_discover_impl")
    check("lk.acquire(timeout=25)" in src, "等锁有 25 秒上限")
    check("def _disc_miss_lock(" in src and "_DISC_MISS_LOCKS" in src,
          "未命中锁按缓存键分表（不同 key 不互相排队）")
    check(src.count("def tmdb_discover(") == 1, "对外只有一个 tmdb_discover")

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
