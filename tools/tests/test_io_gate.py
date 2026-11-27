#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""9P I/O 闸门（C1）+ 盘忙指示灯（C3）。

背景：这块盘是 Docker Desktop 的 9P 挂载，os.stat 3.4ms / os.remove 50ms，
任何全盘扫描都是几万个系统调用。以前回收统计、坏文件清单、幽灵扫描、开机预热
各起各的线程，撞在一起时用户点删除要排队几十秒，前端就显示「连不上服务」。

规矩：同一时刻只允许一个全盘扫描；用户动作（删除/移动/整理/还原）只记账、
不排队，扫描看到就让路。用户动作绝不等待闸门，所以不存在反向加锁。

本测试钉住：
  [1] 扫描互斥：有人占着就进不来，且计入 skipped
  [2] 用户动作优先：用户标记在时，扫描等不到名额
  [3] 用户动作结束后，扫描能拿到名额
  [4] 同一线程可重入（防自锁）
  [5] io_busy() 快照字段齐全（界面靠它显示「盘忙」）
  [6] server 侧：闸门被占时 _reclaim_measure()/_badfiles_measure() 返回 None
  [7] /api/io 路由存在 + 前端确实在轮询（静态契约）

跑法：python tools/tests/test_io_gate.py
"""

import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_io_gate_")
os.environ.update({
    "STATE_DIR": os.path.join(TMP, "state"),
    "FINDER_WARM": "0",
    "TMDB_API_KEY": "",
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
    def hold_elsewhere(name, secs=2.0):
        """在**另一个线程**里占住扫描名额（闸门按线程可重入，同线程测不出来）。"""
        box = {}
        ready = threading.Event()

        def _run():
            with o.io_scan(name, 0.5) as got:
                box["got"] = got
                ready.set()
                time.sleep(secs)

        th = threading.Thread(target=_run, name="hold-" + name, daemon=True)
        th.start()
        ready.wait(1.0)
        return th, box

    print("[1] 扫描互斥")
    th, box = hold_elsewhere("测试扫描", 1.5)
    check(box.get("got") is True, "另一个线程拿到名额", box)
    check(o.io_busy()["scan"] == "测试扫描", "快照里能看到在扫什么", o.io_busy())
    got = o.io_scan("第二个扫描", 0)
    check(got.__enter__() is False, "本线程 wait=0 拿不到")
    got.__exit__()
    check(o.io_busy()["skipped"] >= 1, "计入 skipped", o.io_busy()["skipped"])
    th.join(3.0)
    check(o.io_busy()["scan"] == "", "释放后快照清空", o.io_busy())

    print("[2] 用户动作优先：扫描必须让路")
    with o.io_user("删除"):
        check(o.io_busy()["users"] == 1, "用户动作记账")
        check(o.io_busy()["user"] == "删除", "快照里有用户动作名")
        s = o.io_scan("回收统计", 0.2)
        check(s.__enter__() is False, "用户动作期间扫描等 0.2s 也拿不到")
        s.__exit__()
    print("[3] 用户动作结束后可以拿到")
    s2 = o.io_scan("回收统计", 0.5)
    check(s2.__enter__() is True, "用户动作结束后能拿到名额")
    s2.__exit__()

    print("[4] 同一线程可重入（防自锁）")
    with o.io_scan("外层", 0) as a:
        with o.io_scan("内层", 0) as b:
            check(a and b, "嵌套都拿到（重入）")
    check(o.io_busy()["scan"] == "", "最外层退出后释放干净")

    print("[5] io_busy() 快照字段")
    snap = o.io_busy()
    for k in ("busy", "scan", "user", "elapsed", "users", "skipped"):
        check(k in snap, "快照有 %s" % k, snap)

    print("[6] server 侧：闸门被占时不算（宁可晚点出数字）")
    import server as S            # noqa: E402
    calls = {"n": 0}
    real = o.missing_files

    def fake_missing(include_orphans=False):
        calls["n"] += 1
        return []

    o.missing_files = fake_missing
    try:
        th2, box2 = hold_elsewhere("占住", 1.5)
        check(box2.get("got") is True, "辅助线程占住闸门", box2)
        t0 = time.time()
        out = S._reclaim_measure(wait_sec=0.1)
        dt = time.time() - t0
        check(out is None, "闸门被占 → 返回 None", out)
        check(dt < 0.5, "不傻等（实测 %.2fs）" % dt, dt)
        check(calls["n"] == 0, "根本没去扫盘", calls["n"])
        th2.join(3.0)
        out2 = S._reclaim_measure(wait_sec=0.1)
        check(isinstance(out2, dict), "闸门放开后照常算", type(out2))
        check(calls["n"] == 1, "这时才真的扫了一次", calls["n"])
    finally:
        o.missing_files = real

    print("[7] /api/io 路由 + 前端指示灯")
    with open(os.path.join(TOOLS, "server.py"), encoding="utf-8") as fh:
        srv = fh.read()
    check('path == "/api/io"' in srv, "后端起 /api/io")
    check("organizer.io_busy()" in srv, "路由返回 io_busy()")
    with open(os.path.join(TOOLS, "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    check('id="resIo"' in html, "页面上有盘忙指示灯")
    check("async function resIoPoll()" in html, "有轮询函数")
    check("fetch('/api/io'" in html, "轮询打 /api/io")
    check("盘忙" in html, "文案说「盘忙」")
    check("document.hidden" in html, "页面看不见就不问")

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
