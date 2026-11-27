#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账本「库内文件明细」表（迭代 B32）。

B31 的深层比对暴露了问题：账本里只有 `expected_files`（qB 说这个种子里有什么），
没有「这条记录管哪些库内文件」—— 那是 organized.json 里 `files[].to` 的语义，
也正是「删一条记录该删哪些文件」唯一的依据。B32 给它补上：

  [1] 表结构：resource_files(resource_id, path, src, state)，主键去重
  [2] set_files 整体替换 + 幂等；空列表 = 清空
  [3] delete_resource 级联清白（否则留孤儿行）
  [4] 事件钩子：入库/还原写明细；移动换键时明细跟着搬
  [5] 深层比对优先用明细（files_source 能看出来用的是哪一路）
  [6] 回填工具 `tools/ledger_backfill.py`：只写明细、不新建行、幂等

跑法：python tools/tests/test_ledger_files.py
"""

import io
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_files_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1",
                   "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1"})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import resource_ledger as RL      # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def files(n, prefix="/data/media/tv/x"):
    return [{"from": "s%d.mkv" % i, "to": "%s/e%d.mkv" % (prefix, i), "state": "linked"}
            for i in range(n)]


def main():
    db = os.path.join(BASE, "files.db")
    led = RL.ResourceLedger(db)

    print("[1] 表结构与写入")
    led.upsert_resource({"resource_id": "r1", "name": "n1", "save_path": "/data/downloads/tv/n1"})
    n = led.set_files("r1", files(3))
    check(n == 3, "写 3 行", n)
    rows = led.files_of("r1")
    check(len(rows) == 3, "读回 3 行", rows)
    check(rows[0]["path"].startswith("/data/media/tv/x/"), "路径是绝对落点", rows[0])
    check(rows[0]["src"] == "s0.mkv", "带下载区原名", rows[0])
    check(rows[0]["state"] == "linked", "带状态", rows[0])

    print("[2] 整体替换 + 幂等 + 清空")
    check(led.set_files("r1", files(2)) == 2, "替换成 2 行", "")
    check(len(led.files_of("r1")) == 2, "旧的 3 行没残留", len(led.files_of("r1")))
    before = sorted((r["path"], r["state"]) for r in led.files_of("r1"))
    led.set_files("r1", files(2))
    after = sorted((r["path"], r["state"]) for r in led.files_of("r1"))
    check(before == after, "重放两次结果一样（幂等）", "")
    check(led.set_files("r1", []) == 0, "空列表 = 清空", "")
    check(led.files_of("r1") == [], "清空后读不到", led.files_of("r1"))

    print("[2b] 去重与容错")
    dup = [{"to": "/m/a.mkv"}, {"to": "/m/a.mkv/"}, {"to": ""}, {"nope": 1}, "/m/b.mkv"]
    check(led.set_files("r1", dup) == 2, "同一落点归一化后只算一条，坏行跳过", "")
    check(led.set_files("", files(1)) == 0, "空 resource_id 不写", "")

    print("[3] delete_resource 级联清白")
    led.set_files("r1", files(5))
    check(len(led.files_of("r1")) == 5, "先有 5 行", "")
    led.delete_resource("r1")
    check(led.files_of("r1") == [], "删资源后明细一起没了", led.files_of("r1"))
    check(led.file_counts().get("r1") is None, "计数里也没有孤儿行", led.file_counts())

    print("[4] file_counts 一次查全")
    led.upsert_resource({"resource_id": "a", "name": "a"})
    led.upsert_resource({"resource_id": "b", "name": "b"})
    led.set_files("a", files(4))
    led.set_files("b", files(2))
    c = led.file_counts()
    check(c.get("a") == 4 and c.get("b") == 2, "计数正确", c)

    print("[5] 深层比对优先用明细")
    rec = {"src": "x", "hash": "h-a", "files": files(4), "kind": "tv", "category": "tv/日番"}
    row = {"resource_id": "a", "name": "x", "save_path": "/data/downloads/tv/x",
           "info_hash": "h-a", "expected_files": [{"name": "only-one"}]}
    d_exp = RL.deep_compare(row, rec)                    # 不传明细 → 用 expected_files
    d_det = RL.deep_compare(row, rec, ledger_files=4)    # 传明细 → 用 resource_files
    check(d_exp["files_source"] == "expected_files" and d_exp["files_same"] is False,
          "不传明细时按 expected_files 比（1 vs 4 = 不一致）", d_exp)
    check(d_det["files_source"] == "resource_files" and d_det["files_same"] is True,
          "传了明细时按明细比（4 vs 4 = 一致）", d_det)

    print("[5b] ledger_diff(deep=True) 用明细，并标出 source")
    led.upsert_resource({"resource_id": "h-a", "name": "x", "info_hash": "h-a",
                         "save_path": "/data/downloads/tv/x",
                         "expected_files": [{"name": "only-one"}]})
    led.set_files("h-a", files(4))
    out = led.ledger_diff({"/data/downloads/tv/x": rec}, deep=True)
    dp = out["deep"]
    check(dp["files_source"] == "resource_files", "汇总里标明用的是明细", dp)
    check(dp["files_same"] == 1 and dp["files_diff"] == 0, "明细一致 → 0 条不一致", dp)

    print("[7] 定期校准 on_sync_files（记录被 organizer 改过之后跟上）")
    import ledger_events as LE
    led3 = RL.ResourceLedger(os.path.join(BASE, "sync.db"))
    led3.upsert_resource({"resource_id": "h1", "name": "n", "info_hash": "h1",
                          "save_path": "/data/downloads/tv/n"})
    recs = {"/data/downloads/tv/n": {"src": "/data/downloads/tv/n", "hash": "h1",
                                     "files": files(3)}}
    led3.set_files("h1", files(3))
    r = LE.on_sync_files(recs, ledger=led3)
    check(r["checked"] == 1 and r["updated"] == 0, "条数一致时一次都不写", r)
    recs["/data/downloads/tv/n"]["files"] = files(5)
    r = LE.on_sync_files(recs, ledger=led3, dry_run=True)
    check(r["updated"] == 1 and len(led3.files_of("h1")) == 3, "演练只报不写", r)
    r = LE.on_sync_files(recs, ledger=led3)
    check(r["updated"] == 1 and r["files"] == 5, "真写 5 行", r)
    check(len(led3.files_of("h1")) == 5, "账本明细变成 5 行", led3.files_of("h1"))
    r = LE.on_sync_files({"/data/downloads/tv/ghost": {"src": "/x", "hash": "h9",
                                                       "files": files(2)}}, ledger=led3)
    check(r["checked"] == 0 and r["updated"] == 0, "账本里没有的行不新建", r)
    # 缺失行默认不新建，但 create_missing=True 时走同一个写入口补建
    r = LE.on_sync_files({"/data/downloads/tv/ghost": {"src": "/data/downloads/tv/ghost",
                                                       "hash": "h9", "files": files(2)}},
                         ledger=led3)
    check(r.get("skipped") == 1 and r.get("created") == 0, "默认只计数不新建", r)
    r = LE.on_sync_files({"/data/downloads/tv/ghost": {"src": "/data/downloads/tv/ghost",
                                                       "hash": "h9", "files": files(2)}},
                         ledger=led3, create_missing=True)
    check(r.get("created") == 1, "create_missing 时补建一行", r)
    check(len(led3.files_of("h9")) == 2, "补建时明细一起写", led3.files_of("h9"))
    check("_write_entry(" in io.open(os.path.join(TOOLS, "ledger_events.py"),
                                     encoding="utf-8").read(),
          "补建走同一个写入口 _write_entry", "")

    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('payload.get("create")' in srv, "接口能传 create", "")
    check('parsed.path == "/api/ledger/files/sync"' in srv, "有手工校准接口", "")
    check("on_sync_files(" in srv and "deep=True" in srv,
          "开机差异线程里先校准再算差异", "")

    print("[6] 回填工具契约")
    tool = io.open(os.path.join(TOOLS, "ledger_backfill.py"), encoding="utf-8").read()
    check("def plan(" in tool and "def apply(" in tool, "有 plan/apply 两段", "")
    check("--apply" in tool and "演练模式" in tool, "默认演练，--apply 才写", "")
    check("set_files(" in tool, "只写明细（调 set_files）", "")
    check("upsert_resource(" not in tool, "不新建/不改 resources 行", "")
    check("_match_row(" in tool, "按 hash/落点找对应行", "")
    # ★ 入库记录是懒加载的：独立进程里必须自己 _load_state()，且空表要报错而不是「0 条」
    check("O._load_state()" in tool, "自己加载入库记录（懒加载兜底）", "")
    check("没有读到任何入库记录" in tool and "return 2" in tool,
          "读不到记录时明确报错（不许装作 0 条）", "")
    sch = io.open(os.path.join(TOOLS, "resource_ledger.py"), encoding="utf-8").read()
    check("CREATE TABLE IF NOT EXISTS resource_files" in sch, "表 DDL 在", "")
    check("idx_resfiles_rid" in sch, "resource_id 有索引", "")
    ev = io.open(os.path.join(TOOLS, "ledger_events.py"), encoding="utf-8").read()
    check(ev.count("set_files(") >= 3, "三个事件钩子都写明细", ev.count("set_files("))
    check("files_of(" in ev, "移动换键时把明细搬过去", "")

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
