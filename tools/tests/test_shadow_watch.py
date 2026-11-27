# -*- coding: utf-8 -*-
"""第 4 边影子核对的「定时跑」（2026-11-25）。

对账核的是**台账 / 盘上 / qB** 三边，Jellyfin 自己看到的库从来没人核。
于是「三边全绿、Jellyfin 里却有个打不开的条目」只能等用户自己撞见。

工具（tools/shadow_check.py）早就有了，但只在人手跑 docker exec 时才有意义。
这里把它接成定时器，并且钉住两条口径：
  ① 一致时只在开机说一次（每小时一行噪音没人看，久了就变成「日志里都是废话」）；
  ② 不一致时每轮都说（这才是要人动手的事）。
"""
import contextlib
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import shadow_check as sc                                             # noqa: E402
import server                                                         # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def audit(n_jf=100, n_disk=100, sec=1.5, **bad):
    a = {"jf_total": n_jf, "disk_total": n_disk, "sec": sec,
         "no_path": [], "unmapped": [], "missing": [], "empty": [],
         "dup": [], "orphans": []}
    for k, v in bad.items():
        a[k] = v
    return a


def main():
    print("[1] verdict()：一致时把「核了多少」也说出来（安静本身要有证据）")
    n, msg = sc.verdict(audit(1576, 1576, 15.9))
    check(n == 0, "不一致处数 0", n)
    check("一致" in msg and "1576" in msg and "15.9s" in msg,
          "文案里带条目数/文件数/耗时", msg)

    print("[2] verdict()：不一致时分类计数")
    n2, msg2 = sc.verdict(audit(missing=["/data/media/tv/a.mkv"],
                                empty=["/data/media/tv/b.mkv", "/c"],
                                orphans=["/data/media/tv/d.mkv"]))
    check(n2 == 4, "四处", n2)
    check("不一致 4 处" in msg2, "总量在前", msg2)
    check("盘上找不到 1" in msg2 and "0 字节 2" in msg2 and "没收录 1" in msg2,
          "每类各报一个数", msg2)
    n3, msg3 = sc.verdict(audit(dup=[{"path": "/x", "items": 2}],
                                no_path=["某条目"], unmapped=["/media/zzz"]))
    check(n3 == 3 and "重复引用 1" in msg3 and "没有 Path 1" in msg3
          and "路径不在库根下 1" in msg3, "另外三类也在", msg3)

    print("[3] shadow_watch_once()：真的走 audit，并把秒数补上")
    real_items, real_roots, real_audit = sc.items, sc.roots, sc.audit
    seen = {}
    try:
        sc.items = lambda: [{"Name": "a", "Path": "/media/tv/a.mkv"}]
        sc.roots = lambda: ["/data/media/tv"]
        sc.audit = lambda ents, roots: (seen.update(ent=len(ents), roots=list(roots))
                                        or audit(1, 1, 0.0))
        n4, msg4 = server.shadow_watch_once()
    finally:
        sc.items, sc.roots, sc.audit = real_items, real_roots, real_audit
    check(n4 == 0 and "一致" in msg4, "一致时返回 0", msg4)
    check(seen.get("ent") == 1 and seen.get("roots") == ["/data/media/tv"],
          "把 Jellyfin 条目与库根都传进去了", seen)

    print("[4] shadow_watch_once()：Jellyfin 连不上要让调用方能看见")
    def boom():
        raise OSError("Connection refused")
    try:
        sc.items = boom
        raised = ""
        try:
            server.shadow_watch_once()
        except OSError as exc:
            raised = str(exc)
    finally:
        sc.items = real_items
    check("Connection refused" in raised, "异常原样抛给循环去记录", raised)

    print("[5] 定时器口径：一致只喊一次，不一致每次都喊")
    server._SHADOW_SAID_OK[0] = False
    seq = [(0, "一致（1 条目 / 1 个视频，0.0s）"),
           (0, "一致（1 条目 / 1 个视频，0.0s）"),
           (2, "不一致 2 处（盘上找不到 2）"),
           (0, "一致（1 条目 / 1 个视频，0.0s）")]
    old_sleep, old_once, old_sec = server._sleep, server.shadow_watch_once, server.SHADOW_SEC
    calls = []

    class Stop(Exception):
        pass

    def fake_sleep(sec):
        calls.append(sec)
        if len(calls) >= len(seq) + 1:
            raise Stop

    def fake_once():
        return seq[len(calls) - 1] if len(calls) - 1 < len(seq) else seq[-1]

    buf = io.StringIO()
    try:
        server._sleep, server.shadow_watch_once = fake_sleep, fake_once
        server.SHADOW_SEC = 3600.0
        with contextlib.redirect_stdout(buf):
            try:
                server._shadow_watch_loop()
            except Stop:
                pass
    finally:
        server._sleep, server.shadow_watch_once = old_sleep, old_once
        server.SHADOW_SEC = old_sec
        server._SHADOW_SAID_OK[0] = False
    out = [x for x in buf.getvalue().splitlines() if x.strip()]
    check(len(out) == 3, "4 轮里只说了 3 次（第 2 次一致不出声）", out)
    check(out and out[0].startswith("[shadow] 一致"), "开机先说一次一致", out[:1])
    check(any("不一致 2 处" in x for x in out), "不一致照说", out)
    check(calls and calls[0] <= 180, "开机那次最多等 180 秒（别跟扫描抢）", calls[:1])

    print("[6] 静态：开关与线程都接上了")
    src = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('os.environ.get("SHADOW_SEC")' in src, "SHADOW_SEC 可配")
    check('name="shadow-watch"' in src, "线程注册在启动块里")
    check("if SHADOW_SEC > 0:" in src, "0 能关掉")
    check("影子核对已启动" in src, "启动时有口径说明")

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   ✗ " + m)
    return 0 if not FAILED else 1


sys.exit(main())
