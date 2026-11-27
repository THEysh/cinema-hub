# -*- coding: utf-8 -*-
"""字幕段失败计数必须带时间窗（长期测试第 48 轮）。

`SEG_FAIL` 原本是「连续失败次数」的裸计数：一段字幕失败 3 次，前端就永远收到 500，
**永不重试**。但三次失败里有一大半是瞬时的 —— 盘读不到（9p/USB 抖动）、文件正在跨卷
搬（temp_dl → downloads）、qB 正在 recheck 这一段还没落盘。这些情况恢复之后，那一集的
字幕仍然是 500，只能重启 streamer，而且提示写着「片源里的字幕块可能损坏」，把人引到
完全错的方向（长期测试第 45、46 轮刚修过同类问题：读不到 ≠ 不存在）。

修法：`SEG_FAIL[(h, idx, k)] = (次数, 最近一次时间)`，查询统一走 `seg_fail_n()`，
超过 `SUB_FAIL_TTL`（默认 600 秒）的旧账不算。

跑法：python tools/tests/test_sub_fail_ttl.py
"""

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import streamerlib.subs as subs          # noqa: E402
import streamerlib.http as httpmod      # noqa: E402

ok = 0
bad = 0


def check(cond, msg):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s" % msg)


H = "d" * 40


def main():
    # ---- [1] 计数的基本语义
    subs.SEG_FAIL.clear()
    check(subs.seg_fail_n(H, 0, 3) == 0, "[1] 没有失败记录时是 0")
    subs.SEG_FAIL[(H, 0, 3)] = (2, time.time())
    check(subs.seg_fail_n(H, 0, 3) == 2, "[1] 窗口内返回真实次数")
    check(subs.seg_fail_n(H, 0, 4) == 0, "[1] 别的段互不影响")

    # ---- [2] 老格式（纯 int）不会炸，也不会被当成有效失败
    subs.SEG_FAIL[(H, 1, 0)] = 5
    check(subs.seg_fail_n(H, 1, 0) == 0, "[2] 老格式计数按 0 处理（不永久 500）")

    # ---- [3] 超过 TTL 的旧账不算
    old = time.time() - (subs.SEG_FAIL_TTL + 30)
    subs.SEG_FAIL[(H, 2, 0)] = (3, old)
    check(subs.seg_fail_n(H, 2, 0) == 0, "[3] 超过 SUB_FAIL_TTL 的失败清零（自愈）")
    subs.SEG_FAIL[(H, 2, 1)] = (3, time.time())
    check(subs.seg_fail_n(H, 2, 1) >= 3, "[3] 窗口内的三次失败仍然拦")

    # ---- [4] 时间参数可控（测试/排查用），不影响调用方
    check(subs.seg_fail_n(H, 2, 0, now=old + 30) == 3, "[4] 传 now 可以回到窗口内看历史账")
    check(subs.seg_fail_n(H, 2, 0, now=old + subs.SEG_FAIL_TTL + 1) == 0,
          "[4] 传 now 越过窗口即为 0")

    # ---- [5] 失败写入是 (次数, 时间) 二元组，且次数会累加
    subs.SEG_FAIL.clear()
    for _ in range(3):
        with subs.SUBS_LOCK:
            n_f = subs.seg_fail_n(H, 3, 0) + 1
            subs.SEG_FAIL[(H, 3, 0)] = (n_f, time.time())
    v = subs.SEG_FAIL[(H, 3, 0)]
    check(isinstance(v, tuple) and len(v) == 2, "[5] 落库是 (次数, 时间)")
    check(subs.seg_fail_n(H, 3, 0) == 3, "[5] 三次失败后达到拦截线")

    # ---- [6] HTTP 层用的是带窗口的辅助，不是裸字典
    src = open(os.path.join(TOOLS, "streamerlib", "http.py"), encoding="utf-8").read()
    check(src.count("seg_fail_n(h, idx, seg) >= 3") == 2, "[6] 两处判断都走 seg_fail_n")
    check("SEG_FAIL.get((h, idx, seg), 0) >= 3" not in src, "[6] 不再有裸计数判断")
    check("稍后再试会自动重试" in src, "[6] 话术说清「稍后会重试」，不再只怪片源")

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
