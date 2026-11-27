#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""并发安全：同一件事被同时点两下，会不会删两次 / 写坏状态 / 链成两份。

背景（2026-11-20 长期测试第二轮）：前端会连点，后台主循环也可能同时进来。
这一批用例在临时盘 + 临时 STATE_DIR 里，用 10 个线程同时干同一件事，检查：

1. `reclaim` 并发：只删被删那一集的源、另一集不动、记录只少一条、状态文件仍是合法 JSON；
2. `organize_entry` 并发（连点「扫描」）：只留一条记录，库内那份仍是硬链接（nlink==2）；
3. `reclaim` 与补集同时跑：结束后记录里没有指向空气的链接，也没有「同名不同 inode」的假链接；
4. 整条都没了时不走单文件回收（那是 `_detect_stale` 的活）。

跑法：python tools/tests/test_concurrency.py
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

BASE = tempfile.mkdtemp(prefix="mpj_cc_test_")
os.environ["STATE_DIR"] = os.path.join(BASE, "state")
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)
for _k, _v in (("QB_URL", "http://127.0.0.1:1"), ("PROWLARR_URL", "http://127.0.0.1:1"),
               ("JELLYFIN_URL", "http://127.0.0.1:1"), ("TMDB_API_KEY", ""),
               ("FINDER_WARM", "0"), ("SETTLE_SECONDS", "0"),
               ("RECLAIM_ON_DELETE", "0"), ("TRASH_DIR", os.path.join(BASE, "trash")),
               # 这里测的是「三向删除通道有没有接到」/并发，不是宽限期本身；
               # 宽限期（GONE_GRACE）由 test_gone_grace.py 单独钉，别在这里等 30 分钟。
               ("GONE_GRACE_SEC", "0")):
    os.environ[_k] = _v

import organizer as o                                              # noqa: E402

PASSED = []
FAILED = []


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


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


def mkvid(path, size=4096):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"\x11" * size)
    t = time.time() - 7200          # 绕过 SETTLE_SECONDS
    os.utime(path, (t, t))
    return path


def ingest(pack, cat="tv", tries=6):
    """入库，**带重试**。

    ★ 2026-11-21（第六十七轮）：整套回归跑到这里偶发红，签名是「记录 0 个文件」+
      「两个源都还在」+「只删 1 个」= 0 —— 也就是这一轮的入库**根本没成**。
      复现办法：2 个 CPU 忙线程 + 1 个 IO 抖动线程、整轮 `run_all` 压着；
      单跑 12 轮、CPU+IO 压着跑都不复现，说明要整个套件的磁盘负载。
      根因是 Windows 上 `os.link` 在杀软/索引器正在扫刚写完的文件时会抛
      `PermissionError`，而第六轮的 F-37 让它**返回 failed 而不是偷偷 copy2**
      （那是对的：宁可失败也不复制出第二个 inode）。所以这里重试几次，
      而不是把「偶发失败」当产品缺陷去掩盖。
    """
    last = None
    for i in range(tries):
        rec = o.organize_entry(pack, cat)
        if rec and (rec.get("files") or []):
            with o._lock:
                o._state["organized"][pack] = rec
                o._save_state()
            if i:
                print("  · 入库第 %d 次才成功（前 %d 次 os.link 失败）" % (i + 1, i))
            return rec
        last = rec
        time.sleep(0.05 * (i + 1))
    return last


def burst(fn, n):
    bar = threading.Barrier(n)
    out, errs = [None] * n, []

    def run(i):
        try:
            bar.wait()
            out[i] = fn()
        except Exception as exc:                                   # noqa: BLE001
            errs.append("%s: %s" % (type(exc).__name__, exc))

    ts = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    return out, errs


def state_ok():
    try:
        with open(o.STATE_FILE, "r", encoding="utf-8") as fh:
            return isinstance(json.load(fh).get("organized"), dict)
    except Exception:                                              # noqa: BLE001
        return False


