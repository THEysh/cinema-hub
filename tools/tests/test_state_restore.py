#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""备份能不能真装回去（`tools/state_restore.py`）。

起因：2026-11-26 双盘变 RAW 那天，`organized.json` 读不出来，我们是靠
`organized.json.bak-*` 手工挑了一份重建的 —— 全靠人肉判断「哪份能用」。
备份从来没演练过就等于没有备份，所以这一轮把「体检 + 装回去」做成工具，
并且把它钉在测试里：

  [1] 体检：文件齐全、能解析出记录数、库能查（`quick_check`）
  [2] 坏备份一律不可用：目录不存在 / 空 organized / JSON 坏掉 / 库坏了 / 空目录
  [3] 列备份：新的在前，带每份健康摘要
  [4] 挑「最新一份健康的」：最新的那份坏了要自动往前找
  [5] dry-run 一个字都不写（目标目录不产生/不改变任何文件）
  [6] 真装：文件到位，库真能用（行数一致），且**先另存现状**
  [7] 可以关掉另存（`keep_copy=False`）
  [8] 只装健康的；坏备份拒绝时不动目标目录
  [9] CLI：list / check / restore（不加 --yes 是演练）的退出码
  [10] 接口与界面契约：/api/state/backups 存在、有缓存、坏了会报警

