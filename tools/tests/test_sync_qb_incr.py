#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""L1「同步 qB」增量（迭代 B3）。

以前每个种子每次同步都要拉 2 个 qB 接口（`trackers` + `files`）：35 个种子 = 70 次
HTTP，实测一次同步 10.8 秒全花在这。种子清单 `/torrents/info` 一秒就能拿到，所以
用清单里的签名判「要不要重拉」：状态/进度/上传量/落点/大小/名字都没动就复用上次的
trackers + files；TTL（默认 60 秒）兜底，过了就强制重拉一次。

本测试钉住：
  [1] 第一次同步：每个种子 2 次详情调用
  [2] 第二次（签名没变）：0 次详情调用，cache_hit = N
  [3] 只有一个种子进度变了 → 只重拉它
  [4] force=True → 全部重拉
  [5] 超过 TTL → 重拉
  [6] 种子从清单消失 → 缓存条目被清掉（不无限长）
  [7] 命中缓存时写进账本的结果与不命中时**完全一致**（不能图快写错）
  [8] server 静态契约：`force` 从路由传到 sync_qb
  [9] 落点以入库记录为准（记录在就给记录路径，不在/不存在才用 qB 的）

跑法：python tools/tests/test_sync_qb_incr.py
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

TMP = tempfile.mkdtemp(prefix="mpj_sync_incr_")
os.environ.update({
    "STATE_DIR": os.path.join(TMP, "state"),
    "FINDER_WARM": "0",
    "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import resource_ledger as rl      # noqa: E402
import resource_sync as rs        # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def mk(name):
    return rl.ResourceLedger(os.path.join(TMP, name + ".db"))


class FakeQB:
    """最小 qB：`/torrents/info` 返回清单，trackers/files 各返回固定内容并计数。"""

    def __init__(self, torrents):
        self.torrents = torrents
        self.calls = []          # 记录路径（去掉 hash 查询串）

    def call(self, path, form=None):
        base = path.split("?")[0]
        self.calls.append(base)
        if base == "/api/v2/torrents/info":
            return json.dumps(self.torrents)
        if base == "/api/v2/torrents/trackers":
            return json.dumps([
                {"url": "https://tracker.m-team.io/announce/abc", "status": 2, "msg": "Success"},
                {"url": "** [DHT] **", "status": 0, "msg": ""},
            ])
        if base == "/api/v2/torrents/files":
            return json.dumps([{"name": "e01.mkv", "size": 100},
                               {"name": "e02.mkv", "size": 200}])
        return "{}"

    def detail_calls(self):
        return len([c for c in self.calls
                    if c in ("/api/v2/torrents/trackers", "/api/v2/torrents/files")])

    def reset(self):
        self.calls = []


def tor(h, name, progress=1.0, uploaded=1000, state="stalledUP"):
    return {"hash": h, "name": name, "content_path": "/data/downloads/movie/" + name,
            "save_path": "/data/downloads/movie", "size": 300, "state": state,
            "progress": progress, "uploaded": uploaded, "added_on": 1700000000}


def main():
    A, Bc = "a" * 40, "b" * 40
    qb = FakeQB([tor(A, "片甲"), tor(Bc, "片乙")])

    print("[1] 第一次同步：每个种子 2 次详情调用")
    led = mk("first")
    r1 = rs.sync_qb(led, qb)
    check(r1.get("ok"), "同步成功", r1)
    check(qb.detail_calls() == 4, "2 个种子 × 2 次 = 4 次", qb.detail_calls())
    check(r1["summary"]["cache_hit"] == 0, "第一次没有命中", r1["summary"])

    print("[2] 第二次（签名没变）：0 次详情调用")
    qb.reset()
    r2 = rs.sync_qb(led, qb)
    check(qb.detail_calls() == 0, "一次详情请求都没发", qb.detail_calls())
    check(r2["summary"]["cache_hit"] == 2, "2 条命中缓存", r2["summary"])
    check(r2["summary"]["detail_fetched"] == 0, "没有重拉", r2["summary"])

    print("[3] 只有一个种子变了 → 只重拉它")
    qb.reset()
    qb.torrents[1]["uploaded"] = 999999      # 片乙 上传量变了
    r3 = rs.sync_qb(led, qb)
    check(qb.detail_calls() == 2, "只重拉 1 个种子的详情", qb.detail_calls())
    check(r3["summary"]["cache_hit"] == 1, "另一个命中", r3["summary"])

    print("[4] force=True → 全部重拉")
    qb.reset()
    r4 = rs.sync_qb(led, qb, force=True)
    check(qb.detail_calls() == 4, "全部重拉", qb.detail_calls())
    check(r4["summary"]["cache_hit"] == 0, "没有命中", r4["summary"])

    print("[5] 超过 TTL → 重拉")
    qb.reset()
    old = rs.SYNC_DETAIL_SEC
    try:
        rs.SYNC_DETAIL_SEC = 0.01
        time.sleep(0.05)
        rs.sync_qb(led, qb)
        check(qb.detail_calls() == 4, "TTL 过了就重拉", qb.detail_calls())
    finally:
        rs.SYNC_DETAIL_SEC = old

    print("[6] 种子从清单消失 → 缓存被清")
    qb.reset()
    qb.torrents = [tor(A, "片甲")]           # 片乙 没了
    rs.sync_qb(led, qb)
    check(Bc not in rs._SYNC_DETAIL["cache"], "消失的种子缓存被删掉",
          list(rs._SYNC_DETAIL["cache"]))

    print("[7] 命中缓存写进账本的结果与不命中一致")
    led_hit = mk("hit")
    qb2 = FakeQB([tor(A, "片甲")])
    rs.sync_qb(led_hit, qb2)                  # 冷
    rs.sync_qb(led_hit, qb2)                  # 全命中
    led_cold = mk("cold")
    qb3 = FakeQB([tor(A, "片甲")])
    rs.sync_qb(led_cold, qb3, force=True)
    a = led_hit.get_resource(A)
    b = led_cold.get_resource(A)
    keys = ("name", "site", "save_path", "total_size", "qb_state", "qb_progress",
            "tracker_status", "tracker_msg", "expected_files")
    diff = {k: (a.get(k), b.get(k)) for k in keys if a.get(k) != b.get(k)}
    check(not diff, "九个字段全一致（命中缓存不等于糊弄数据）", diff)
    check(a.get("expected_files") == ["e01.mkv", "e02.mkv"], "文件清单也对",
          a.get("expected_files"))

    print("[7b] 整批写库：一次 upsert_many，不再逐条 upsert_resource")
    led7 = mk("batch")
    rows = []
    orig_many = led7.upsert_many
    orig_one = led7.upsert_resource

    def spy_many(items):
        rows.append(len(items))
        return orig_many(items)

    led7.upsert_many = spy_many
    one_calls = {"n": 0}

    def spy_one(data):
        one_calls["n"] += 1
        return orig_one(data)

    led7.upsert_resource = spy_one
    rs.sync_qb(led7, FakeQB([tor(A, "片甲"), tor(Bc, "片乙")]), force=True)
    check(rows == [2], "两个种子合并成一次 upsert_many([2])", rows)
    check(one_calls["n"] == 0, "没有逐条 upsert_resource（省掉 N 次 fsync）", one_calls["n"])
    check(len(led7.list_resources(status="all").get("items") or []) == 2, "两条都真写进去了")

    print("[8] server 静态契约：force 能传到底")
    with io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8") as fh:
        srv = fh.read()
    check("def _ledger_layer(self, which, force=False):" in srv, "实现体接收 force")
    check("force=bool(force)" in srv, "传给 sync_qb")
    check('_force = bool(payload.get("force"))' in srv, "路由解析 force")

    print("[9] 落点以「入库记录」为准（B28）")
    # 事故恢复留下的典型：qB 说文件在 /data/temp_dl，记录说在 /data/downloads。
    # 以前每跑一次 sync_qb 就把账本改回 qB 的旧路径，fix_path 的修正被冲掉，来回打。
    led9 = mk("recpath")
    tmpdl = os.path.join(TMP, "temp_dl_case")
    dl = os.path.join(TMP, "downloads_case")
    os.makedirs(dl, exist_ok=True)
    qb9 = FakeQB([{"hash": "r" * 40, "name": "落点打架", "state": "stalledUP",
                   "save_path": tmpdl, "content_path": os.path.join(tmpdl, "落点打架"),
                   "progress": 1.0, "size": 100}])

    class Org9:
        def _org_items(self):
            return [(dl, {"hash": "r" * 40, "src": "落点打架", "target": "/media/x"})]

    rs.sync_qb(led9, qb9, organizer_mod=Org9())
    row = led9.get_resource("r" * 40)
    import os as _os
    _norm = lambda p_: _os.path.normpath(str(p_ or "")).replace("\\", "/")
    check(bool(row) and _norm(row.get("save_path")) == _norm(dl),
          "记录说在 downloads 就写 downloads", row and row.get("save_path"))
    # 没有记录时仍然用 qB 的
    led9b = mk("recpath2")
    qb9b = FakeQB([{"hash": "s" * 40, "name": "纯 qB 种", "state": "stalledUP",
                    "save_path": tmpdl, "content_path": os.path.join(tmpdl, "纯 qB 种"),
                    "progress": 1.0, "size": 100}])

    class OrgEmpty:
        def _org_items(self):
            return []

    res9 = rs.sync_qb(led9b, qb9b, organizer_mod=OrgEmpty())
    rowb = led9b.get_resource("s" * 40)
    check(bool(rowb) and _norm(rowb.get("save_path")) == _norm(os.path.join(tmpdl, "纯 qB 种")),
          "没有记录时用 qB 的 content_path", rowb and rowb.get("save_path"))
    check((res9.get("summary") or {}).get("record_path") == 0,
          "summary 里 record_path=0", res9.get("summary"))
    # 记录路径在盘上不存在时不动（宁可用 qB 说的，也不写一个不存在的路径）
    led9c = mk("recpath3")
    qb9c = FakeQB([{"hash": "t" * 40, "name": "记录路径不存在", "state": "stalledUP",
                    "save_path": tmpdl, "content_path": os.path.join(tmpdl, "记录路径不存在"),
                    "progress": 1.0, "size": 100}])

    class OrgMissing:
        def _org_items(self):
            return [(os.path.join(TMP, "根本没有这个目录"),
                     {"hash": "t" * 40, "src": "记录路径不存在"})]

    rs.sync_qb(led9c, qb9c, organizer_mod=OrgMissing())
    rowc = led9c.get_resource("t" * 40)
    check(bool(rowc) and _norm(rowc.get("save_path")) == _norm(os.path.join(tmpdl, "记录路径不存在")),
          "记录路径不存在时退回 qB 的", rowc and rowc.get("save_path"))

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
