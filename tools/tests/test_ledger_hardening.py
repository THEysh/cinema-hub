#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账本库抗损坏（迭代 B6）。

起因：2026-11-26 这台机器的 H: 盘出现介质/索引读取错误，`resources.db` 报
`database disk image is malformed`。而账本是在请求线程里懒加载的 —— 库一坏，
「同步 qB / 核对磁盘 / 资源列表」全线 500，用户完全看不到发生了什么。

本测试钉住：
  [1] 默认日志模式是 DELETE 而不是 WAL（WAL 依赖共享内存 + 精确文件锁，9P 不保证）
  [2] `LEDGER_JOURNAL` 可以覆盖（例如把 STATE_DIR 挪到本地盘后换回 WAL）
  [3] 库文件是垃圾字节时，`ResourceLedger()` 不抛、把坏库改名隔离、新建空库可用
  [4] quick_check 未通过（页级损坏）同样要隔离，不能带病启动
  [5] 正常库不会被误隔离（不能一重启就把好库挪走）
  [6] 隔离后 `quarantined_path()` 能报出坏库名字（日志/排障要用）

跑法：python tools/tests/test_ledger_hardening.py
"""

import io
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_ledger_hard_")
os.environ.update({
    "STATE_DIR": os.path.join(TMP, "state"),
    "FINDER_WARM": "0",
    "TMDB_API_KEY": "",
    "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1",
    "JELLYFIN_API_KEY": "",
    "FINDER_DISKS": TMP,
})
os.environ.pop("LEDGER_JOURNAL", None)
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import resource_ledger as rl      # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def journal_of(path):
    conn = sqlite3.connect(path, timeout=5)
    try:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()


def main():
    print("[1] 默认 DELETE：9P 上不能用 WAL")
    p1 = os.path.join(TMP, "a.db")
    led = rl.ResourceLedger(p1)
    check(journal_of(p1) == "delete", "新库日志模式是 delete", journal_of(p1))
    led.upsert_resource({"resource_id": "r1", "name": "甲", "save_path": "/x"})
    check(led.get_resource("r1")["name"] == "甲", "库照常能读写")
    check(led.quarantined_path() == "", "好库不会被隔离")

    print()
    print("[2] LEDGER_JOURNAL 可覆盖")
    os.environ["LEDGER_JOURNAL"] = "WAL"
    p2 = os.path.join(TMP, "b.db")
    rl.ResourceLedger(p2)
    check(journal_of(p2) == "wal", "LEDGER_JOURNAL=WAL 生效", journal_of(p2))
    os.environ.pop("LEDGER_JOURNAL", None)

    print()
    print("[3] 垃圾文件 → 隔离 + 重建，不抛异常")
    p3 = os.path.join(TMP, "garbage.db")
    with io.open(p3, "wb") as f:
        f.write(b"this is definitely not a sqlite database" * 40)
    try:
        led3 = rl.ResourceLedger(p3)
        ok_open = True
    except Exception as exc:              # noqa: BLE001
        led3 = None
        ok_open = False
        print("     异常：%s: %s" % (type(exc).__name__, exc))
    check(ok_open, "坏库不会把调用方炸掉")
    if led3 is not None:
        q = led3.quarantined_path()
        check(bool(q) and os.path.exists(q), "坏库被改名留档", q)
        check("corrupt-" in q, "留档名字带 corrupt- 时间戳", q)
        led3.upsert_resource({"resource_id": "r2", "name": "乙"})
        check(led3.get_resource("r2")["name"] == "乙", "重建出来的新库可写可读")

    print()
    print("[4] 页级损坏（quick_check 不过）也要隔离")
    p4 = os.path.join(TMP, "paged.db")
    led4 = rl.ResourceLedger(p4)
    for i in range(200):
        led4.upsert_resource({"resource_id": "k%d" % i, "name": "行%d" % i,
                              "save_path": "/d/%d" % i})
    led4._connect().close()
    size = os.path.getsize(p4)
    # 把中间几页写成垃圾：文件头完好，所以 connect 能过，但 quick_check 会报错
    with io.open(p4, "r+b") as f:
        f.seek(max(4096, size // 3))
        f.write(b"\xff" * 8192)
    try:
        conn = sqlite3.connect(p4, timeout=5)
        bad = str(conn.execute("PRAGMA quick_check").fetchone()[0]).lower() != "ok"
        conn.close()
    except sqlite3.DatabaseError:
        bad = True
    check(bad, "（前置）这确实是一个 quick_check 不过的库")
    led5 = rl.ResourceLedger(p4)
    check(bool(led5.quarantined_path()), "页级损坏也被隔离", led5.quarantined_path())
    led5.upsert_resource({"resource_id": "r3", "name": "丙"})
    check(led5.get_resource("r3")["name"] == "丙", "隔离后新库可用")

    print()
    print("[5] 服务端契约：boot 起来会拉账本，坏库不该带崩进程")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check("_state_backup_loop" in srv and 'name="state-backup"' in srv,
          "main 里起了 state-backup 线程")
    ledger_src = io.open(os.path.join(TOOLS, "resource_ledger.py"), encoding="utf-8").read()
    check("_quarantine_if_corrupt" in ledger_src, "有隔离函数")
    check("PRAGMA journal_mode=WAL" not in ledger_src.split("def _connect")[1][:900],
          "_connect 里不再硬写 WAL")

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
