# -*- coding: utf-8 -*-
"""回收站的生命周期：还原 × 过期清理 × 批次去重。

2026-11-21（第四十四轮）实测出来的三件事：
  1. 批次已经被过期清理删掉，再点「还原」→ 原来回 `ok: true`（restored 0），
     用户以为救回来了；现在如实说「这批已经不在了」。
  2. 还原与清理同时跑 → 清理正在 rmtree 一批时，还原把其中几个文件搬走了，
     剩下的被删：出现「既不在原位、也不在回收站」的文件。现在清理会让路
     （正在还原的批次这一轮跳过），清理先动手时还原也不许只回来一半。
  3. `TRASH_DIR=/data/.trash` 与「盘根拼出来的 .trash」是同一个目录，但字符串
     不同 → 同一批在列表里出现两次、清理 rmtree 两次（第二次报「系统找不到
     指定的路径」）。现在 `_trash_roots()` 规范化去重。
"""
import os
import shutil
import sys
import tempfile
import threading
import time

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)

import organizer as o  # noqa: E402

o.notify_jellyfin = lambda *a, **k: False
FAILED = []


def check(cond, msg):
    if cond:
        print("  ✓", msg)
    else:
        print("  ✗", msg)
        FAILED.append(msg)


def setup(t):
    dl = os.path.join(t, "downloads")
    media = os.path.join(t, "media")
    o.DISKS[:] = [{"id": "d1", "root": t, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(t, "temp_dl")
    for k in list(o.KIND_DIRS):
        o.KIND_DIRS[k] = os.path.join(media, k)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(t, "organized.json")
    o.TRASH_DIR = os.path.join(t, ".trash")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set()}
    o.SETTLE_SECONDS = 0
    o._TRASH_TOUCH.clear()
    o._TRASH_BUSY.clear()
    os.makedirs(dl, exist_ok=True)
    for k in o.KIND_DIRS:
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    return dl, media


def mkvid(path, size=4096):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"\x00" * max(0, size - 4))