def main():
    root = os.path.join(BASE, "d1")
    for k in ("movies", "tv", "adult", "books", "music", "other"):
        os.makedirs(os.path.join(root, "media", k), exist_ok=True)
    # media 里必须有至少一个条目，否则 _disk_alive() 按「盘掉线」整轮跳过
    with open(os.path.join(root, "media", "tv", ".keep"), "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3")
    disk = {"id": "d1", "root": root}

    with Patch([(o, "DISKS", [disk]), (o, "DL_DIR", os.path.join(root, "downloads")),
                (o, "STALE_GRACE", 0)]):
        print("[1] 10 个线程同时回收同一批（只删了一集）")
        pack = os.path.join(root, "downloads", "tv", "包甲")
        v1 = mkvid(os.path.join(pack, "包甲.S01E01.mkv"))
        v2 = mkvid(os.path.join(pack, "包甲.S01E02.mkv"))
        ingest(pack)
        tos = [f["to"] for f in (o.get_entry(pack) or {}).get("files") or []]
        if tos and os.path.exists(tos[0]):
            os.unlink(tos[0])
        o.lib_drop()
        items = [r for r in o.missing_files() if r.get("key") == pack]
        check(len(items) == 1, "认出「少了一集」", str(len(items)))
        res, errs = burst(lambda: o.reclaim(pack, items), 10)
        check(not errs, "并发回收不抛异常", errs[:2])
        check(not os.path.exists(v1) and os.path.exists(v2),
              "只删被删那一集的源，另一集不动",
              (os.path.exists(v1), os.path.exists(v2)))
        check(len((o.get_entry(pack) or {}).get("files") or []) == 1, "记录只少一条")
        check(sum((r or {}).get("deleted", 0) for r in res) == 1,
              "十次调用总共只删 1 个（没有重复删）",
              sum((r or {}).get("deleted", 0) for r in res))
        check(state_ok(), "状态文件仍是合法 JSON")

        print("\n[2] 10 个线程同时入库同一个包（连点两下扫描）")
        pack2 = os.path.join(root, "downloads", "movies", "包乙")
        mkvid(os.path.join(pack2, "包乙.2024.1080p.mkv"))
        _, errs2 = burst(lambda: ingest(pack2, "movies"), 10)
        check(not errs2, "并发入库不抛异常", errs2[:2])
        check(len([k for k, _ in o._org_items() if k == pack2]) == 1,
              "只留一条记录（没有重复）")
        files = [f for f in (o.get_entry(pack2) or {}).get("files") or []
                 if isinstance(f, dict)]
        check(len(files) == 1, "记录里只有 1 个文件", str(len(files)))
        tgt = files[0]["to"] if files else ""
        check(bool(tgt) and os.stat(tgt).st_nlink == 2,
              "库内那份和源是同一个硬链接（没有链成两份）",
              os.stat(tgt).st_nlink if tgt and os.path.exists(tgt) else 0)

        print("\n[3] 回收与补集同时跑")
        pack3 = os.path.join(root, "downloads", "tv", "包丙")
        f1 = mkvid(os.path.join(pack3, "包丙.S01E01.mkv"))
        f2 = mkvid(os.path.join(pack3, "包丙.S01E02.mkv"))
        ingest(pack3)
        tos3 = [f["to"] for f in (o.get_entry(pack3) or {}).get("files") or []]
        if tos3 and os.path.exists(tos3[0]):
            os.unlink(tos3[0])
        o.lib_drop()
        items3 = [r for r in o.missing_files() if r.get("key") == pack3]

        def topup():
            # ★ 第 86 轮：这里以前是「organize_entry 之后自己整份写回」——那正是
            #   并发覆盖的写法（产品里没有这条路径）。产品走 ingest_now()，
            #   它带基线校验（`_store_entry`），所以测试也跟着走产品路径。
            return o.ingest_now(pack3, "tv")

        bar = threading.Barrier(12)
        errs3 = []

        def runner(fn):
            def go():
                try:
                    bar.wait()
                    fn()
                except Exception as exc:                           # noqa: BLE001
                    errs3.append("%s: %s" % (type(exc).__name__, exc))
            return go

        ts = [threading.Thread(target=runner(lambda: o.reclaim(pack3, list(items3))))
              for _ in range(6)]
        ts += [threading.Thread(target=runner(topup)) for _ in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        check(not errs3, "混跑不抛异常", errs3[:2])
        bad = []
        for f in (o.get_entry(pack3) or {}).get("files") or []:
            to = (f or {}).get("to") or ""
            parts = str((f or {}).get("from") or "").split("/")
            src = os.path.join(pack3, *parts) if parts else ""
            if to and not os.path.exists(to):
                bad.append("记录里有、盘上没有")
            elif to and src and os.path.exists(src) and os.path.exists(to):
                if os.stat(src).st_ino != os.stat(to).st_ino:
                    bad.append("库内那份不是硬链接")
        check(not bad, "记录与磁盘自洽", bad[:3])
        check(state_ok(), "状态文件仍是合法 JSON")

        print("\n[4] 整条都没了不该走单文件回收")
        pack4 = os.path.join(root, "downloads", "tv", "包丁")
        mkvid(os.path.join(pack4, "包丁.S01E01.mkv"))
        mkvid(os.path.join(pack4, "包丁.S01E02.mkv"))
        ingest(pack4)
        for t in [f["to"] for f in (o.get_entry(pack4) or {}).get("files") or []]:
            if os.path.exists(t):
                os.unlink(t)
        o.lib_drop()
        check(not [r for r in o.missing_files() if r.get("key") == pack4],
              "整条都缺时不进单文件回收（交给 _detect_stale）")
        mine = [(k, v) for k, v in o.stale_now() if k in ("包丁", pack4)]
        check(bool(mine) and mine[0][1] == "gone", "三向删除通道认出整条没了",
              str(mine[:1]))

        print("\n[5] 同一个源再链一次（并发撞上）：SameFileError 要当成功")
        src5 = mkvid(os.path.join(root, "downloads", "movies", "包戊", "包戊.2025.mkv"))
        dst5 = os.path.join(root, "media", "movies", "包戊", "包戊.2025.mkv")
        os.makedirs(os.path.dirname(dst5), exist_ok=True)
        first = o.hardlink(src5, dst5)
        check(first == "linked", "第一次是真建链接", first)
        # 目标已存在且同 inode：力再链一次，必须当「已经有了」，绝不能退化成复制
        try:
            again = o.hardlink(src5, dst5, force=True)
            err5 = ""
        except Exception as exc:                                   # noqa: BLE001
            again, err5 = "", "%s: %s" % (type(exc).__name__, exc)
        check(not err5, "重复链接不抛 SameFileError", err5)
        check(again == "exists", "重复链接返回 exists", again)
        check(os.stat(src5).st_ino == os.stat(dst5).st_ino, "还是同一个 inode（没复制）")
        check(os.stat(src5).st_nlink == 2, "只有一个额外名字（没有多出副本）",
              os.stat(src5).st_nlink)

        print("\n[6] 这一轮失败不许覆盖掉一条好记录")
        pack6 = os.path.join(root, "downloads", "tv", "包己")
        mkvid(os.path.join(pack6, "包己.S01E01.mkv"))
        ingest(pack6)
        good = len((o.get_entry(pack6) or {}).get("files") or [])
        check(good == 1, "先有一条好记录", good)
        keep = o.organize_entry
        o.organize_entry = lambda *a, **k: {"src": "包己", "category": "tv",
                                            "ok": False, "error": "boom: 假失败",
                                            "ts": time.time()}
        try:
            o.scan_once(force=True)
        finally:
            o.organize_entry = keep
        still = len((o.get_entry(pack6) or {}).get("files") or [])
        check(still == good, "失败结果没有覆盖好记录", still)
        check((o.get_entry(pack6) or {}).get("ok") is not False, "记录仍是 ok")

        print("\n[7] 10 个线程同时换库/改名（连点「确定」）")
        pack7 = os.path.join(root, "downloads", "movies", "包庚")
        src7 = mkvid(os.path.join(pack7, "包庚.2024.mkv"))
        ingest(pack7, "movies")
        old7 = [f.get("to") for f in (o.get_entry(pack7) or {}).get("files") or []]
        res7, errs7 = [], []
        bar7 = threading.Barrier(10)

        def go7():
            try:
                bar7.wait()
                res7.append(o.relocate(pack7, "adult", subdir="换库", filename="包庚 改名"))
            except Exception as exc:                               # noqa: BLE001
                errs7.append("%s: %s" % (type(exc).__name__, exc))

        ts7 = [threading.Thread(target=go7) for _ in range(10)]
        for t in ts7:
            t.start()
        for t in ts7:
            t.join(60)
        check(not errs7, "并发换库不抛异常", errs7[:2])
        rec7 = o.get_entry(pack7) or {}
        tos7 = [f.get("to") for f in rec7.get("files") or []]
        alive = [t for t in tos7 if os.path.exists(t)]
        check(len(tos7) == 1 and len(alive) == 1, "记录里就一个文件且它在盘上",
              (len(tos7), len(alive)))
        check(len({os.stat(t).st_ino for t in alive}) == 1, "没有多份副本", len(alive))
        check(os.path.exists(src7), "下载区源文件没被动")
        check(all(not os.path.exists(t) for t in old7), "旧位置的链接都摘干净了")
        check("换库" in (rec7.get("target") or ""), "记录跟着换了目录",
              (rec7.get("target") or "")[-20:])

    # [8] 「入库偶发失败」的两端契约（第六十七轮补）
    #   a) 产品侧：os.link 抛 PermissionError 时必须返回 failed、**不许偷偷 copy2**
    #      （复制会多一个 inode：多占一份空间、Jellyfin 多一个条目）
    #   b) 测试侧：ingest() 要重试，而不是把偶发失败算成产品缺陷
    src8 = os.path.join(root, "downloads", "tv", "包8", "x.mkv")
    mkvid(src8)
    dst8 = os.path.join(root, "media", "tv", "包8", "x.mkv")
    os.makedirs(os.path.dirname(dst8), exist_ok=True)
    real_link = os.link

    def boom(a, b, *k):
        raise PermissionError(13, "被占用（模拟杀软/索引器）")

    os.link = boom
    try:
        st8 = o.hardlink(src8, dst8)
    finally:
        os.link = real_link
    check(st8 == "failed", "os.link 抛 PermissionError → 返回 failed（%r）" % st8)
    check(not os.path.exists(dst8), "失败时不许留下副本")

    calls = {"n": 0}
    real_org = o.organize_entry

    def flaky(pack, cat="tv"):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": False, "error": "模拟 os.link 失败", "files": []}
        return real_org(pack, cat)

    # 用**一个全新的包**，别复用上面那个：上个用例刚被 os.link 失败碰过，
    # 它所在的路径可能已经进了 bad/跳过名单（复现过一次，6 次重试全失败）。
    # ★ 名字必须唯一：这条断言只验「ingest 会重试」，不能因为上一轮留下的
    #   同名落点（重名冲突）而失败 —— 实测同一个名字连跑两次就会撞 conflict。
    pack8b = os.path.join(root, "downloads", "tv",
                          "包8b%d" % (int(time.time() * 1000) % 1000000))
    mkvid(os.path.join(pack8b, "y.mkv"))
    o.organize_entry = flaky
    try:
        rec8 = ingest(pack8b)
    finally:
        o.organize_entry = real_org
    check(calls["n"] >= 2, "ingest() 重试了一次以上（%d 次）" % calls["n"])
    check(bool(rec8) and bool(rec8.get("files")), "重试之后真的入上了",
          ((rec8 or {}).get("error"), (rec8 or {}).get("ok"),
           len((rec8 or {}).get("files") or []), (rec8 or {}).get("pending")))

    print("")
    print("通过 %d / 共 %d" % (len(PASSED), len(PASSED) + len(FAILED)))
    shutil.rmtree(BASE, ignore_errors=True)
    if FAILED:
        print("失败：")
        for m in FAILED:
            print("  ✗ " + m)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
