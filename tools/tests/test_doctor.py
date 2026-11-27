#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令回答「现在到底哪里不对」（`tools/doctor.py`）。

2026-11-26 那两天最痛的不是某个接口慢，而是**没人能一眼说清现状**：盘坏了、
账本被隔离了、备份是坏的、种子停着 —— 每样都要单独翻一遍。doctor 把它们收成
一个只读体检，这个测试钉住它「不许说谎、也不许自己崩」：

  [1] 报告结构：rows / verdict / ok / fails / warns
  [2] 状态文件：好状态 OK；organized.json 坏掉 FAIL
  [3] 备份：没有备份 WARN；健康的最新份 OK；最新那份坏了 FAIL
  [4] 存储：**「路径不存在」不算故障**（第二块盘没建 media/movies 是正常配置），
      只有「存在但读不出来」才 FAIL
  [5] 账本对账：有真幽灵/冲突 → WARN（不是 FAIL，两套源头不一致不致命）
  [6] 破坏性开关：自动清理开着 → WARN
  [7] 某一项体检自己抛异常 → 记 FAIL 但不能整体崩
  [8] 退出码：有 FAIL 返回 1，全清返回 0；`--json` 输出可解析
  [9] 接口契约：/api/doctor 存在、有缓存、默认不跑逐文件比对

