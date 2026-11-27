#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账本 vs 入库记录的差异校验（迭代 B2）。

为什么要它：现在有两套状态——`organized.json`（入库记录，真正驱动硬链接/删除）
和 `resources.db`（账本，界面看到的）。两边会悄悄走散：删了没清账、手工改过记录、
入库事件没触发…… 在「账本可以升级成唯一源头」之前，先得让**不一致能被看见**。

本测试钉住 `ResourceLedger.ledger_diff()` 的语义：
  [1] 完全一致 → count 0
  [2] 只在账本里（记录已被删 / 记录被手工改过）→ only_ledger
  [3] 只在记录里（入了库没进账）→ only_records
  [4] 落点对不上 → conflict（why=落点不一致）
  [5] 名字对不上 → conflict（why=名字不一致）
  [6] 纯本地资源（没有 hash）按路径比对
  [7] 差异报告**绝不改数据**（跑两次结果一样，行数不变）
  [8] server/前端静态契约：`GET /api/ledger/diff` + 页面上那行提示 + 明细面板

跑法：python tools/tests/test_ledger_diff.py
"""

import io
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_ledger_diff_")
os.environ.update({
    "STATE_DIR": os.path.join(TMP, "state"),
    "FINDER_WARM": "0",
    "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import resource_ledger as rl      # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


H1 = "a" * 40
H2 = "b" * 40
DL1 = "/data/downloads/movie/片甲"
MD1 = "/data/media/movies/片甲"


def mk(name):
    return rl.ResourceLedger(os.path.join(TMP, name + ".db"))


def main():
    print("[1] 完全一致")
    led = mk("same")
    led.upsert_resource({"resource_id": H1, "info_hash": H1, "name": "片甲",
                         "save_path": DL1, "disk_exists": 1, "disk_status": "ok"})
    recs = {DL1: {"hash": H1, "src": DL1, "name": "片甲", "target": MD1}}
    d = led.ledger_diff(recs)
    check(d["count"] == 0, "没有差异", d)
    check(d["ledger_rows"] == 1 and d["record_rows"] == 1, "行数如实报出",
          (d["ledger_rows"], d["record_rows"]))

    print("[2] 只在账本里")
    led2 = mk("only_ledger")
    # 先把「两边都有」的那条放进去，这样唯一的差异就是 H2（只在账本里）
    led2.upsert_resource({"resource_id": H1, "info_hash": H1, "name": "片甲",
                          "save_path": DL1})
    led2.upsert_resource({"resource_id": H2, "info_hash": H2, "name": "早就删了",
                          "save_path": "/data/downloads/movie/早就删了"})
    d2 = led2.ledger_diff(recs)
    check(d2["count"] == 1, "报了 1 条差异", d2["count"])
    check(d2["orphan_count"] == 1, "没有 qB 种子支撑的算「账本幽灵」", d2["orphan_count"])
    check(len(d2["only_ledger"]) == 1 and d2["only_ledger"][0]["name"] == "早就删了",
          "落在 only_ledger 里", d2["only_ledger"])

    print("[2b] qB 里还活着的行不算幽灵")
    led2b = mk("only_ledger_qb")
    led2b.upsert_resource({"resource_id": H1, "info_hash": H1, "name": "片甲",
                           "save_path": DL1})
    led2b.upsert_resource({"resource_id": H2, "info_hash": H2, "name": "还在下",
                           "save_path": "/data/downloads/movie/还在下", "qb_exists": 1})
    d2b = led2b.ledger_diff(recs)
    check(d2b["count"] == 1 and d2b["orphan_count"] == 0,
          "只有 1 条「只在账本里」且不算幽灵", (d2b["count"], d2b["orphan_count"]))

    print("[3] 只在记录里")
    led3 = mk("only_records")
    recs3 = dict(recs)
    recs3["/data/downloads/movie/新片"] = {"hash": H2, "src": "/data/downloads/movie/新片",
                                           "name": "新片", "target": "/data/media/movies/新片"}
    d3 = led3.ledger_diff(recs3)     # 账本里只有 H1？没有 —— 空账本，两条都只出现在记录里
    check(d3["count"] == 2, "两条都算「只在记录里」", d3["count"])
    check({x["hash"] for x in d3["only_records"]} == {H1, H2}, "hash 对得上",
          d3["only_records"])

    print("[4] 落点对不上")
    led4 = mk("conflict_path")
    led4.upsert_resource({"resource_id": H1, "info_hash": H1, "name": "片甲",
                          "save_path": "/data/downloads/movie/旧落点"})
    d4 = led4.ledger_diff(recs)
    check(d4["count"] == 1 and d4["conflict"], "报了冲突", d4)
    check(d4["conflict"][0]["why"] == "落点不一致", "原因是落点不一致",
          d4["conflict"][0]["why"])

    print("[4b] 单文件种子不算冲突（qB 给文件路径，记录给目录）")
    led4b = mk("conflict_single")
    led4b.upsert_resource({"resource_id": H1, "info_hash": H1, "name": "片甲",
                           "save_path": DL1 + "/e01.mkv"})
    d4b = led4b.ledger_diff(recs)
    check(d4b["count"] == 0, "文件路径与它所在目录视为同一条", d4b)

    print("[5] 名字对不上")
    led5 = mk("conflict_name")
    led5.upsert_resource({"resource_id": H1, "info_hash": H1, "name": "旧名字",
                          "save_path": DL1})
    d5 = led5.ledger_diff(recs)
    check(d5["conflict"] and d5["conflict"][0]["why"] == "名字不一致", "报了名字冲突", d5)

    print("[6] 纯本地资源按路径比")
    led6 = mk("local")
    p1 = MD1 + "/e01.mkv"
    led6.upsert_resource({"resource_id": rl.make_resource_id("", p1), "name": "e01",
                          "save_path": p1})
    d6 = led6.ledger_diff({MD1: {"name": "片甲", "target": MD1}})   # 记录里没有这个文件
    check(d6["count"] >= 1 and any(x["save_path"] == p1 for x in d6["only_ledger"]),
          "按路径认出「只在账本里」", d6["only_ledger"])

    print("[7] 只读：跑两次不改变任何数据")
    before = len(led4.all_rows())
    d4b = led4.ledger_diff(recs)
    after = len(led4.all_rows())
    check(before == after == 1, "行数没变", (before, after))
    check(d4b["count"] == d4["count"], "结论也一样", (d4b["count"], d4["count"]))
    check(led4.get_resource(H1)["save_path"] == "/data/downloads/movie/旧落点",
          "账本数据一个字都没改")

    print("[8] server / 前端契约")
    with io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8") as fh:
        srv = fh.read()
    check('if path == "/api/ledger/diff":' in srv, "server 有 GET /api/ledger/diff")
    check("ledger.ledger_diff(dict(organizer._org_items()))" in srv,
          "路由把入库记录喂给 ledger_diff")
    with io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    # 运维页重构后，前端不再暴露双源差异/观察期内部指标（由后端 /api/ledger/diff 与 doctor.py 承担）
    check('id="opsMain"' in html, "独立运维页 #opsMain 存在")
    check('id="resDiff"' not in html, "前端已移除双源观察期噪音面板")

    print("[N] 「缺种子但文件还在」不是幽灵（B29）")
    # 事故后典型：种子没了、文件从坏盘救回来了 —— 这是六状态里的合法一态，
    # 以前一律算 orphan，观察期永远清不到 0。
    led2 = mk("notorrent")
    led2.upsert_resource({"resource_id": "noq1", "name": "只有文件没种子",
                          "save_path": "/data/downloads/tv/x", "qb_exists": 0,
                          "disk_exists": 1, "status": "no_torrent_usable"})
    led2.upsert_resource({"resource_id": "gh1", "name": "真幽灵",
                          "save_path": "/data/downloads/tv/y", "qb_exists": 0,
                          "disk_exists": 0, "status": "record_only"})
    d2 = led2.ledger_diff({})
    check(d2["orphan_count"] == 1, "只剩 1 条真幽灵", d2["orphan_count"])
    check(d2["no_torrent_count"] == 1, "缺种但有文件的另计 1 条",
          d2.get("no_torrent_count"))
    check([x["resource_id"] for x in d2["only_ledger_orphan"]] == ["gh1"],
          "幽灵清单里是 gh1", [x["resource_id"] for x in d2["only_ledger_orphan"]])
    check([x["resource_id"] for x in d2["only_ledger_no_torrent"]] == ["noq1"],
          "缺种清单里是 noq1",
          [x["resource_id"] for x in d2["only_ledger_no_torrent"]])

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
