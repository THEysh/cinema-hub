# -*- coding: utf-8 -*-
"""写接口的并发与「说了就要做到」：长期测试第四轮固化下来的四件事。

背景（都是真出过的问题）：
  1. 「重试入库」「移入下载区」调 `organize_entry(path)` 少传必填的 `cat`
     → TypeError → 500，这两个按钮从来没成功过；
  2. 就算不报错，`organize_entry` **不落台账**（落盘是 `scan_once` 的事），
     于是界面回「入库成功」、台账里没有，下一轮又当新的重来；
  3. 两份忽略名单的写盘没有锁：连点「就这样」「忽略」时 `os.replace` 撞车
     （WinError 32），而老代码照样回「已记下」；
  4. 「移入下载区」是「看一眼 dst 在不在 → os.replace」，而 replace 会静默覆盖，
     两个请求同时点会把对方刚挪过去的那份盖掉。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_wr_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
                   "TRASH_DIR": os.path.join(BASE, "trash"),
                   "FINDER_USER": "u", "FINDER_PASS": "p"})
os.makedirs(os.environ["STATE_DIR"])

import organizer as O                                          # noqa: E402
import server as S                                             # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, detail=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(detail) if detail != "" else ""))


class Patch(object):
    def __init__(self, pairs):
        self.pairs, self.old = pairs, []

    def __enter__(self):
        for mod, name, val in self.pairs:
            self.old.append((mod, name, getattr(mod, name, None)))
            setattr(mod, name, val)
        return self

    def __exit__(self, *a):
        for mod, name, val in reversed(self.old):
            setattr(mod, name, val)
        return False


ROOT = os.path.join(BASE, "d1")


def mkvid(path, size=2048):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"\x33" * size)
    t = time.time() - 7200
    os.utime(path, (t, t))
    return path


def setup():
    for k in ("movies", "tv", "adult", "books", "music", "other"):
        os.makedirs(os.path.join(ROOT, "media", k), exist_ok=True)
    with open(os.path.join(ROOT, "media", "tv", ".keep"), "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3")
    for d in ("downloads/movies", "downloads/tv/日番"):
        os.makedirs(os.path.join(ROOT, d), exist_ok=True)


def env():
    return Patch([(O, "DISKS", [{"id": "d1", "root": ROOT}]),
                  (O, "DL_DIR", os.path.join(ROOT, "downloads")),
                  (O, "STALE_GRACE", 0), (O, "RECLAIM_ON", False)])


# --------------------------------------------------------------------- [1]
def test_ignore_lock():
    """两份忽略名单：并发写不丢、写失败要如实返回 False。"""
    print("\n[1] 忽略名单并发与写失败")
    hs = ["%040x" % i for i in range(20)]
    res, errs = [], []
    bar = threading.Barrier(len(hs))

    def go(h):
        try:
            bar.wait()
            res.append(O.recon_ignore_add(h, "并发"))
        except Exception as exc:                                # noqa: BLE001
            errs.append("%s: %s" % (type(exc).__name__, exc))

    ts = [threading.Thread(target=go, args=(h,)) for h in hs]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    check(not errs, "20 个并发写不抛异常（原来会 WinError 32 冲出去）", errs[:2])
    check(all(res), "20 个全部返回 True（写成功的才说成功）", res.count(True))
    on_disk = json.load(open(O.RECON_IGNORE_FILE, encoding="utf-8"))
    check(len(on_disk) == len(hs), "盘上文件里 20 条都在（没有互相覆盖）", len(on_disk))

    # 让 replace 失败：add 必须回 False，而不是照样说「记下了」
    # （2026-11-26 资源账本重构后旧 reconcile_act / scan_gap_act 接口下线，
    #  endpoint 侧的 500 断言一并移除；organizer 的两份忽略名单仍在线上用）
    real = os.replace
    def boom(*a, **k):
        raise OSError(32, "另一个程序正在使用此文件")
    try:
        os.replace = boom
        ok = O.recon_ignore_add("f" * 40, "写不进去")
    finally:
        os.replace = real
    check(ok is False, "写盘失败时 recon_ignore_add 返回 False", ok)
    check("f" * 40 not in O.recon_ignored(), "而且内存里也没留下（两边一致）")

    # 找漏那份同理
    real = os.replace
    try:
        os.replace = boom
        n = O.gap_ignore_add(os.path.join(ROOT, "downloads", "movies", "x.mkv"))
    finally:
        os.replace = real
    check(n is False, "找漏的 gap_ignore_add 写失败也返回 False", n)


# --------------------------------------------------------------------- [2]
def test_single_arg_calls():
    """静态护栏：不许再出现「organize_entry 只传一个参数」的调用。"""
    print("\n[2] 静态护栏")
    src = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    bad = []
    for i, line in enumerate(src.splitlines(), 1):
        t = line.strip()
        if "organize_entry(" in t and "def " not in t:
            inside = t.split("organize_entry(", 1)[1]
            if inside.count(",") == 0:
                bad.append((i, t))
    check(not bad, "server.py 里没有单参 organize_entry 调用", bad[:3])
    check("_MOVE_LOCK" in src, "移入下载区用了锁（os.replace 会静默覆盖）")


def main():
    setup()
    with env():
        test_ignore_lock()
        test_single_arg_calls()
    print("")
    print("通过 %d / 共 %d" % (len(PASSED), len(PASSED) + len(FAILED)))
    if FAILED:
        for f in FAILED:
            print("  ✗ " + f)
    shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
