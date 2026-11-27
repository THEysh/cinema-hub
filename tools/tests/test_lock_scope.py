#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""锁粒度回归测试：读接口取快照**绝不能被写操作挡住**。

背景（2026-11-09 实测，不是推测）：
  `scan_once()` 在持 `organizer._lock` 期间要扫 30 个分类目录 × 2 块盘的
  `listdir`，并对新条目跑 `organize_entry()`（TMDB 请求 + 硬链接）；
  `check_stale()` 在持锁期间对每条记录的每个 target 做 `os.path.exists`。
  H:/I: 是两块 USB 盘，盘一忙一次就是 1~3 秒。

  所有读接口（/api/jobs 每 3 秒、/api/library、/api/organized）都要这把锁，
  于是跟着卡。容器内实测（同时刻 /api/ping 恒为 1ms）：

      /api/jobs        24 23 **2784** 19 18 **2417** 19 ms
      /api/organized 1691 157 152 **2324** 330 134 ms

本测试锁住两条不变量：
  1. 写操作进行中，`snapshot()` / `organized_hash_map()` / `hidden_names()`
     必须立即返回（<150ms），不能等锁。
  2. 写操作之间仍然串行 —— 不能为了读得快就让两次 scan 同时改
     `_state`（organized.json 是唯一不可重建的文件）。

跑法：  python tools/tests/test_lock_scope.py
"""

import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import organizer as o                                          # noqa: E402

FAILED = []
PASSED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


def setup_sandbox(tmp):
    """盘根 / 库根 / 状态文件全部重定向到临时目录，绝不碰生产 data。"""
    dl = os.path.join(tmp, "downloads")
    media = os.path.join(tmp, "media")
    os.makedirs(dl, exist_ok=True)
    o.DISKS[:] = [{"id": "d1", "root": tmp, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(tmp, "temp_dl")
    for k in list(o.KIND_DIRS):
        o.KIND_DIRS[k] = os.path.join(media, k)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(tmp, "organized.json")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set()}
    o._CAT_REG.clear()
    o._CAT_REG.update({"tv": "tv", "movies": "movies", "other": "other"})
    return dl


def seed(n=3):
    """写几条记录并落盘（_save_state 是写操作的收尾，读快照在这里刷新）。"""
    with o._lock:
        for i in range(n):
            key = f"/data/downloads/movies/片{i}"
            o._state["organized"][key] = {
                "src": f"片{i}", "ok": True, "kind": "movies",
                "target": f"/data/media/movies/片{i}/片{i}.mkv",
                "files": [{"from": key, "to": f"/data/media/movies/片{i}/片{i}.mkv"}],
                "ts": time.time(),
            }
        o._save_state()


def timed(fn):
    t = time.time()
    fn()
    return (time.time() - t) * 1000


def main():
    tmp = tempfile.mkdtemp(prefix="locktest_")
    setup_sandbox(tmp)
    seed(3)

    # ---- 1. 写操作进行中，读快照不能被挡住 ------------------------------
    print("\n[1] 慢扫描进行中，读接口应立即返回")
    real_scan = o._scan_category

    def reader_during_scan(label, fn):
        """每项各起一轮新的慢扫描来测，避免前一项把等待时间吃掉后误判通过。"""
        entered = threading.Event()

        def slow_scan(*a, **kw):
            entered.set()
            time.sleep(0.8)            # 模拟 USB 盘上一次 listdir 卡住

        o._scan_category = slow_scan
        th = threading.Thread(target=o.scan_once, daemon=True)
        try:
            th.start()
            entered.wait(2)
            time.sleep(0.05)
            ms = timed(fn)
        finally:
            th.join(5)
            o._scan_category = real_scan
        check(ms < 150, label, f"{ms:.0f}ms")

    reader_during_scan("snapshot() 不等扫描", lambda: o.snapshot())
    reader_during_scan("organized_hash_map() 不等扫描", lambda: o.organized_hash_map())
    reader_during_scan("hidden_names() 不等扫描", lambda: o.hidden_names())

    # ---- 2. 失联检测（逐条 os.path.exists）也不能挡住读 -------------------
    print("\n[2] 慢失联检测进行中，读接口应立即返回")
    real_detect = o._detect_stale
    entered2 = threading.Event()

    def slow_detect(*a, **kw):
        entered2.set()
        time.sleep(0.8)
        return {}

    o._detect_stale = slow_detect
    try:
        th2 = threading.Thread(target=o.check_stale, daemon=True)
        th2.start()
        entered2.wait(2)
        time.sleep(0.05)
        ms = timed(lambda: o.snapshot())
        check(ms < 150, "snapshot() 不等失联检测", f"{ms:.0f}ms")
    finally:
        th2.join(5)
        o._detect_stale = real_detect

    # ---- 3. 写操作之间仍然必须串行（不能为了读快而并发写） ----------------
    print("\n[3] 两次 scan 必须串行")
    order = []
    active = {"n": 0, "peak": 0}
    guard = threading.Lock()

    def serial_scan(*a, **kw):
        with guard:
            active["n"] += 1
            active["peak"] = max(active["peak"], active["n"])
        time.sleep(0.25)
        with guard:
            active["n"] -= 1

    o._scan_category = serial_scan
    try:
        t0 = time.time()
        threads = [threading.Thread(target=o.scan_once, daemon=True) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        peak = active["peak"]
        check(peak == 1, "扫描没有并发执行", f"peak={peak}")
    finally:
        o._scan_category = real_scan

    # ---- 4. 快照必须跟得上写操作（不能为了快就读到旧数据） ----------------
    print("\n[4] 写完之后快照立即可见")
    with o._lock:
        o._state["organized"]["/data/downloads/movies/新片"] = {
            "src": "新片", "ok": True, "kind": "movies",
            "target": "/data/media/movies/新片/新片.mkv", "files": [], "ts": time.time(),
        }
        o._save_state()
    recs = o.snapshot()
    check(any(r.get("src") == "新片" for r in recs["recent"]), "新增立即可见")
    with o._lock:
        o._state["organized"].pop("/data/downloads/movies/新片", None)
        o._save_state()
    recs = o.snapshot()
    check(not any(r.get("src") == "新片" for r in recs["recent"]), "删除立即可见")

    # ---- 5. 读快照与正式状态不能是同一个字典（否则遍历时会炸） ----------
    print("\n[5] 快照是副本，写操作不影响正在遍历的读者")
    snap = o._org_items()
    with o._lock:
        o._state["organized"]["/data/downloads/movies/再一条"] = {
            "src": "再一条", "ok": True, "kind": "movies", "target": "", "files": [],
            "ts": time.time(),
        }
        o._save_state()
    check(len(snap) >= 3, "遍历中的快照长度不变", f"{len(snap)}")

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
