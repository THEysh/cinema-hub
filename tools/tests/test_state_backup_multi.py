#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态备份的「多重目标 + 不许备份坏状态」测试。

起因（2026-11-26）：H: 和 I: 两块 USB 盘同时变 RAW，而备份目标 `STATE_BACKUP_DIR`
默认就是 `/data/d2`（= I: 盘）—— 只备在「另一块 USB 盘」上，一次线/坞/供电故障就全丢。
另外那天 `organized.json` 一度读不出来、还被空状态覆盖过，备份线程若照抄，就会用空
快照把前面几份好的备份挤出轮转窗口。

钉住：
  [1] 两个目标都写；`STATE_BACKUP_DIR2` 生效；逗号分隔也能解析
  [2] 一个目标坏掉不影响另一个（ok 仍为 True，targets 里能看到失败原因）
  [3] organized.json 是空对象 / 0 条记录 / 读不出来 → 这一轮整体放弃，且**不清理**旧备份
  [4] 全新安装（没有 organized.json）不算可疑，照常备份
  [5] 正常状态照旧：发时间戳目录、keep 轮转、min_gap 限流
  [6] 服务端把两个目标都传下去（静态契约）
"""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import state_backup as SB          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def make_state(root, entries=2, break_json=None):
    os.makedirs(root, exist_ok=True)
    if break_json is None:
        data = {"organized": {"k%d" % i: {"target": "/media/x%d" % i}
                              for i in range(entries)}}
        with open(os.path.join(root, "organized.json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh)
    elif break_json == "empty":
        open(os.path.join(root, "organized.json"), "w").close()
    elif break_json == "garbage":
        with open(os.path.join(root, "organized.json"), "wb") as fh:
            fh.write(b"\x00\xff{{{not json")
    elif break_json == "none":
        pass
    with open(os.path.join(root, "user_cats.json"), "w", encoding="utf-8") as fh:
        json.dump({"cats": []}, fh)
    db = os.path.join(root, "resources.db")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE IF NOT EXISTS t (a)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()
    return root


def main():
    tmp = tempfile.mkdtemp(prefix="sbx_")
    old_env = {k: os.environ.get(k) for k in ("STATE_BACKUP_DIR", "STATE_BACKUP_DIR2")}
    try:
        print("[1] 两个目标都写")
        st = make_state(os.path.join(tmp, "state"))
        d1, d2 = os.path.join(tmp, "d1"), os.path.join(tmp, "d2")
        r = SB.backup_state(st, "%s,%s" % (d1, d2), keep=3)
        check(r["ok"], "两个目标都成功时 ok=True", r)
        check(len(r["targets"]) == 2, "targets 里两条", r.get("targets"))
        check(os.path.isdir(d1) and os.listdir(d1), "目标 1 有备份目录")
        check(os.path.isdir(d2) and os.listdir(d2), "目标 2 有备份目录")
        one = os.path.join(d1, os.listdir(d1)[0])
        check(os.path.exists(os.path.join(one, "organized.json")), "organized.json 备了")
        check(os.path.exists(os.path.join(one, "resources.db")), "账本库备了")

        print("[1b] 环境变量 STATE_BACKUP_DIR / _DIR2 生效")
        os.environ["STATE_BACKUP_DIR"] = os.path.join(tmp, "e1")
        os.environ["STATE_BACKUP_DIR2"] = os.path.join(tmp, "e2")
        r = SB.backup_state(st, "", keep=2)
        check(r["ok"] and len(r["targets"]) == 2, "环境变量两个目标都写了", r.get("targets"))
        check(SB.targets_of("") == [os.environ["STATE_BACKUP_DIR"],
                                    os.environ["STATE_BACKUP_DIR2"]], "targets_of 顺序")
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

        print("[2] 一个目标坏掉不影响另一个")
        bad = os.path.join(tmp, "blocked")
        os.makedirs(bad, exist_ok=True)
        with open(os.path.join(bad, "我其实是个文件"), "w") as fh:
            fh.write("x")
        r = SB.backup_state(st, "%s,%s" % (bad, os.path.join(tmp, "d3")), keep=3)
        # bad 只是「里面有文件」，仍然可写；用不可建目录的路径模拟失败
        # 用一个不存在的盘符保证「建不出来」（MSYS 下 /dev/null 还是能过）
        r2 = SB.backup_state(st, "Z:/__no_such_drive__/x,%s" % os.path.join(tmp, "d4"),
                             keep=3)
        check(r2["ok"], "一个目标失败、另一个成功 → ok=True", r2)
        marks = [t.get("ok") for t in r2["targets"]]
        check(False in marks and True in marks, "targets 里能看到一好一坏", marks)

        print("[3] 坏状态不许写进备份")
        for mode, why in (("empty", "空文件"), ("garbage", "解析失败")):
            st_bad = make_state(os.path.join(tmp, "state_" + mode), break_json=mode)
            dest = os.path.join(tmp, "keep_" + mode)
            os.makedirs(os.path.join(dest, "20200101-000000"), exist_ok=True)
            with open(os.path.join(dest, "20200101-000000", "organized.json"), "w") as fh:
                json.dump({"organized": {"old": {}}}, fh)
            r = SB.backup_state(st_bad, dest, keep=1)
            check(not r["ok"] and r.get("suspect"), "%s → 整体放弃" % mode, r)
            check(os.path.isdir(os.path.join(dest, "20200101-000000")),
                  "%s → 旧备份没被清理掉" % mode)
            check(len(os.listdir(dest)) == 1, "%s → 没有产生新目录" % mode,
                  os.listdir(dest))
        st_zero = os.path.join(tmp, "state_zero")
        os.makedirs(st_zero, exist_ok=True)
        with open(os.path.join(st_zero, "organized.json"), "w", encoding="utf-8") as fh:
            json.dump({"organized": {}}, fh)
        r = SB.backup_state(st_zero, os.path.join(tmp, "d5"))
        check(not r["ok"] and "一条记录都没有" in (r.get("error") or ""),
              "0 条记录 → 视为不可信", r.get("error"))

        print("[4] 全新安装（没有 organized.json）不算可疑")
        st_new = os.path.join(tmp, "state_new")
        os.makedirs(st_new, exist_ok=True)
        r = SB.backup_state(st_new, os.path.join(tmp, "d6"), keep=2)
        check(SB.state_suspect(st_new) == "", "state_suspect 放行")

        print("[5] 正常路径：时间戳目录 / keep 轮转 / min_gap")
        st = make_state(os.path.join(tmp, "state2"))
        dest = os.path.join(tmp, "rot")
        for i in range(4):
            t = time.time() + i * 100
            SB.backup_state(st, dest, keep=2, now=t)
            time.sleep(0.01)
        check(len(os.listdir(dest)) <= 2, "keep=2 只留两份", os.listdir(dest))
        r = SB.backup_state(st, dest, keep=2, min_gap=3600)
        check(r.get("skipped") is True, "min_gap 内跳过", r)

        print("[6] 服务端契约")
        srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
        check("state_backup.backup_state(" in srv, "main 里调了 backup_state")
        check('targets_of(' in open(os.path.join(TOOLS, "state_backup.py"),
                                    encoding="utf-8").read(),
              "多目标解析在 state_backup 里")

        print("[7] 部署契约：备份必须落到另一块物理盘")
        root = os.path.dirname(TOOLS)
        comp = open(os.path.join(root, "docker-compose.yml"), encoding="utf-8").read()
        check("STATE_BACKUP_HOST" in comp,
              "compose 里用 STATE_BACKUP_HOST 挂第二块盘")
        check("target: /backup" in comp, "容器内挂成 /backup")
        check("STATE_BACKUP_DIR=${STATE_BACKUP_DIR" in comp
              or "STATE_BACKUP_DIR=" in comp, "compose 把 STATE_BACKUP_DIR 传进容器")
        env_ex = ""
        envp = os.path.join(root, ".env.example")
        if os.path.exists(envp):
            env_ex = open(envp, encoding="utf-8").read()
        check("STATE_BACKUP_HOST" in env_ex or "STATE_BACKUP_HOST" in comp,
              ".env 说明里有 STATE_BACKUP_HOST（或多目标说明）")
        check("STATE_BACKUP_DIR:-/backup" in comp
              or "STATE_BACKUP_DIR=/backup" in comp,
              "第一目标默认是 /backup（另一块盘），不是数据盘上的目录")

        print()
        if FAILED:
            print("失败 %d 项：" % len(FAILED))
            for m in FAILED:
                print("  - " + m)
            return 1
        print("OK %d 项全部通过" % len(PASSED))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
