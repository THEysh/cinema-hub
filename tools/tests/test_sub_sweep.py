# -*- coding: utf-8 -*-
"""字幕缓存清理不许删「正在播的这一集」（长期测试第 47 轮）。

2026-11-21 实测：`sweep_subs()` 只按 mtime 判过期，而**整片缓存**
（`h16-idx-sN.vtt`，后台补全或老布局留下的）和已经解完的 **PGS 解帧目录**
（`h16-idx-sN-cK.d`）的 mtime 都是「第一次生成」那个时刻。片子正播着、恰好跨过
整点清理，这些就会被一起删掉 —— 之后每一段都要重新抽（单线程，1.5 秒起），
表现是「字幕突然空了、几秒后才回来」，PGS 还要走 202 轮询。

修法：`sweep_subs(active=...)` 收「正在播的 `(hash, idx)`」，这些集的缓存一律不动；
`Follower` 每个小时那次清理传入 `list(SESSIONS.keys())`。

跑法：python tools/tests/test_sub_sweep.py
"""

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import streamerlib.subs as subs          # noqa: E402
import streamerlib.core as core          # noqa: E402

ok = 0
bad = 0


def check(cond, msg):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s" % msg)


TMP = tempfile.mkdtemp(prefix="mpj_subsweep_")
subs.SUBDIR = TMP
core.SUBDIR = TMP
H = "c" * 40
OLD = time.time() - 20 * 86400        # 超过默认 14 天
NEW = time.time() - 3600


def mk(name, age=OLD, body=b"WEBVTT\n\n" + b"x" * 64):
    p = os.path.join(TMP, name)
    with open(p, "wb") as fh:
        fh.write(body)
    os.utime(p, (age, age))
    return p


def mkdir(name, age=OLD):
    d = os.path.join(TMP, name)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "p00001.png")
    with open(p, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + b"y" * 32)
    os.utime(d, (age, age))
    return d


def main():
    pre = "%s-1-" % H[:16]
    playing_whole = mk(pre + "s0.vtt")
    playing_seg = mk(pre + "s0-c3.vtt")
    playing_dir = mkdir(pre + "s0-c3.d")
    other_old = mk("%s-9-s0.vtt" % H[:16])
    other_dir = mkdir("%s-9-s0-c7.d" % H[:16])
    neighbour = mk("%s-11-s0.vtt" % H[:16])      # idx=11 不能被 idx=1 的规则保护
    fresh = mk(pre + "s0-c8.vtt", age=NEW)
    playable = mk("playable.json", body=b"{}")

    # ---- [1] 正在播的那一集：整片 / 分段 / 解帧目录都不许删
    core.sweep_subs(active=[(H, 1)])
    check(os.path.exists(playing_whole), "[1] 正在播的整片缓存保留")
    check(os.path.exists(playing_seg), "[1] 正在播的分段缓存保留")
    check(os.path.isdir(playing_dir), "[1] 正在播的 PGS 解帧目录保留")

    # ---- [2] 没在看的旧缓存照旧清掉
    check(not os.path.exists(other_old), "[2] 没在看的旧整片缓存被清掉")
    check(not os.path.isdir(other_dir), "[2] 没在看的旧解帧目录被清掉")

    # ---- [3] 序号前缀不能串：idx=1 的保护不许波及 idx=11
    check(not os.path.exists(neighbour), "[3] idx=11 的旧缓存照常清（前缀没串）")

    # ---- [4] 新鲜的缓存不动（跟 active 无关）
    check(os.path.exists(fresh), "[4] 未过期的缓存不动")

    # ---- [5] playable.json 永远不动
    check(os.path.exists(playable), "[5] playable.json 不动")

    # ---- [6] 不传 active 时行为与旧版一致（老调用点/脚本不会突然不清理）
    again = mk("%s-5-s0.vtt" % H[:16])
    core.sweep_subs()
    check(not os.path.exists(again), "[6] 不传 active → 旧缓存照旧清理（向后兼容）")

    # ---- [7] 调用方真的把在播会话传进去了
    src = open(os.path.join(TOOLS, "streamerlib", "sources.py"), encoding="utf-8").read()
    check("sweep_subs(active=list(SESSIONS.keys()))" in src,
          "[7] Follower 把在播会话传给 sweep_subs")

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
