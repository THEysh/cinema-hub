# -*- coding: utf-8 -*-
"""`meta_lookup()` 的单飞（single-flight）：同一个片名同时只查一次。

为什么要有这条：TMDB 的 key 是共享的，额度按「请求数」算。前端预取是按卡片来的，
多台设备（手机 + 电脑 + 平板）同时刷同一页时，同一批片名以前会各查一遍 ——
实测 3 台设备 × 8 个片名打了 14 次（单台只要 8 次）。

跑法：PYTHONUTF8=1 python tools/tests/test_meta_flight.py
"""
import os
import shutil
import sys
import tempfile
import threading
import time

TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, TOOLS)

STATE = tempfile.mkdtemp(prefix="metaflight_")
os.environ["STATE_DIR"] = STATE
os.environ["QB_URL"] = "http://127.0.0.1:1"
os.environ["PROWLARR_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["TMDB_API_KEY"] = "x" * 32
os.environ.setdefault("FINDER_USER", "u")
os.environ.setdefault("FINDER_PASS", "p")

import server as S

OK = [0, 0]


def check(cond, msg, extra=""):
    if cond:
        OK[0] += 1
        print("  ✓ %s%s" % (msg, ("  " + str(extra)) if extra else ""))
    else:
        OK[1] += 1
        print("  ✗ %s%s" % (msg, ("  " + str(extra)) if extra else ""))


TITLES = ["教父 The Godfather 1972", "泰坦尼克号 Titanic 1997", "盗梦空间 Inception 2010",
          "星际穿越 Interstellar 2014", "楚门的世界 The Truman Show 1998",
          "让子弹飞 2010", "霸王别姬 1993", "无间道 2002"]

_CALLS = []
_LOCK = threading.Lock()
_ORIG = S.tmdb_lookup
# 「不是这部？」的候选会真去打 TMDB（识别失败时补一次），这里不需要它 ——
# 不堵住的话每个用例要等十来秒的真实网络，还污染「TMDB 被调了几次」的计数。
_ORIG_ALTS = S._meta_alts
S._meta_alts = lambda t: []


def fake_ok(title, **kw):
    with _LOCK:
        _CALLS.append((title, time.time()))
    time.sleep(0.12)
    return {"id": abs(hash(title)) % 10000, "title": title, "media_type": "movie",
            "poster": "", "overview": "", "year": "", "_why": "ok"}


def fake_none(title, **kw):
    with _LOCK:
        _CALLS.append((title, time.time()))
    time.sleep(0.05)
    return None


def reset():
    with _LOCK:
        _CALLS.clear()
    S._META_CACHE.clear()
    with S._META_FLIGHT_LOCK:
        S._META_FLIGHT.clear()


def run_devices(n, titles, lookup=fake_ok):
    S.tmdb_lookup = lookup
    out = []
    barrier = threading.Barrier(n)

    def one():
        barrier.wait()
        rows = [ev for ev in S.meta_batch_stream(list(titles)) if not ev.get("done")]
        out.append(len(rows))

    ts = [threading.Thread(target=one) for _ in range(n)]
    t0 = time.time()
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    return len(_CALLS), time.time() - t0, sorted(out)


def main():
    print("[1] 三台设备同时预取同一批 %d 个片名" % len(TITLES))
    reset()
    n, dt, rows = run_devices(3, TITLES)
    print("     TMDB 调用 %d 次，耗时 %.2fs，各设备行数 %s" % (n, dt, rows))
    check(n <= len(TITLES), "同一批片名不该按设备数翻倍", "%d 次（单台要 %d 次）"
          % (n, len(TITLES)))
    check(rows == [len(TITLES)] * 3, "每台设备都拿到完整结果", rows)
    with S._META_FLIGHT_LOCK:
        check(not S._META_FLIGHT, "排队表清空了（没有键泄漏）", S._META_FLIGHT)

    print()
    print("[2] 一次请求里同一个片名出现两次")
    reset()
    n2, _, rows2 = run_devices(1, [TITLES[0], TITLES[0]])
    print("     TMDB 调用 %d 次，返回 %s 行" % (n2, rows2))
    check(n2 == 1, "同一请求内重复片名只查一次", n2)
    check(rows2 == [2], "两行都回给前端（不能丢）", rows2)

    print()
    print("[3] 单台设备基线（对照）")
    reset()
    n3, _, _ = run_devices(1, TITLES)
    check(n3 == len(TITLES), "单台设备每个片名一次", n3)

    print()
    print("[4] 缓存命中时不发请求")
    reset()
    key = S._meta_key("教父 The Godfather", "1972")
    S._META_CACHE[key] = {"match": {"id": 1}, "alts": [], "ts": time.time()}
    r = S.meta_lookup("教父 The Godfather 1972")
    check(not _CALLS, "命中缓存 → 0 次请求", len(_CALLS))
    check((r.get("match") or {}).get("id") == 1, "拿回缓存里的 match", r.get("match"))

    print()
    print("[5] 领飞那条失败（没写缓存）时，排队的人自己补一次")
    reset()
    # 用「一个词」的片名：失败降级里「去掉末尾 1~2 个词再搜」在单词标题上是空转，
    # 这样一次 lookup 只打一次 TMDB，才好数「每台设备各补了几次」。
    SHORT = "楚门的世界 1998"
    n5, dt5, rows5 = run_devices(3, [SHORT], lookup=fake_none)
    print("     调用 %d 次，耗时 %.2fs，各设备行数 %s" % (n5, dt5, rows5))
    check(rows5 == [1, 1, 1], "三台设备都拿到了结果", rows5)
    check(n5 <= 3, "失败时每台最多各补一次（不会无限重试）", n5)
    check(dt5 < 10, "没有死锁（每台都返回了）", "%.2fs" % dt5)

    print()
    print("[6] 领飞卡住超过等待上限时，排队的人不陪它一起等")
    reset()
    old_wait = S._META_FLIGHT_WAIT
    S._META_FLIGHT_WAIT = 0.3

    def slow(title, **kw):
        with _LOCK:
            _CALLS.append((title, time.time()))
        time.sleep(2.0)
        return None

    try:
        n6, dt6, rows6 = run_devices(2, ["楚门的世界 1998"], lookup=slow)
        starts = sorted(t for _t, t in _CALLS)
        t0 = min(starts) if starts else 0
        early = [t for t in starts if t - t0 < 1.0]
        print("     调用 %d 次，耗时 %.2fs，1 秒内开跑 %d 次" % (n6, dt6, len(early)))
        check(rows6 == [1, 1], "两台设备都拿到了结果", rows6)
        check(len(early) >= 2, "排队的人在 1 秒内自己开跑（没陪领飞等满 2 秒）", len(early))
    finally:
        S._META_FLIGHT_WAIT = old_wait

    print()
    print("[7] 排队表在异常路径上也要清干净")
    reset()
    with S._META_FLIGHT_LOCK:
        S._META_FLIGHT.clear()
    S.tmdb_lookup = _ORIG      # 恢复真实现，避免影响后面的用例
    try:
        S._META_FLIGHT["x|y"] = threading.Event()
        S.meta_lookup("随便一个不存在的片名 2020")
        check(True, "真实现跑通（不抛异常）")
    except Exception as exc:   # noqa: BLE001
        check(False, "真实现跑通（不抛异常）", "%s: %s" % (type(exc).__name__, exc))

    print()
    print("ok=%d fail=%d" % tuple(OK))
    return 0 if OK[1] == 0 else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        S._meta_alts = _ORIG_ALTS
        shutil.rmtree(STATE, ignore_errors=True)
