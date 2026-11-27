#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷流「限流」提示的陈旧性回归测试（纯离线）。

现场（2026-11-10 18:15~18:35）：用户开启刷流、正常加种删种，后端日志里
**一条「限流第 N 次命中」都没有**、档位全程 0，但页面上依然显示
「综合区：馒头限流，暂时取不到新种；成人区：馒头限流，暂时取不到新种」。

根因是提示**粘住**了，不是真在被限流。三条路径叠在一起：

  1. `_fetch_mode()` 命中缓存时直接 return，**不会清掉 `_MODE_ERR`**；
     `_MODE_ERR` 只在「该分区一次全新的成功请求」后才清。
  2. 改了分区交替之后，每个分区**隔一轮才真查一次**，清错的机会少了一半。
  3. 槽位满了（`need <= 0`）时 `_auto_fill()` 直接 return，**根本不调
     `candidates()`**，于是 `_state["error"]` 连刷新都没有。

于是一次几秒钟的瞬时限流，可以在页面上显示几个小时。

本测试锁住：
  1. 缓存命中要清掉该分区的旧错误；
  2. 错误超过保鲜期就不再上报（自动过期）；
  3. 槽位满/引擎关时，旧错误也必须过期，不能无限粘着。

跑法：python tools/tests/test_brush_err_stale.py
"""

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_errstale_"))

import brush                                                     # noqa: E402

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


class Throttled(Exception):
    pass


Throttled.__name__ = "MteamThrottled"


def main():
    print("[1] 缓存命中必须清掉该分区的旧错误")
    brush._MODE_CACHE.clear()
    brush._MODE_ERR.clear()
    brush._cfg["modes"] = ["normal"]
    brush._search = lambda mode, page, size: [{"tid": "t1", "name": "n", "size": 1}]
    brush._fetch_mode("normal", 600)                 # 成功一次，写缓存
    brush._MODE_ERR["normal"] = {"text": "综合区：馒头限流，暂时取不到新种",
                                 "ts": time.time()}
    brush._fetch_mode("normal", 600)                 # 命中缓存
    check("normal" not in brush._MODE_ERR, "缓存命中后错误被清掉",
          str(brush._MODE_ERR))

    print("\n[2] 错误有保鲜期，过期后不再上报")
    brush._MODE_ERR.clear()
    brush._MODE_ERR["normal"] = {"text": "综合区：馒头限流，暂时取不到新种",
                                 "ts": time.time() - (brush.ERR_TTL + 30)}
    texts = brush._mode_err_texts()
    check(texts == [], "过期错误不上报", str(texts))
    brush._MODE_ERR["normal"] = {"text": "综合区：馒头限流，暂时取不到新种",
                                 "ts": time.time()}
    texts = brush._mode_err_texts()
    check(len(texts) == 1, "新鲜错误照常上报", str(texts))

    print("\n[3] 槽位满时不刷候选，旧错误也必须过期")
    # 构造：引擎开、槽位已满 → _auto_fill 不调 candidates()
    brush._cfg["enabled"] = True
    brush._cfg["modes"] = ["normal", "adult"]
    brush._cfg["max_active"] = 1
    brush._cfg["api_gap_sec"] = 0
    brush._state["last_api"] = 0
    brush._state["items"] = {"h1": {"tid": "t", "name": "x", "size": 1,
                                    "added": time.time()}}
    brush._state["error"] = "综合区：馒头限流，暂时取不到新种"
    brush._MODE_ERR.clear()
    brush._MODE_ERR["normal"] = {"text": "综合区：馒头限流，暂时取不到新种",
                                 "ts": time.time() - (brush.ERR_TTL + 60)}
    called = {"n": 0}

    def counting_candidates(force=False):
        called["n"] += 1
        return []

    real = brush.candidates
    brush.candidates = counting_candidates
    try:
        brush._auto_fill()
    finally:
        brush.candidates = real
    check(called["n"] == 0, "槽位满时确实没拉候选", "calls=%d" % called["n"])
    st = brush.status()
    check("限流" not in str(st.get("error") or ""),
          "旧限流文案不再出现在状态里", repr(st.get("error")))
    check(st.get("error_kind") != "throttle",
          "也不再被当成 throttle", repr(st.get("error_kind")))

    print("\n[4] 新鲜限流照旧要显示（别修过头）")
    brush._MODE_ERR["normal"] = {"text": "综合区：馒头限流，暂时取不到新种",
                                 "ts": time.time()}
    brush._state["error"] = brush._mode_err_texts()[0] if brush._mode_err_texts() else ""
    st = brush.status()
    check("限流" in str(st.get("error") or ""), "新鲜限流仍上报", repr(st.get("error")))

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
