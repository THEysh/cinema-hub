#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""幽灵条目预览：过期先回旧的、后台重扫 + 开机预热（2026-11-26 第 7 轮）。

现场：刷流页一进来就 `GET /api/jf/purge`（只读预览）→ 一次扫描要拉 3000+ 条约
Jellyfin 条目 + walk 整棵媒体库，9P 上实测 **15.2 秒**。这跟「可回收 / 坏文件
清单」是同一类问题：把一个重扫描放在用户点击的那一下。

约定：
  [1] 从没算过 → 同步算一次（总得给页面内容）
  [2] 没过期 → 直接回，不重扫（并且不带 stale 标记）
  [3] 过期但手里有旧结果 → 立刻回旧的 + 带 stale 秒数 + 后台重扫一次
  [4] 后台重扫只跑一个（连着进页面不会叠着扫）
  [5] 静态契约：开机预热线程注册好了，且预热走的是 fresh=True

跑法：python tools/tests/test_jf_ghost_swr.py
"""

import io
import os
import sys
import time
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_jfg_")
os.environ["STATE_DIR"] = os.path.join(TMP, "state")
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def main():
    # 用「扫描次数」当探针：替换最底层的 jf_ghost_scan（真扫描的实现），
    # 不替换 jf_ghost_preview —— 缓存读写都在 preview 里。
    calls = {"n": 0, "delay": 0.0}

    def fake_scan():
        calls["n"] += 1
        if calls["delay"]:
            time.sleep(calls["delay"])
        return {"ok": True, "items": [{"Id": "a", "Type": "Movie", "Name": "x",
                                       "Path": "/media/movies/x.mkv"}],
                "ours": 1, "skipped": 0, "no_path": 0, "roots": []}

    real = organizer.jf_ghost_scan
    organizer.jf_ghost_scan = fake_scan
    try:
        print("[1] 从没算过 → 同步算一次")
        organizer._JF_GHOST.update({"at": 0.0, "val": None})
        out = organizer.jf_ghost_preview()
        check(calls["n"] == 1, "扫了一次", calls["n"])
        check(out.get("ok") is True and out.get("total") == 1, "结果正常", out.get("total"))
        check("stale" not in out, "首次结果不带 stale")

        print("[2] 没过期 → 直接回，不重扫")
        out = organizer.jf_ghost_preview()
        check(calls["n"] == 1, "没有再次扫描", calls["n"])
        check("stale" not in out, "没过期就不带 stale")

        print("[3] 过期但手里有旧结果 → 立刻回旧的 + 后台重扫")
        organizer._JF_GHOST["at"] = time.time() - organizer.JF_GHOST_TTL - 10
        calls["delay"] = 0.4
        before = calls["n"]          # ★ 必须在调用之前取：后台线程可能瞬间就开扫了
        t0 = time.time()
        out = organizer.jf_ghost_preview()
        spent = time.time() - t0
        calls["delay"] = 0.0
        check(spent < 0.2, "立刻返回，不等重扫（%.2fs）" % spent)
        check(isinstance(out.get("stale"), (int, float)) and out["stale"] > 0,
              "带上 stale 秒数", out.get("stale"))
        for _ in range(60):
            if calls["n"] > before:
                break
            time.sleep(0.05)
        check(calls["n"] == before + 1, "后台确实重扫了一次", calls["n"] - before)
        for _ in range(60):          # 等这一轮后台扫完，否则它会串到下一段里去计数
            if not organizer._JF_GHOST_BG["busy"]:
                break
            time.sleep(0.05)

        print("[4] 后台重扫只跑一个（连着进页面不叠扫）")
        organizer._JF_GHOST["at"] = time.time() - organizer.JF_GHOST_TTL - 10
        calls["delay"] = 0.5
        before = calls["n"]
        for _ in range(5):
            organizer.jf_ghost_preview()
        time.sleep(0.1)
        calls["delay"] = 0.0
        for _ in range(40):
            if not organizer._JF_GHOST_BG["busy"]:
                break
            time.sleep(0.05)
        check(calls["n"] - before == 1, "5 次过期请求只重扫 1 次", calls["n"] - before)

        print("[5] fresh=True 必须真扫（动手删幽灵前要用最新结果）")
        before = calls["n"]
        organizer.jf_ghost_preview(fresh=True)
        check(calls["n"] == before + 1, "fresh 跳缓存", calls["n"] - before)
    finally:
        organizer.jf_ghost_scan = real

    print("[6] 静态契约：开机预热")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    org = io.open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    check("def _jf_ghost_warm(" in srv, "有 _jf_ghost_warm")
    check('name="jf-ghost-warm"' in srv, "预热线程已注册")
    body = srv[srv.index("def _jf_ghost_warm("):srv.index("def _badfiles_warm(")]
    check("jf_ghost_preview(fresh=True)" in body, "预热走 fresh=True（否则会命中空缓存）")
    check("_jf_ghost_refresh_bg(" in org, "过期走后台重扫")
    check("_JF_GHOST_BG" in org, "后台重扫有单飞闸门")

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for f in FAILED:
            print("   -", f)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