def test_roots_deduped():
    print("[1] 回收站根去重：TRASH_DIR 与盘根拼出来的 .trash 是同一个目录")
    tmp = tempfile.mkdtemp(prefix="trash-")
    dl, media = setup(tmp)
    try:
        roots = o._trash_roots()
        # 第 49 轮起 `_trash_roots()` = 「用过的根 ∪ 当前配置」，同一个进程里跑过别的
        # 用例就会带上它们的临时根；这里要钉的是「同一个目录的两种写法只算一次」。
        keys = [os.path.normcase(os.path.normpath(x)) for x in roots]
        check(len(keys) == len(set(keys)), "同一个根只算一次（没有重复项）：%s" % roots)
        check(any(os.path.normpath(x) == os.path.normpath(os.path.join(tmp, ".trash"))
                  for x in roots), "本次的 TRASH_DIR 在清单里")
        p = os.path.join(dl, "movies", "Pack", "a.mkv")
        mkvid(p)
        o.trash_paths([p])
        batches = o.trash_batches()
        check(len(batches) == 1, "批次列表里只出现一次（%d）" % len(batches))
        check(batches[0]["files"] == 1, "文件数不翻倍（%d）" % batches[0]["files"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_restore_after_swept():
    print("[2] 批次已经被清掉，再点还原要如实说")
    tmp = tempfile.mkdtemp(prefix="trash-")
    dl, media = setup(tmp)
    old_keep = o.TRASH_KEEP_DAYS
    try:
        p1 = os.path.join(dl, "movies", "PackA", "a.mkv")
        mkvid(p1)
        r = o.trash_paths([p1])
        b = r.get("batch") or ""
        check(bool(b) and r.get("moved") == 1, "先挪进回收站（batch=%s）" % b)
        o.TRASH_KEEP_DAYS = 0
        o._trash_last["ts"] = 0.0
        n = o.trash_sweep(force=True)
        check(n >= 1, "过期清理把它删了（清了 %d 批）" % n)
        res = o.trash_restore(b, None, None)
        check(res.get("ok") is False, "还原如实回失败（%s）" % res.get("ok"))
        check("已经不在了" in (res.get("msg") or ""),
              "而且说清原因（%s）" % res.get("msg"))
        check(not os.path.exists(p1), "盘上没有被「还原」出半个文件")
    finally:
        o.TRASH_KEEP_DAYS = old_keep
        shutil.rmtree(tmp, ignore_errors=True)


def test_restore_vs_sweep_race():
    print("[3] 还原与清理同时发生：谁先谁后都要自洽")
    tmp = tempfile.mkdtemp(prefix="trash-")
    dl, media = setup(tmp)
    old_keep = o.TRASH_KEEP_DAYS
    bad = []
    try:
        for order in ("restore-first", "sweep-first"):
            for i in range(8):
                pack = os.path.join(dl, "movies", "Race%s%d" % (order, i))
                files = [os.path.join(pack, "f%d.mkv" % k) for k in range(4)]
                for p in files:
                    mkvid(p)
                r = o.trash_paths(files)
                b = r.get("batch") or ""
                o.TRASH_KEEP_DAYS = 0
                o._trash_last["ts"] = 0.0
                o._TRASH_TOUCH.clear()
                o._TRASH_BUSY.clear()
                bar = threading.Barrier(2)
                out = {}

                def do_restore():
                    try:
                        bar.wait(timeout=5)
                        if order == "sweep-first":
                            time.sleep(0.05)
                        out["restore"] = o.trash_restore(b, None, None)
                    except Exception as exc:      # noqa: BLE001
                        out["restore"] = {"ok": False, "error": repr(exc)}

                def do_sweep():
                    try:
                        bar.wait(timeout=5)
                        if order == "restore-first":
                            time.sleep(0.05)
                        out["sweep"] = o.trash_sweep(force=True)
                    except Exception as exc:      # noqa: BLE001
                        out["sweep"] = repr(exc)

                ts = [threading.Thread(target=do_restore),
                      threading.Thread(target=do_sweep)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join(10)
                o.TRASH_KEEP_DAYS = old_keep
                res = out.get("restore") or {}
                inplace = [p for p in files if os.path.exists(p)]
                if order == "restore-first":
                    if len(inplace) != 4 or res.get("restored") != 4:
                        bad.append("%s#%d 只回来 %d 个（restored=%s）"
                                   % (order, i, len(inplace), res.get("restored")))
                else:
                    if inplace and len(inplace) != 4:
                        bad.append("%s#%d 回来了 %d 个（半个批次）"
                                   % (order, i, len(inplace)))
                    if not inplace and res.get("ok") is not False:
                        bad.append("%s#%d 批次已清掉却回 ok=%s"
                                   % (order, i, res.get("ok")))
        check(not bad, "16 轮都自洽%s" % ("" if not bad else "（%s）" % bad[:3]))
    finally:
        o.TRASH_KEEP_DAYS = old_keep
        shutil.rmtree(tmp, ignore_errors=True)


def test_restore_by_name():
    print("[4] 按名字还原：只命中所给批次里的同名文件")
    tmp = tempfile.mkdtemp(prefix="trash-")
    dl, media = setup(tmp)
    try:
        a = os.path.join(dl, "movies", "P1", "same.mkv")
        b = os.path.join(dl, "movies", "P2", "same.mkv")
        mkvid(a)
        mkvid(b, 5000)
        ra = o.trash_paths([a])
        time.sleep(1.1)                     # 批次名精确到秒，隔开一秒造两批
        rb = o.trash_paths([b])
        check(ra.get("batch") != rb.get("batch"), "造出两批")
        res = o.trash_restore(ra.get("batch"), None, ["same.mkv"])
        check(res.get("restored") == 1, "第一批还原了 1 个（%s）" % res.get("restored"))
        check(os.path.exists(a), "第一批那个回到原位")
        check(not os.path.exists(b), "第二批的同名文件没有被顺带还原")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_restore_prunes_batch():
    """整批还原后，批次不能再挂在回收站列表里（第 15 轮实盘演练发现）。

    现场：还原完 5 个文件，`/api/trash` 里仍有「20261126-080207-48c4 · 5 个 /
    1.3MB」，点还原却回「回收站里这一份已经不在了」；「回收站 N 个文件」也虚高。
    """
    tmp = tempfile.mkdtemp(prefix="mpj_trash_prune_")
    old = os.environ.get("TRASH_DIR")
    os.environ["TRASH_DIR"] = os.path.join(tmp, "trash")
    try:
        o.TRASH_DIR = os.environ["TRASH_DIR"]
        a = os.path.join(tmp, "dl", "甲.mkv")
        b = os.path.join(tmp, "dl", "乙.mkv")
        mkvid(a, 5000)
        mkvid(b, 6000)
        r = o.trash_paths([a, b])
        batch = r.get("batch")
        check(bool(batch) and r.get("moved") == 2, "两个文件都进站了")
        ids = [x.get("batch") for x in o.trash_batches()]
        check(batch in ids, "批次在列表里")

        # 只还原一个：批次还在，但清单里应该只剩一条
        r1 = o.trash_restore(batch, None, ["甲.mkv"])
        check(r1.get("restored") == 1, "还原了一个")
        rows = [x for x in o.trash_batches() if x.get("batch") == batch]
        check(rows and rows[0].get("files") == 1,
              "清单剩下的才是真数量（不是 2）：%s" % (rows[0].get("files") if rows else None))

        # 再还原剩下的：批次应该整个消失
        r2 = o.trash_restore(batch, None, ["乙.mkv"])
        check(r2.get("restored") == 1, "第二个也还原了")
        ids2 = [x.get("batch") for x in o.trash_batches()]
        check(batch not in ids2, "整批还原后批次不再挂在列表里")
        check(os.path.exists(a) and os.path.exists(b), "两个文件都回到原位")
    finally:
        if old is None:
            os.environ.pop("TRASH_DIR", None)
        else:
            os.environ["TRASH_DIR"] = old
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_roots_deduped()
    test_restore_after_swept()
    test_restore_vs_sweep_race()
    test_restore_by_name()
    test_restore_prunes_batch()
    print("")
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  -", m)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
