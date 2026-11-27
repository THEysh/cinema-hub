# -*- coding: utf-8 -*-
"""卡片海报路径表（`lib_poster.json`）的写入节奏与上限。

★ 2026-11-21（第 44 轮）：这张表以前**每来一个新条目就整份重写一次文件**。
  实测冷页面 30 部片 = 30 次全文件写盘；灌 3000 条 = 3000 次（文件 179 KB，
  累计写约 500 MB）。它只是「重启后别再问一遍 TMDB」的性能缓存，丢几条无害，
  所以改成「记脏 + 最多每 LIB_POSTER_SAVE_GAP 秒落一次」，并补上条目上限
  （原来只增不减，一年下来能长出几万条）。

  这里钉住的契约：
    · 一次冷页面只落一到两次盘，flush 之后内容必须完整；
    · 命中不写盘、不再问 TMDB；
    · 超过上限丢最旧的一半，文件不许无界增长；
    · 「TMDB 拉不到」不写缓存（下次还试），「TMDB 说没有图」要缓存 30 天；
    · 文件形状坏掉不许抛（历史上被这条救过一次）。
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_lp_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"), "QB_URL": "http://127.0.0.1:1",
                   "PROWLARR_URL": "http://127.0.0.1:1", "JELLYFIN_URL": "http://127.0.0.1:1",
                   "TMDB_API_KEY": "k", "FINDER_WARM": "0", "FINDER_USER": "u", "FINDER_PASS": "p"})
os.makedirs(os.environ["STATE_DIR"])

import server as S                                            # noqa: E402

PASSED, FAILED = [], []
FILE = S._LIB_POSTER_FILE
CNT = {"tmdb": 0, "save": 0, "none": False}
REAL_SAVE = S._lib_poster_save_locked


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def fake_tmdb(path, timeout=6):
    CNT["tmdb"] += 1
    if CNT["none"]:
        return None
    return {"poster_path": "/p%d.jpg" % CNT["tmdb"]}


def counting_save():
    CNT["save"] += 1
    return REAL_SAVE()


def reset():
    S._LIB_POSTER.clear()
    S._LIB_POSTER_ST.update({"dirty": False, "at": 0.0})
    CNT.update({"tmdb": 0, "save": 0})
    try:
        os.remove(FILE)
    except OSError:
        pass


def rows():
    try:
        d = json.load(io.open(FILE, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def main():
    S._tmdb_get = fake_tmdb
    S._lib_poster_save_locked = counting_save

    print("[1] 冷页面 30 部片：只落一到两次盘，flush 后内容完整")
    reset()
    px = [S.lib_poster_path("movie", str(1000 + i)) for i in range(30)]
    check(all(p.startswith("/p") for p in px), "30 次都拿到了路径")
    check(CNT["tmdb"] == 30, "问了 30 次 TMDB", CNT["tmdb"])
    check(CNT["save"] <= 2, "写盘不超过 2 次（原来 30 次）", CNT["save"])
    S.lib_poster_flush()
    got = rows()
    check(len(got) == 30, "flush 后文件里 30 条", len(got))
    check(got.get("movie:1000", {}).get("p") == "/p1.jpg", "内容正确", got.get("movie:1000"))

    print()
    print("[2] 命中：不写盘、不再问 TMDB")
    CNT.update({"tmdb": 0, "save": 0})
    for i in range(30):
        S.lib_poster_path("movie", str(1000 + i))
    check(CNT["tmdb"] == 0, "TMDB 一次都没问", CNT["tmdb"])
    check(CNT["save"] == 0, "写盘 0 次", CNT["save"])

    print()
    print("[3] 条目上限：超过就丢最旧的一半")
    reset()
    for i in range(S._LIB_POSTER_MAX + 50):
        S.lib_poster_path("movie", str(500000 + i))
    check(len(S._LIB_POSTER) <= S._LIB_POSTER_MAX, "不超过上限", len(S._LIB_POSTER))
    check("movie:500000" not in S._LIB_POSTER, "最旧的那些被丢了")
    check("movie:%d" % (500000 + S._LIB_POSTER_MAX + 49) in S._LIB_POSTER, "最新的还在")
    S.lib_poster_flush()
    check(len(rows()) <= S._LIB_POSTER_MAX, "落盘后文件也没超上限", len(rows()))

    print()
    print("[4] 文件形状坏掉：不许抛")
    for bad in ([], None, "x", 1, [1, 2], {"movie:1": 5}, {"movie:1": {"p": 7}},
                {"movie:1": {"p": "/a.jpg", "t": "zzz"}}):
        reset()
        io.open(FILE, "w", encoding="utf-8").write(json.dumps(bad))
        S._LIB_POSTER.clear()
        S._LIB_POSTER_READY = False
        try:
            p = S.lib_poster_path("movie", "1")
            ok = isinstance(p, str)
        except Exception as exc:                                # noqa: BLE001
            ok = False
            p = "%s: %s" % (type(exc).__name__, exc)
        check(ok, "%r 不抛" % (bad,), p)

    print()
    print("[5] TMDB 拉不到：不写缓存，下次还试")
    reset()
    CNT["none"] = True
    check(S.lib_poster_path("movie", "9") == "", "返回空串")
    check("movie:9" not in S._LIB_POSTER, "没进表")
    check(CNT["save"] == 0, "没写盘")
    CNT["none"] = False
    check(S.lib_poster_path("movie", "9").startswith("/p"), "TMDB 好了立刻能拿到")

    print()
    print("[6] TMDB 说「没有图」：这个结论要缓存（否则每页都重问）")
    reset()
    S._tmdb_get = lambda path, timeout=6: {"poster_path": ""}
    t0 = time.time()
    check(S.lib_poster_path("movie", "77") == "", "第一次空")
    n1 = len(S._LIB_POSTER)
    check(S.lib_poster_path("movie", "77") == "", "第二次也空")
    S._tmdb_get = fake_tmdb
    check(n1 == 1, "结论进了表", n1)
    check(time.time() - t0 < 5, "没有反复问")

    print()
    print("[7] 开关与默认值")
    check(S._LIB_POSTER_MAX >= 100, "上限不低于 100", S._LIB_POSTER_MAX)
    check(S._LIB_POSTER_GAP >= 0, "节流窗口 >= 0", S._LIB_POSTER_GAP)
    src = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('os.environ.get("LIB_POSTER_MAX")' in src, "上限可配（LIB_POSTER_MAX）")
    check('os.environ.get("LIB_POSTER_SAVE_GAP")' in src, "节流可配（LIB_POSTER_SAVE_GAP）")
    check("atexit.register(_lib_poster_atexit)" in src, "退出前会把脏标记落盘")


try:
    main()
finally:
    shutil.rmtree(BASE, ignore_errors=True)

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