跑法：python tools/tests/test_state_restore.py
"""

import io
import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import state_restore as SR         # noqa: E402

PASSED, FAILED = [], []
BASE = tempfile.mkdtemp(prefix="mpj_sr_")


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def make_db(path, rows=3):
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE resources (resource_id TEXT PRIMARY KEY, "
                     "name TEXT)")
        for i in range(rows):
            conn.execute("INSERT INTO resources VALUES (?,?)",
                         ("r%d" % i, "名字%d" % i))
        conn.commit()
    finally:
        conn.close()
    return path


def make_backup(root, stamp, entries=2, rows=3, break_json=False,
                break_db=False, empty=False):
    d = os.path.join(root, stamp)
    os.makedirs(d, exist_ok=True)
    if not empty:
        data = {"organized": {"k%d" % i: {"target": "/media/x%d" % i, "kind": "movie"}
                              for i in range(entries)}}
        raw = json.dumps(data, ensure_ascii=False)
        if break_json:
            raw = raw[:max(10, len(raw) // 2)]
        with io.open(os.path.join(d, "organized.json"), "w", encoding="utf-8") as f:
            f.write(raw)
        with io.open(os.path.join(d, "user_cats.json"), "w", encoding="utf-8") as f:
            f.write('{"cats": []}')
        dbp = make_db(os.path.join(d, "resources.db"), rows)
        if break_db:
            with open(dbp, "wb") as f:      # 前 200 字节写垃圾，页头就坏了
                f.write(b"\x00" * 200)
    return d


def main():
    print("[1] 体检一份好备份")
    root = os.path.join(BASE, "bk")
    good = make_backup(root, "20261126-120000", entries=3, rows=4)
    info = SR.inspect_backup(good)
    check(info["ok"] is True, "好备份判为可用", info["why"])
    check(info["records"] == 3, "organized.json 记录数对", info["records"])
    dbf = [f for f in info["files"] if f["name"] == "resources.db"][0]
    check(dbf.get("ok") is True and dbf.get("rows") == 4,
          "库能查且 resources 行数对", dbf)

    print("[2] 坏备份一律不可用")
    check(SR.inspect_backup(os.path.join(BASE, "不存在"))["ok"] is False,
          "目录不存在 → 不可用")
    badj = make_backup(root, "20261126-130000", break_json=True)
    ib = SR.inspect_backup(badj)
    check(ib["ok"] is False, "JSON 坏的备份 → 不可用", ib["why"])
    check("解析失败" in ib["why"], "理由说清是解析失败", ib["why"])
    badd = make_backup(root, "20261126-140000", break_db=True)
    idd = SR.inspect_backup(badd)
    check(idd["ok"] is False, "库坏了的备份 → 不可用", idd["why"])
    empty = make_backup(root, "20261126-150000", empty=True)
    check(SR.inspect_backup(empty)["ok"] is False, "空目录 → 不可用")

    print("[3] 列备份：新的在前 + 带健康摘要")
    rows = SR.list_candidates(root)
    names = [r["name"] for r in rows]
    check(names == sorted(names, reverse=True), "新的在前", names)
    check(len(rows) == 4, "四份都列出来了", len(rows))
    check([r["ok"] for r in rows].count(True) == 1, "只有一份是健康的",
          [r["ok"] for r in rows])

    print("[4] 挑最新一份健康的")
    check(SR.pick_latest_good(root) == good, "跳过坏的最新份、往前找到好的",
          SR.pick_latest_good(root))

    print("[5] dry-run 一个字都不写")
    live = os.path.join(BASE, "live")
    os.makedirs(live, exist_ok=True)
    before = sorted(os.listdir(live))
    res = SR.restore(good, live, dry_run=True)
    check(res["ok"] is True and res["dry_run"] is True, "演练返回 ok+dry_run", res)
    check(sorted(os.listdir(live)) == before, "目标目录没被动过",
          sorted(os.listdir(live)))
    check(len(res["files"]) == 3, "计划里说了要装 3 个文件", res["files"])

    print("[6] 真装：文件到位、库能用、先另存现状")
    with io.open(os.path.join(live, "organized.json"), "w", encoding="utf-8") as f:
        f.write('{"organized": {"old": {"target": "/media/old"}}}')
    res = SR.restore(good, live, dry_run=False)
    check(res["ok"] is True, "装回成功", res.get("error"))
    check(len(res["restored"]) == 3, "装了 3 个文件", res["restored"])
    data = json.loads(io.open(os.path.join(live, "organized.json"),
                              encoding="utf-8").read())
    check(len(data["organized"]) == 3, "装回来的记录是备份里那 3 条",
          len(data["organized"]))
    conn = sqlite3.connect(os.path.join(live, "resources.db"))
    try:
        n = conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
    finally:
        conn.close()
    check(n == 4, "装回来的库有 4 行", n)
    check(bool(res["safety"]) and os.path.isdir(res["safety"]),
          "现状另存在 <state_dir>.pre-restore-*", res["safety"])
    old = json.loads(io.open(os.path.join(res["safety"], "organized.json"),
                             encoding="utf-8").read())
    check("old" in old["organized"], "另存的那份确实是装之前的现状", old)

    print("[7] 可以关掉另存")
    live2 = os.path.join(BASE, "live2")
    os.makedirs(live2, exist_ok=True)
    res = SR.restore(good, live2, dry_run=False, keep_copy=False)
    check(res["ok"] is True and not res.get("safety"),
          "keep_copy=False 时不另存", res.get("safety"))

    print("[8] 坏备份拒绝且不动目标目录")
    live3 = os.path.join(BASE, "live3")
    os.makedirs(live3, exist_ok=True)
    with io.open(os.path.join(live3, "organized.json"), "w", encoding="utf-8") as f:
        f.write('{"organized": {"keep": {}}}')
    res = SR.restore(badj, live3, dry_run=False)
    check(res["ok"] is False, "坏备份被拒绝", res)
    kept = io.open(os.path.join(live3, "organized.json"), encoding="utf-8").read()
    check("keep" in kept, "目标目录原样保留", kept[:40])

    print("[9] CLI 退出码")
    check(SR.main(["list", "--dest", root]) == 0, "list 成功返回 0")
    check(SR.main(["check", good]) == 0, "check 好备份返回 0")
    check(SR.main(["check", badj]) == 1, "check 坏备份返回 1")
    check(SR.main(["restore", good, "--to", os.path.join(BASE, "cli_dry")]) == 0,
          "restore 不加 --yes 是演练，返回 0")
    check(not os.path.exists(os.path.join(BASE, "cli_dry")), "演练确实没建目录")
    check(SR.main(["restore", badj, "--to", os.path.join(BASE, "cli_bad"),
                   "--yes"]) == 1, "restore 坏备份返回 1")
    check(SR.main(["什么"]) == 2, "不认识的命令返回 2")

    print("[10] 接口与界面契约（备份坏了要显眼）")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"/api/state/backups"' in srv, "server 有 /api/state/backups 路由")
    check("import state_backup" in srv, "server 模块级 import state_backup")
    check("_state_backup_status(" in srv, "有 _state_backup_status 实现")
    check("state_restore.list_candidates" in srv, "体检走 state_restore.list_candidates")
    check("_STATE_BK_TTL" in srv, "结果有缓存（别变成新的全盘扫描）")
    html = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("/api/state/backups" in html, "前端会问备份体检")
    check("resBackupPoll" in html, "有 resBackupPoll")
    check("备份不可用" in html, "最新那份坏了会红字报警")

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
