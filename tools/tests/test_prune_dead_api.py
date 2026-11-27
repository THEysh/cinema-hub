#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「摘空账」`organizer.prune_dead_files()` 与 `POST /api/library/prune-dead`。

起因（2026-11-27 双盘变 RAW 事故）：一条记录（`2026年6月精品国产视频合集1`，
3549 个文件条目）里有 272 个文件库侧下载侧都没了 —— 留着是噪声（每轮对账
都要重算一遍），整条删又连活文件一起变孤儿。产品原先只有函数、没有入口，
只能在容器里手敲 python，所以事故恢复时是手工跑的。

本测试钉住：
  [1] dry_run 只报数、不动记录
  [2] 真跑：只摘「两边都没了」的条目，活文件与「源还在（可回收）」的一个不动
  [3] 整条都是空账 → 拒绝（那该走删除，不能把记录摘空）
  [4] 没有空账 → 不写盘
  [5] 服务端契约：路由存在、默认 dry_run、支持 async、能批量 srcs
  [6] 前端不塞按钮（用户 2026-11-26 定过「先不做按钮」，入口留脚本/接口）

跑法：python tools/tests/test_prune_dead_api.py
"""

import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_prd_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "FINDER_DISKS": os.path.join(BASE, "d1")})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as O       # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def mkfile(path, n=100):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "wb") as f:
        f.write(b"x" * n)
    return path


def setup(recs):
    O._state = {"organized": dict(recs), "jf_ts": 0, "ignored": set(),
                "bad_files": {}}
    O.lib_drop()
    # `find_key()` 只在「盘根之下」的路径里认记录；临时目录不在 /data 下，
    # 这里换成「键存在就返回它」——本测试考的是摘空账的边界，不是键解析。
    O.find_key = lambda s: (str(s).strip() in O._state["organized"]
                            and str(s).strip()) or None
    O._snap_refresh()          # 读侧走 _SNAP，摘空账第一步就在它上面找记录


def main():
    dl = os.path.join(BASE, "downloads", "Pack")
    lib = os.path.join(BASE, "media", "adult", "Pack")
    os.makedirs(lib, exist_ok=True)

    alive = mkfile(os.path.join(lib, "活的.mkv"), 200)          # 库内还在
    mkfile(os.path.join(dl, "可回收.mkv"), 300)                  # 库内没了、源还在
    # 第三个：「两边都没了」的空账（路径都不创建）

    rec = {
        "hash": "h" * 40, "kind": "adult", "category": "adult/movies",
        "target": lib, "dest": lib, "src": "Pack",
        "files": [
            {"from": "活的.mkv", "to": alive, "size": 200, "state": "ok"},
            {"from": "可回收.mkv",
             "to": os.path.join(lib, "可回收.mkv"), "size": 300, "state": "ok"},
            {"from": "空的.mkv", "to": os.path.join(lib, "空的.mkv"),
             "size": 400, "state": "ok"},
        ],
    }
    setup({dl: rec})

    print("[1] dry_run 只报数、一个字节都不改")
    r = O.prune_dead_files(dl, dry_run=True)
    check(r.get("ok") is True, "返回 ok", r)
    check(r.get("dry_run") is True, "标了 dry_run", r)
    check(r.get("pruned") == 1, "说能摘 1 条", r)
    check(len(O._state["organized"][dl]["files"]) == 3, "记录没被改", None)

    print()
    print("[2] 真跑：只摘空账，活文件与可回收的留着")
    r2 = O.prune_dead_files(dl, dry_run=False)
    check(r2.get("ok") is True and r2.get("pruned") == 1, "摘掉 1 条", r2)
    left = O._state["organized"][dl]["files"]
    check(len(left) == 2, "剩下 2 条", len(left))
    names = sorted(f["from"] for f in left)
    check(names == ["可回收.mkv", "活的.mkv"], "留的是活文件与可回收", names)
    check(os.path.exists(alive), "活文件本身没被动过")

    print()
    print("[3] 再摘一次：没空账了，不写盘")
    before = json.dumps(O._state["organized"], sort_keys=True, ensure_ascii=False)
    r3 = O.prune_dead_files(dl, dry_run=False)
    after = json.dumps(O._state["organized"], sort_keys=True, ensure_ascii=False)
    check(r3.get("pruned") == 0, "0 条可摘", r3)
    check(before == after, "记录一字未变")

    print()
    print("[4] 整条都是空账 → 拒绝（该走删除）")
    lib2 = os.path.join(BASE, "media", "adult", "Pack2")
    os.makedirs(lib2, exist_ok=True)
    rec2 = {
        "hash": "g" * 40, "kind": "adult", "category": "adult/movies",
        "target": lib2, "dest": lib2, "src": "Pack2",
        "files": [
            {"from": "a.mkv", "to": os.path.join(lib2, "a.mkv"), "size": 1},
            {"from": "b.mkv", "to": os.path.join(lib2, "b.mkv"), "size": 1},
        ],
    }
    dl2 = os.path.join(BASE, "downloads", "Pack2")
    setup2 = dict(O._state["organized"])
    setup2[dl2] = rec2
    O._state["organized"] = setup2
    O.lib_drop()
    r4 = O.prune_dead_files(dl2, dry_run=False)
    check(r4.get("ok") is False, "拒绝执行", r4)
    check(len(O._state["organized"][dl2]["files"]) == 2, "记录完整保留")

    print()
    print("[5] 服务端契约")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"/api/library/prune-dead"' in srv, "有 /api/library/prune-dead 路由")
    body = srv.split('"/api/library/prune-dead"', 1)[1].split('"/api/delete"', 1)[0]
    check("dry_run" in body and "True if dry is None" in body,
          "默认 dry_run（不给参数就不动手）")
    check('payload.get("async")' in body, "支持 async")
    check('pay.get("srcs")' in body, "支持批量 srcs")
    check("prune_dead_files" in body, "调的是 organizer.prune_dead_files")
    check("dry_run=dry" in body, "把 dry 透传下去")
    org = io.open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check("def prune_dead_files(src, dry_run=False)" in org,
          "organizer 那边接 dry_run")

    print()
    print("[6] 前端不塞按钮（用户定过「先不做按钮」）")
    html = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("prune-dead" not in html, "前端没有调这个接口")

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
