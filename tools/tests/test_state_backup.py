#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态文件跨盘备份（迭代 B6）。

起因：2026-11-26 H: 盘读取故障时 `organized.json` 一度读不出来，而当时它唯一的副本
就在同一块坏盘上 —— 等于没有备份。

本测试钉住：
  [1] 备份成一个带时间戳的子目录，四个关键文件都进去
  [2] `resources.db` 用 sqlite backup API 拷，拷出来的库能打开、行数对得上
  [3] `min_gap` 限流：刚备过就跳过（避免每次开机都堆一份）
  [4] `keep` 只保留最近 N 份，老的删掉
  [5] 源目录不存在 / 文件缺失：返回错误或跳过，不抛异常
  [6] 状态目录读不了（模拟坏盘）：返回 ok=False + error，不炸
  [7] 服务端契约：main 里起了 state-backup 线程，默认目标是另一块盘

跑法：python tools/tests/test_state_backup.py
"""

import io
import os
import sqlite3
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_backup_")
os.environ.update({"STATE_DIR": os.path.join(TMP, "state"), "FINDER_WARM": "0"})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import state_backup as sb       # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def seed_state():
    sd = os.environ["STATE_DIR"]
    with io.open(os.path.join(sd, "organized.json"), "w", encoding="utf-8") as f:
        f.write('{"organized": {"k": {"hash": "abc"}}}')
    with io.open(os.path.join(sd, "user_cats.json"), "w", encoding="utf-8") as f:
        f.write('["韩剧"]')
    with io.open(os.path.join(sd, "records_bye.jsonl"), "w", encoding="utf-8") as f:
        f.write('{"bye": 1}\n')
    conn = sqlite3.connect(os.path.join(sd, "resources.db"))
    conn.execute("CREATE TABLE resources (resource_id TEXT PRIMARY KEY, name TEXT)")
    for i in range(5):
        conn.execute("INSERT INTO resources VALUES (?, ?)", ("r%d" % i, "名%d" % i))
    conn.commit()
    conn.close()
    return sd


def main():
    sd = seed_state()
    dest = os.path.join(TMP, "backup")

    print("[1] 备份目录与文件齐全")
    out = sb.backup_state(sd, dest_dir=dest, keep=5)
    check(out.get("ok"), "备份返回 ok", out)
    check(os.path.isdir(out["dir"]), "建了带时间戳的子目录", out.get("dir"))
    names = sorted(f["name"] for f in out["files"])
    check(names == ["organized.json", "records_bye.jsonl", "resources.db", "user_cats.json"],
          "四个文件都在", names)

    print()
    print("[2] 数据库副本能打开、行数对得上")
    dbf = os.path.join(out["dir"], "resources.db")
    conn = sqlite3.connect(dbf)
    n = conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
    conn.close()
    check(n == 5, "拷贝出来的库有 5 行", n)
    with io.open(os.path.join(out["dir"], "organized.json"), encoding="utf-8") as f:
        check("organized" in f.read(), "json 内容完整")

    print()
    print("[3] min_gap 限流")
    out2 = sb.backup_state(sd, dest_dir=dest, keep=5, min_gap=3600)
    check(out2.get("skipped"), "刚备过就跳过", out2)
    check(out2.get("dir") == out["dir"], "跳过时指向最近那份")
    out3 = sb.backup_state(sd, dest_dir=dest, keep=5, min_gap=0,
                           now=time.time() + 7200)
    check(out3.get("ok") and not out3.get("skipped"), "过了限流窗口就再备一份", out3)

    print()
    print("[4] keep 只留最近 N 份")
    for i in range(4):
        sb.backup_state(sd, dest_dir=dest, keep=3, min_gap=0, now=time.time() + 100 * (i + 1))
    left = sb.list_backups(dest)
    check(len(left) == 3, "只剩 3 份", left)
    check(left == sorted(left, reverse=True), "按时间倒序")

    print()
    print("[5] 源缺失 / 目录不存在")
    os.remove(os.path.join(sd, "user_cats.json"))
    out5 = sb.backup_state(sd, dest_dir=dest, keep=5, min_gap=0)
    check(out5.get("ok"), "少一个文件仍算成功", out5)
    check(any("user_cats.json" in str(x) for x in out5.get("skipped_files") or []),
          "缺的文件记在跳过里", out5.get("skipped_files"))
    bad = sb.backup_state(os.path.join(TMP, "nope"), dest_dir=dest)
    check(not bad.get("ok") and "不存在" in str(bad.get("error")),
          "状态目录不存在 → 明确报错", bad)

    print()
    print("[6] 目标目录建不出来 → 明确报错，不抛")
    blocker = os.path.join(TMP, "blocker")
    with io.open(blocker, "w", encoding="utf-8") as f:
        f.write("x")          # 同名文件占位，makedirs 会失败
    out6 = sb.backup_state(sd, dest_dir=os.path.join(blocker, "sub"))
    check(not out6.get("ok") and out6.get("error"), "目标不可用 → ok=False + error", out6)

    print()
    print("[7] 服务端契约")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check("state_backup.backup_state(" in srv, "main 里调了 backup_state")
    check('name="state-backup"' in srv, "线程名叫 state-backup")
    check("6 * 3600" in srv, "每 6 小时一次")
    src = io.open(os.path.join(TOOLS, "state_backup.py"), encoding="utf-8").read()
    check('DEFAULT_DEST = "/data/d2/.finder-backup"' in src,
          "默认备份到另一块盘（/data/d2 = I:）")
    check("sconn.backup(dconn)" in src, "数据库用 backup API 拷一致快照")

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
