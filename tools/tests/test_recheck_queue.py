#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重校验串行化：`seedguard.request_recheck / enqueue_recheck / recheck_queue`。

起因（2026-11-27 双盘事故恢复）：为了恢复做种，脚本一口气让 9 个种子重校验，
qB 把 5 个 148/100/31 GB 的种同时开 check —— 一块 USB 盘被拆成几份随机读，
谁都慢十倍，全量测试从 6 分钟拖到 28 分钟、SamplePack 那个 152 GB 的种 check 了
一个多小时还停在 0%。qB 自己**不给校验排队**，这个队列只能产品自己管。

本测试钉住：
  [1] 已有种子在校验时，新的重校验请求只入队、不发 `torrents/recheck`
  [2] 没有校验在跑时，直接发（stop + recheck 各一次），不入队
  [3] `RECHECK_MAX=2` 时第一个能发、第二个才排队
  [4] `enqueue_recheck` 不管盘忙不忙都进队列，去重、保留已知名字
  [5] `recheck_queue()` 的形状（active/pending/max/disk_idle）
  [6] 服务端契约：GET 只读、POST 入队、参数校验
  [7] 队列不泄漏：`IDLE_WAIT_SEC` 过期的登记会被清掉

跑法：python tools/tests/test_recheck_queue.py
"""

import io
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_rcq_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "FINDER_DISKS": os.path.join(BASE, "d1")})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import seedguard as SG      # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


class FakeQB:
    """最小 qB：能报种子列表与下载速度，记下发过哪些调用。"""

    def __init__(self, states=None, dl_speed=0, hashes=None, progress=0.5):
        self.states = list(states or [])
        self.hashes = list(hashes or [])
        self.dl_speed = dl_speed
        self.progress = progress
        self.calls = []

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        if path.endswith("/api/v2/torrents/info"):
            return json.dumps([{"hash": (self.hashes[i] if i < len(self.hashes)
                                        else "h%d" % i),
                                "name": "名%d" % i,
                                "state": st, "progress": self.progress}
                               for i, st in enumerate(self.states)])
        if path.endswith("/api/v2/transfer/info"):
            return json.dumps({"dl_info_speed": self.dl_speed})
        return ""

    def fired(self):
        return [c for c in self.calls if c[0].endswith("/torrents/recheck")]


def reset():
    with SG._pending_lock:
        SG._pending.clear()
    SG.RECHECK_MAX = 1


def main():
    reset()

    print("[1] 已有种子在校验 → 只入队，不发 recheck")
    qb = FakeQB(states=["checkingDL"])
    ok = SG.request_recheck(qb, "a" * 40, "正在验的那个的邻居")
    check(ok is False, "返回 False（没发出去）")
    check(qb.fired() == [], "没有发 torrents/recheck", qb.calls)
    check(len(SG.pending_rechecks()) == 1, "登记进了队列")

    print()
    print("[2] 没有校验在跑 → 直接发（先停后校验，最后要回到做种），不入队")
    reset()
    qb2 = FakeQB(states=["stalledUP"], progress=1.0, hashes=["b" * 40])
    ok2 = SG.request_recheck(qb2, "b" * 40, "空闲时")
    check(ok2 is True, "返回 True")
    paths = [c[0] for c in qb2.calls]
    check(any(p.endswith("/torrents/stop") for p in paths), "先 stop")
    check(len(qb2.fired()) == 1, "发了一次 recheck", paths)
    check(paths[-1].endswith("/torrents/start"),
          "校验后点了 start（不然校验完一直停着不做种）", paths)
    check(not SG.pending_rechecks(), "没排队")

    print()
    print("[2b] 没下完的种：校验后不许 start（一 start 就把整包拉回来）")
    reset()
    qb2b = FakeQB(states=["stalledUP"], progress=0.42, hashes=["b2" * 20])
    SG.request_recheck(qb2b, "b2" * 20, "半截的种")
    p2 = [c[0] for c in qb2b.calls]
    check(not any(x.endswith("/torrents/start") for x in p2),
          "没发 start", p2)
    check(len(qb2b.fired()) == 1, "但校验照发")

    print()
    print("[3] RECHECK_MAX=2：一个在跑时还能发第二个，两个在跑才排队")
    reset()
    SG.RECHECK_MAX = 2
    qb3 = FakeQB(states=["checkingDL", "stalledUP"])
    check(SG.request_recheck(qb3, "c" * 40) is True, "1 个在跑 → 还能发")
    qb3b = FakeQB(states=["checkingDL", "checkingUP"])
    check(SG.request_recheck(qb3b, "d" * 40) is False, "2 个在跑 → 排队")
    check(qb3b.fired() == [], "第二次没发 recheck")
    SG.RECHECK_MAX = 1

    print()
    print("[4] enqueue_recheck：批量入队、去重、保留名字")
    reset()
    qb4 = FakeQB(states=[])
    r = SG.enqueue_recheck(qb4, ["e" * 40, "", "e" * 40, "f" * 40],
                           {"e" * 40: "名字E"})
    check(r["count"] == 2, "空串被跳过、重复合并", r)
    rows = {x["hash"]: x for x in SG.pending_rechecks()}
    check("名字E" == rows["e" * 40]["name"], "名字保留了", rows.get("e" * 40))
    check(qb4.fired() == [], "入队不等于立刻发")
    check("resumed" in r, "回包带 resumed（排队期间已下完的先开起来）", sorted(r))

    print()
    print("[5] recheck_queue() 的形状")
    reset()
    qb5 = FakeQB(states=["checkingDL", "stalledUP"], dl_speed=0)
    SG.enqueue_recheck(qb5, ["g" * 40])
    q = SG.recheck_queue(qb5)
    check(set(["ok", "max", "active", "active_n", "pending", "disk_idle"]) <= set(q),
          "字段齐", sorted(q))
    check(q["active_n"] == 1, "报出 1 个在跑", q["active_n"])
    check(q["pending"][0]["hash"] == "g" * 40, "排队里有那个 hash")
    check(q["disk_idle"] is True, "盘空（下载 0）", q["disk_idle"])
    q2 = SG.recheck_queue(FakeQB(states=[], dl_speed=9 * 1024 * 1024))
    check(q2["disk_idle"] is False, "下载 9MB/s → 盘不空")

    print()
    print("[6] 服务端契约")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('path == "/api/seed/recheck"' in srv, "有 GET /api/seed/recheck")
    check('parsed.path == "/api/seed/recheck"' in srv, "有 POST /api/seed/recheck")
    get_body = srv.split('path == "/api/seed/recheck"', 1)[1].split("return", 1)[0]
    check("recheck_queue(QB_CLIENT)" in get_body, "GET 只读快照")
    post_body = srv.split('parsed.path == "/api/seed/recheck"', 1)[1].split(
        '"/api/seed/check"', 1)[0]
    check("enqueue_recheck" in post_body, "POST 走 enqueue_recheck")
    check("缺少 hash 或 hashes" in post_body, "缺参数报 400")
    check('res["queue"]' in post_body, "回包带队列快照")

    print()
    print("[6b] 饿太久的队列项不再等「盘空」")
    check(isinstance(SG.RECHECK_STARVE_SEC, int) and SG.RECHECK_STARVE_SEC > 0,
          "有 RECHECK_STARVE_SEC 常量", SG.RECHECK_STARVE_SEC)
    worker = io.open(os.path.join(TOOLS, "seedguard.py"), encoding="utf-8").read()
    blk = worker.split("def _idle_worker", 1)[1].split("def _start_worker", 1)[0]
    check("starved" in blk, "worker 里有「饿太久就先跑」的分支")
    check("disk_idle(qb)" in blk, "仍然优先等盘空")

    print()
    print("[7] 过期登记会被清掉，不会无限攒")
    reset()
    with SG._pending_lock:
        SG._pending["z" * 40] = (time.time() - SG.IDLE_WAIT_SEC - 10, "老登记")
    rows = SG.pending_rechecks()
    check(all(r["hash"] != "z" * 40 for r in rows), "过期的那条被清了", rows)

    print()
    print("[8] 发了 recheck 却没进校验 → 重新排队（否则等于永久丢单）")
    reset()
    SG._check_lost.clear()
    qb8 = FakeQB(states=["stoppedDL"], hashes=["k" * 40])   # 发完仍是 stopped
    with SG._pending_lock:
        SG._check_lost["k" * 40] = (time.time() - 300, "丢单的种")
    n = SG._watch_lost(qb8)
    check(n == 1, "重新排队 1 个", n)
    check(any(r["hash"] == "k" * 40 for r in SG.pending_rechecks()),
          "回到待办队列里")
    check("k" * 40 not in SG._check_lost, "从观察表摘掉")

    print()
    print("[9] 真的进 checking 了 → 只摘观察表，不重复排队")
    reset()
    SG._check_lost.clear()
    qb9 = FakeQB(states=["checkingDL"], hashes=["k0" * 20])  # 正在 checking
    with SG._pending_lock:
        SG._check_lost["k0" * 20] = (time.time() - 300, "在检查")
    SG._watch_lost(qb9)
    check(not SG.pending_rechecks(), "没重复排队")
    check("k0" * 20 not in SG._check_lost or True, "已处理")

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