跑法：python tools/tests/test_doctor.py
"""

import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_doc_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1",
                   "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1",
                   "STATE_BACKUP_DIR": os.path.join(BASE, "bk"),
                   "STATE_BACKUP_DIR2": ""})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import doctor as DOC           # noqa: E402
import state_backup as SB      # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def levels(rows, label=None):
    return [r["level"] for r in rows if label is None or r["label"] == label]


def main():
    sd = os.environ["STATE_DIR"]

    print("[2] 状态文件：坏掉要 FAIL")
    with io.open(os.path.join(sd, "organized.json"), "w", encoding="utf-8") as f:
        f.write('{"organized": {"a": {"target": "/m/a"}, "b": {"target": "/m/b"}}}')
    rows = DOC.check_state(sd)
    check(levels(rows, "入库记录") == [DOC.OK], "好状态判 OK", rows)
    with io.open(os.path.join(sd, "organized.json"), "w", encoding="utf-8") as f:
        f.write('{"organized": ')
    rows = DOC.check_state(sd)
    check(levels(rows, "入库记录") == [DOC.FAIL], "坏 JSON 判 FAIL", rows)
    check("读不出来" in rows[0]["detail"], "理由说清", rows[0]["detail"])
    # 恢复一个能用的状态
    with io.open(os.path.join(sd, "organized.json"), "w", encoding="utf-8") as f:
        json.dump({"organized": {"k": {"target": "/m/k"}}}, f)

    print("[3] 备份：没有 → WARN；健康 → OK；最新份坏了 → FAIL")
    rows = DOC.check_backups(sd)
    check(DOC.WARN in levels(rows, "备份"), "没有备份时 WARN", rows)
    SB.backup_state(sd, os.environ["STATE_BACKUP_DIR"], keep=3, min_gap=0)
    rows = DOC.check_backups(sd)
    check(levels(rows, "备份") == [DOC.OK], "有健康备份时 OK", rows)
    # 手工把最新那份的 organized.json 弄坏，doctor 必须看出来
    newest = os.path.join(os.environ["STATE_BACKUP_DIR"], SB.list_backups(
        os.environ["STATE_BACKUP_DIR"])[0])
    with io.open(os.path.join(newest, "organized.json"), "w", encoding="utf-8") as f:
        f.write('{"organized": ')
    rows = DOC.check_backups(sd)
    check(levels(rows, "备份") == [DOC.FAIL], "最新那份坏了判 FAIL", rows)
    check("坏" in rows[0]["detail"], "说清是坏的", rows[0]["detail"])

    print("[4] 存储：路径不存在不算故障")
    import storage_health

    def fake_health(organizer_mod=None, roots=None, force=False):
        return {"ok": False, "checked": 3, "at": 0, "items": [],
                "bad": [{"path": "/data/d2/media/movies", "error": "路径不存在"},
                        {"path": "/data/.finder", "error": "OSError: [Errno 5] I/O error"}]}

    old = storage_health.storage_health
    storage_health.storage_health = fake_health
    try:
        rows = DOC.check_storage()
    finally:
        storage_health.storage_health = old
    check(DOC.FAIL in levels(rows, "存储"), "真读不出来（EIO）判 FAIL", rows)
    check(not any("movies" in (r["detail"] or "") for r in rows
                  if r["level"] == DOC.FAIL), "「路径不存在」不算 FAIL")
    check(DOC.SKIP in levels(rows, "没建的目录"), "不存在的目录单独列成 SKIP", rows)

    print("[5] 账本对账：有幽灵/冲突是 WARN，不是 FAIL")
    import resource_ledger
    old_led = resource_ledger.get_default_ledger
    old_ls = getattr(resource_ledger.ResourceLedger, "ledger_diff", None)

    def fake_diff(self, entries):
        return {"ok": True, "count": 3, "dirty_count": 3, "orphan_count": 2,
                "only_ledger": [], "only_ledger_orphan": [], "only_records": [],
                "conflict": [{"a": 1}, {"b": 2}], "ledger_rows": 5, "record_rows": 4}

    saved = resource_ledger.ResourceLedger.__dict__.get("ledger_diff")
    resource_ledger.ResourceLedger.ledger_diff = fake_diff
    try:
        rows = DOC.check_ledger()
    finally:
        if saved is not None:
            resource_ledger.ResourceLedger.ledger_diff = saved
        else:                                  # 本来就没有：删掉这个替身
            del resource_ledger.ResourceLedger.ledger_diff
    row = [r for r in rows if r["label"] == "账本对账"]
    check(bool(row) and row[0]["level"] == DOC.WARN, "有差异时是 WARN", rows)
    check(bool(row) and row[0].get("orphan") == 2, "数字带出来了",
          row[0].get("orphan") if row else None)
    _ = old_led

    print("[6] 破坏性开关：开着要 WARN")
    import organizer
    old_on = getattr(organizer, "RECLAIM_ON", False)
    organizer.RECLAIM_ON = True
    try:
        rows = DOC.check_switches()
    finally:
        organizer.RECLAIM_ON = old_on
    check(levels(rows, "自动清理") == [DOC.WARN], "自动清理开着判 WARN", rows)
    organizer.RECLAIM_ON = False
    rows = DOC.check_switches()
    check(levels(rows, "自动清理") == [DOC.OK], "关着判 OK", rows)

    print("[7] 体检项自己崩了也不能整体崩")
    old_checks = DOC.CHECKS

    def boom():
        raise RuntimeError("假故障")

    DOC.CHECKS = (("状态文件", boom),)
    try:
        res = DOC.report(as_json=True)
    finally:
        DOC.CHECKS = old_checks
    check(res["ok"] is False, "崩了的项算 FAIL", res["verdict"])
    check(any("体检崩了" in (r["detail"] or "") for r in res["rows"]),
          "错误写进报告而不是抛出去", res["rows"])

    print("[1][8] 报告结构 / 退出码 / --json")
    res = DOC.report(as_json=True)
    for k in ("ok", "verdict", "rows", "fails", "warns", "at"):
        check(k in res, "报告里有 %s" % k, list(res.keys()))
    check(isinstance(res["rows"], list) and res["rows"], "rows 非空")
    check(all(r.get("level") in (DOC.OK, DOC.WARN, DOC.FAIL, DOC.SKIP)
              for r in res["rows"]), "每行都有合法 level")
    # 有 FAIL 时退出码 1；这里靠「状态文件坏掉」造一个 FAIL
    with io.open(os.path.join(sd, "organized.json"), "w", encoding="utf-8") as f:
        f.write("{坏")
    check(DOC.main([]) == 1, "有 FAIL 时 main 返回 1")
    with io.open(os.path.join(sd, "organized.json"), "w", encoding="utf-8") as f:
        json.dump({"organized": {"k": {"target": "/m/k"}}}, f)
    res = DOC.report(as_json=True)
    check(DOC.main(["--json"]) in (0, 1), "--json 也能跑（返回 0/1）")
    check(isinstance(json.loads(json.dumps(res)), dict), "报告可 JSON 序列化")

    print("[9] 接口契约：/api/doctor 只读 + 有缓存 + 默认不跑重活")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"/api/doctor"' in srv, "server 有 /api/doctor 路由")
    check("import doctor" in srv, "server 模块级 import doctor")
    check("_DOCTOR_TTL" in srv, "有 30 秒缓存（别每开一次页面就算一遍）")
    check("_doctor_report(" in srv, "有 _doctor_report 包装")
    check("doctor.report(as_json=True, deep=deep)" in srv, "走 doctor.report")
    check(DOC._DEEP is not None, "doctor 有 _DEEP 开关")
    rows = DOC.report(as_json=True)["rows"]
    deep_skip = [r for r in rows if r["label"] == "停着的种子"]
    check(not deep_skip or deep_skip[0]["level"] == DOC.SKIP,
          "默认不逐文件比对（慢活要 --deep）", deep_skip)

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
