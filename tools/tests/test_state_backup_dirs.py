#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""备份要包含「种子仓库」（`seedbank`）这类小目录。

起因（2026-11-27）：双盘事故后 `organized.json` 与 `resources.db` 都有备份可捞，
可 **`.finder/seedbank` 没在备份里** —— 那是 qB 数据丢了以后「重新加种」的唯一办法，
3.7 MB / 58 个 .torrent。这类东西成本几乎为零，丢了却要重新去站上找一遍。

钉住：
  [1] `seedbank/`（含子目录）整棵拷进备份，文件数、字节数都对
  [2] `torrents/` 同样
  [3] 某个目录不存在 → 记进 `skipped_files`，但整体仍 ok（旧安装没有这目录）
  [4] `dirs=` 可覆盖默认要备哪些目录；传空列表就一个都不备
  [5] 轮转（keep）照旧
  [6] 体检能看到 `seedbank/` 及其文件数
  [7] 装回去时目录是**合并**：目标里比备份新的文件不许被删
  [8] 装回去的 dry-run 不建任何目录
  [9] 默认文件清单包含 brush.json / trash_roots.json
  [10] 状态可疑时，目录也不会被「空状态」顶掉旧备份

跑法：python tools/tests/test_state_backup_dirs.py
"""

import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import state_backup as SB          # noqa: E402
import state_restore as SR         # noqa: E402

PASSED, FAILED = [], []
BASE = tempfile.mkdtemp(prefix="mpj_bkd_")


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def make_state(root, entries=2, seedbank=3, nested=True):
    os.makedirs(root, exist_ok=True)
    with io.open(os.path.join(root, "organized.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"organized": {"k%d" % i: {"target": "/m/%d" % i}
                                          for i in range(entries)}}))
    with io.open(os.path.join(root, "user_cats.json"), "w", encoding="utf-8") as f:
        f.write('{"cats": []}')
    with io.open(os.path.join(root, "brush.json"), "w", encoding="utf-8") as f:
        f.write('{"config": {"enabled": false}}')
    with io.open(os.path.join(root, "trash_roots.json"), "w", encoding="utf-8") as f:
        f.write('{"roots": ["/data/.trash"]}')
    sb = os.path.join(root, "seedbank")
    os.makedirs(sb, exist_ok=True)
    for i in range(seedbank):
        with io.open(os.path.join(sb, "%040x.torrent" % i), "wb") as f:
            f.write(b"d4:infod" + b"\x00" * 200)
    if nested:
        sub = os.path.join(sb, "mteam")
        os.makedirs(sub, exist_ok=True)
        with io.open(os.path.join(sub, "deep.torrent"), "wb") as f:
            f.write(b"x" * 100)
    tr = os.path.join(root, "torrents")
    os.makedirs(tr, exist_ok=True)
    with io.open(os.path.join(tr, "1.torrent"), "wb") as f:
        f.write(b"y" * 50)
    return root


def count_files(root):
    return sum(len(fs) for _r, _d, fs in os.walk(root))


def main():
    print("[1][2] seedbank / torrents 整棵拷进备份")
    state = make_state(os.path.join(BASE, "state"), seedbank=3, nested=True)
    dest = os.path.join(BASE, "bk")
    res = SB.backup_state(state, dest, keep=5, min_gap=0, now=1000.0)
    check(res["ok"] is True, "备份成功", res.get("error"))
    bdir = res["dir"]
    sb_copy = os.path.join(bdir, "seedbank")
    check(os.path.isdir(sb_copy), "备份里有 seedbank/")
    check(count_files(sb_copy) == 4, "seedbank 4 个文件（3 + 子目录里 1）",
          count_files(sb_copy))
    check(os.path.isfile(os.path.join(sb_copy, "mteam", "deep.torrent")),
          "子目录结构保留")
    tr_copy = os.path.join(bdir, "torrents")
    check(os.path.isdir(tr_copy) and count_files(tr_copy) == 1, "torrents 也备了")
    entry = [f for f in res["files"] if f.get("dir") and f["name"] == "seedbank"]
    check(bool(entry) and entry[0]["files"] == 4, "清单里记了目录文件数", entry)

    print("[3] 目录不存在不算失败")
    state2 = make_state(os.path.join(BASE, "state2"), seedbank=1, nested=False)
    shutil.rmtree(os.path.join(state2, "torrents"))
    res2 = SB.backup_state(state2, os.path.join(BASE, "bk2"), now=2000.0)
    check(res2["ok"] is True, "缺 torrents 仍然 ok", res2.get("error"))
    check("torrents" in (res2.get("skipped_files") or []),
          "torrents 记进 skipped_files", res2.get("skipped_files"))

    print("[4] dirs= 可覆盖 / 传空列表就一个都不备")
    res3 = SB.backup_state(state, os.path.join(BASE, "bk3"), now=3000.0,
                           dirs=("seedbank",))
    check(not os.path.isdir(os.path.join(res3["dir"], "torrents")),
          "只备 seedbank 时不备 torrents")
    res4 = SB.backup_state(state, os.path.join(BASE, "bk4"), now=4000.0, dirs=())
    check(not os.path.isdir(os.path.join(res4["dir"], "seedbank")),
          "dirs=() 时一个目录都不备")

    print("[5] 轮转照旧")
    for k in range(4):
        SB.backup_state(state, dest, keep=2, min_gap=0, now=5000.0 + k)
    names = SB.list_backups(dest)
    check(len(names) == 2, "keep=2 只留两份", names)

    print("[6] 体检能看到 seedbank/ 及文件数")
    newest = SB.list_backups(dest)[0]
    info = SR.inspect_backup(os.path.join(dest, newest))
    check(info["ok"] is True, "带目录的备份判为健康", info["why"])
    row = [f for f in info["files"] if f.get("dir") and f["name"] == "seedbank/"]
    check(bool(row) and row[0]["files"] == 4, "体检报 seedbank/ 4 个文件", row)

    print("[7] 装回去是合并，不删目标里更新的文件")
    live = os.path.join(BASE, "live")
    os.makedirs(os.path.join(live, "seedbank"), exist_ok=True)
    with io.open(os.path.join(live, "seedbank", "only_in_live.torrent"), "wb") as f:
        f.write(b"z" * 10)
    res5 = SR.restore(os.path.join(dest, newest), live, dry_run=False)
    check(res5["ok"] is True, "装回成功", res5.get("error"))
    check(os.path.isfile(os.path.join(live, "seedbank", "only_in_live.torrent")),
          "目标里独有的文件没被删")
    check(os.path.isfile(os.path.join(live, "seedbank", "mteam", "deep.torrent")),
          "备份里的子目录文件也装回来了")
    check(count_files(os.path.join(live, "seedbank")) == 5, "合并后 5 个文件",
          count_files(os.path.join(live, "seedbank")))

    print("[8] dry-run 不建目录")
    live2 = os.path.join(BASE, "live2")
    res6 = SR.restore(os.path.join(dest, newest), live2, dry_run=True)
    check(res6["ok"] is True and res6["dry_run"], "演练 ok")
    check(not os.path.exists(live2), "演练没建目录")

    print("[9] 默认文件清单包含引擎配置与回收站根")
    check("brush.json" in SB.DEFAULT_FILES, "brush.json 在默认清单里")
    check("trash_roots.json" in SB.DEFAULT_FILES, "trash_roots.json 在默认清单里")
    check("seedbank" in SB.DEFAULT_DIRS, "seedbank 在默认目录清单里")

    print("[10] 状态可疑时不备份、也不清理旧备份")
    good = SB.backup_state(state, os.path.join(BASE, "bk5"), now=6000.0)
    check(good["ok"] is True, "先备一份好的")
    with io.open(os.path.join(state, "organized.json"), "w", encoding="utf-8") as f:
        f.write('{"organized": {}}')
    bad = SB.backup_state(state, os.path.join(BASE, "bk5"), keep=1, now=7000.0)
    check(bad.get("suspect") is True, "空状态被判可疑", bad)
    check(len(SB.list_backups(os.path.join(BASE, "bk5"))) == 1,
          "可疑状态没有挤掉旧备份",
          SB.list_backups(os.path.join(BASE, "bk5")))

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
