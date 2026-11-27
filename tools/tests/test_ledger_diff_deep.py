#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账本 vs 入库记录的**深层**比对（迭代 B31，为 B4 决策取证）。

`ledger_diff` 回答「现在两边一致吗」；「账本能不能当唯一源头」要回答的是
**账本记得够不够** —— 记录里还有 kind / category / files[].to / files[].state
这些语义，账本里没有对应物，换源头就等于把它们丢掉。

  [1] deep_compare 纯函数：文件条数、名字、记录独有字段
  [2] 单文件种子的名字差异不算毛病（qB 的种名带扩展名）
  [3] ledger_diff(deep=True)：pairs / files_same / files_diff / samples / record_only
  [4] deep=False 时不许计算（大库上白花时间）
  [5] 契约：接口接 ?deep=1、界面只在打开面板时带 deep=1、评估文档在
  [6] `docs/B4-EVALUATION.md` 的两条门槛与 deep 输出对得上（文档不撒谎）

跑法：python tools/tests/test_ledger_diff_deep.py
"""

import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_deep_")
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


def row(name="/data/downloads/tv/x", path="/data/downloads/tv/x", files=None, h="a" * 40):
    return {"resource_id": h, "name": name, "save_path": path, "info_hash": h,
            "expected_files": files if files is not None else [{"name": "a.mkv"}],
            "total_size": 100, "disk_status": "ok", "copy_files": 0}


def rec(src="x", key="/data/downloads/tv/x", files=None, extra=None, h="a" * 40):
    r = {"src": src, "files": files if files is not None else [{"from": "a.mkv", "to": "/m/a.mkv",
                                                                "state": "linked"}],
         "kind": "tv", "category": "tv/日番", "dest": "/m/x", "target": "/m/a.mkv",
         "hash": h, "added_files": [], "meta": {}, "ok": True, "ts": 1}
    if extra:
        r.update(extra)
    return {key: r}


def main():
    print("[1] deep_compare 纯函数")
    d = RL.deep_compare(row(), {"src": "x", "files": [{"from": "a", "to": "/b", "state": "linked"}],
                                "kind": "tv", "category": "tv/日番", "name": "x"})
    check(d["files_ledger"] == 1 and d["files_record"] == 1, "文件条数各 1", d)
    check(d["files_same"] is True, "条数一致", d)
    check(d["name_same"] is True, "名字一致（x == x）", d)
    check("kind" in d["record_only"] and "category" in d["record_only"],
          "记录独有字段里有 kind/category", d["record_only"])
    check("expected_files" in d["ledger_only"], "账本独有字段里有 expected_files",
          d["ledger_only"])

    print("[2] 名字/条数不一致要能看出来")
    d = RL.deep_compare(row(name="[海贼王].One.Piece.S23.2160p.mkv"),
                        {"src": "[海贼王].One.Piece.S23.2160p",
                         "files": [{"from": "a"}, {"from": "b"}]})
    check(d["files_ledger"] == 1 and d["files_record"] == 2, "条数 1 vs 2", d)
    check(d["files_same"] is False, "条数不一致 = False", d)
    # 多条源文件落到同一个库内路径 → 去重后条数才算账本要对的数
    dup = RL.deep_compare(row(), {"src": "x", "files": [
        {"from": "a", "to": "/m/a.mkv"}, {"from": "b", "to": "/m/a.mkv"},
        {"from": "c", "to": "/m/a.mkv/"}]}, ledger_files=1)
    check(dup["files_record"] == 3 and dup["files_record_uniq"] == 1,
          "原始 3 条、去重 1 条", dup)
    check(dup["files_same"] is True, "去重后与账本一致", dup)
    d2 = RL.deep_compare(row(name="/x/y.mkv"), {"src": "/x/y.mkv", "files": []})
    check(d2["name_same"] is True, "全路径 vs 全路径一致", d2)
    d3 = RL.deep_compare(row(name=""), {"src": "x", "files": []})
    check(d3["name_same"] is False, "空名字不算一致", d3)
    # expected_files 是字符串（老库/直接构造）也要能解析
    r_str = row()
    r_str["expected_files"] = json.dumps([{"name": "a"}, {"name": "b"}])
    d4 = RL.deep_compare(r_str, {"src": "x", "files": [{"from": "a"}]})
    check(d4["files_ledger"] == 2, "字符串形式的 expected_files 也能解析", d4)

    print("[3] ledger_diff(deep=True) 汇总")
    led = RL.ResourceLedger(os.path.join(BASE, "deep.db"))
    led.upsert_resource({"resource_id": "a" * 40, "name": "x", "save_path": "/data/downloads/tv/x",
                         "info_hash": "a" * 40, "qb_exists": 1,
                         "expected_files": [{"name": "a"}], "total_size": 1})
    led.upsert_resource({"resource_id": "b" * 40, "name": "y", "save_path": "/data/downloads/tv/y",
                         "info_hash": "b" * 40, "qb_exists": 1,
                         "expected_files": [{"name": "a"}, {"name": "b"}], "total_size": 1})
    entries = {}
    entries.update(rec(src="x", key="/data/downloads/tv/x"))
    entries.update(rec(src="y", key="/data/downloads/tv/y", h="b" * 40,
                       files=[{"from": "a", "to": "/m/a", "state": "linked"}]))
    flat = led.ledger_diff(entries)
    check(flat.get("deep") is None, "deep=False 不产出 deep 段", flat.get("deep"))
    out = led.ledger_diff(entries, deep=True)
    dp = out.get("deep") or {}
    check(dp.get("pairs") == 2, "两对都匹配上", dp)
    check(dp.get("files_same") == 1 and dp.get("files_diff") == 1, "1 对一致 / 1 对不一致", dp)
    check(len(dp.get("files_diff_samples") or []) == 1, "不一致给了样本", dp)
    check("kind" in (dp.get("record_only") or []), "record_only 汇总到 kind", dp)
    check("category" in (dp.get("record_only") or []), "record_only 汇总到 category", dp)

    print("[4] 名字差异单独统计（不算脏数据）")
    cx, cy = "/data/downloads/tv/x", "/data/downloads/tv/y"
    entries[cx]["src"] = "x"          # 与账本 name 一致
    entries[cy]["src"] = "另一个名字"
    out = led.ledger_diff(entries, deep=True)
    dp = out["deep"]
    check(dp["name_same"] >= 1, "至少一对名字一致", dp)
    check(dp["name_diff"] >= 1, "改过名字的能统计出不一致", dp)
    check(out["dirty_count"] == 0, "名字不同不进 dirty（那是语义差异，不是不一致）",
          out["dirty_count"])

    print("[5] 契约：接口 / 界面 / 文档")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"/api/ledger/diff"' in srv, "差异接口在", "")
    check("deep=_deep" in srv and 'get("deep")' in srv, "接口接 ?deep=1", "")
    idx = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("/api/ledger/diff?deep=1" in idx, "界面带 deep=1", "")
    check("深层比对" in idx and "账本还没建模的字段" in idx, "面板上有深层比对那一行", "")
    doc_path = os.path.join(ROOT, "docs", "B4-EVALUATION.md")
    check(os.path.exists(doc_path), "评估文档在 docs/B4-EVALUATION.md", doc_path)
    doc = io.open(doc_path, encoding="utf-8").read()
    check("门槛 A" in doc and "门槛 B" in doc, "文档写清两条门槛", "")
    check("files_same" in doc and "record_only" in doc, "文档引用 deep 的真实字段名", "")
    check("pre-single-source" in doc, "文档写了回滚 tag", "")
    check("LEDGER_SOURCE" in doc, "文档写了灰度开关", "")
    check("14" in doc, "文档写明连续 14 天", "")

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
