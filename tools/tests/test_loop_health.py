#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主循环「静默停摆」：一段抛异常不能拖死其它段，也不能悄无声息。

背景（2026-11-20 长期测试第九轮）：`organizer._loop()` 原来是

    try:
        sync_categories(); scan_once(); check_stale(); check_missing(); ...
    except Exception:
        pass                       # ← 完全静默
    _LOOP_BEAT["ts"] = time.time()

后果有两个，都很难查：
  1. `sync_categories()` 抛一次，**整轮跳过扫描**（用户只看到「新片一直不进库」）；
  2. 心跳照旧更新 → server 的兜底线程认为主循环活着，永远不会补跑；
     日志里一个字都没有，`/api/ping` 也看不出来。

现在的契约：
  · 每个阶段单独 try，互不牵连；
  · 失败记进 `_STAGE_ERR`（含次数与最近一次原因），首次立刻打印、之后 10 分钟一行；
  · 恢复时打印「恢复正常」并清空；
  · `loop_health()` 暴露给 `/api/ping` 与 `/api/jobs`，页面 10 分钟最多提示一次。

跑法：python tools/tests/test_loop_health.py
"""

import os
import sys
import time
import json
import tempfile
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_lh_")
os.environ["STATE_DIR"] = TMP

import organizer          # noqa: E402
import server             # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  → " + str(extra)) if extra and not cond else ""))


def main():
    calls = []

    def boom(name):
        def _f(*a, **kw):
            calls.append(name)
            raise OSError("I/O error")
        return _f

    real = {n: getattr(organizer, n) for n in
            ("sync_categories", "scan_once", "check_stale", "check_missing",
             "trash_sweep", "_auto_reid")}
    try:
        print("\n[1] 一个阶段抛异常，其它阶段照常跑")
        organizer._STAGE_ERR.clear()
        organizer._STAGE_LOG.clear()
        organizer.sync_categories = boom("sync")
        ran = []
        organizer.scan_once = lambda *a, **kw: ran.append("scan")
        organizer.check_stale = lambda *a, **kw: ran.append("stale")
        organizer.check_missing = lambda *a, **kw: ran.append("missing")
        organizer.trash_sweep = lambda *a, **kw: ran.append("trash")
        organizer._auto_reid = lambda *a, **kw: ran.append("reid")
        organizer._jf_pending["flag"] = False
        organizer.one_round()
        check(ran == ["scan", "stale", "missing", "trash", "reid"],
              "同步分类炸了，后面五个阶段全部照跑", ran)
        check("sync_categories" in organizer._STAGE_ERR,
              "失败被记下来了", sorted(organizer._STAGE_ERR))

        print("\n[2] 健康快照能看出是「哪一段」")
        h = organizer.loop_health()
        st = h["stages"].get("sync_categories") or {}
        check(h["ok"] is False and "OSError" in (st.get("error") or ""),
              "loop_health 报出阶段名与原因", h)
        check(int(st.get("fails") or 0) == 1, "失败次数从 1 开始计", st.get("fails"))
        organizer.one_round()
        check(int((organizer.loop_health()["stages"]["sync_categories"]).get("fails")) == 2,
              "再跑一轮 → 次数累加到 2")

        print("\n[3] 恢复之后自己清掉（自愈要看得见）")
        organizer.sync_categories = real["sync_categories"]
        organizer.one_round()
        h = organizer.loop_health()
        check(h["ok"] is True and not h["stages"], "这一阶段好了 → 快照回到干净", h)

        print("\n[4] 多个阶段同时挂：都记下来，不互相覆盖")
        organizer.scan_once = boom("scan")
        organizer.check_missing = boom("missing")
        organizer.one_round()
        h = organizer.loop_health()
        check(set(h["stages"]) == {"scan_once", "check_missing"},
              "两段都记着", sorted(h["stages"]))
        organizer.scan_once = real["scan_once"]
        organizer.one_round()
        h = organizer.loop_health()
        check(set(h["stages"]) == {"check_missing"}, "修好一段只清掉那一段", sorted(h["stages"]))

        print("\n[5] 接口接线：/api/ping 与 /api/jobs 都带着健康信息")
        ping_src = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
        check('"organizer": organizer.loop_health()' in ping_src,
              "/api/ping 里带了 organizer.loop_health()")
        check(ping_src.count("organizer.loop_health()") >= 2,
              "/api/jobs 里也带了（页面 3 秒轮一次，不用额外请求）")
        html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
        check("function warnOrganizer(" in html and "warnOrganizer(d.organizer)" in html,
              "页面会把停摆说出来")
        check("10 * 60 * 1000" in html.split("function warnOrganizer(")[1][:1200],
              "同一句话 10 分钟最多弹一次（别刷屏）")

        print("\n[6] 心跳语义没变：one_round 不碰心跳，_loop 才更新")
        organizer._LOOP_BEAT["ts"] = 0.0
        organizer.one_round()
        check(organizer._LOOP_BEAT["ts"] == 0.0,
              "one_round() 自己不写心跳（测试用它不会污染兜底线程的判断）")
    finally:
        for n, f in real.items():
            setattr(organizer, n, f)

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   ✗ " + m)
    shutil.rmtree(TMP, ignore_errors=True)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
