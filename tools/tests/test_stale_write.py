# -*- coding: utf-8 -*-
"""写回台账时的「基线校验」：不许拿旧快照覆盖别处的并发修改。

★ 2026-11-21（第 86 轮）：所有写回都是「读快照（prev）→ 算新列表 → 整份写回」。
  `test_concurrency.py [3]` 偶发红的签名是「记录里有、盘上没有」——根因就是后写的一方
  用**更早的基线**整份覆盖，把另一方刚摘掉的条目又加了回来。

  `_store_entry(key, rec, base_ts)` 的规矩：
    · 基线没变（`cur["ts"] == base_ts`）→ 正常整份写回；
    · 基线变了 → 以现存记录为底，只并进「它没有、且盘上确实还在」的条目。
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_stale_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
                   "TRASH_DIR": os.path.join(BASE, "trash"),
                   "FINDER_USER": "u", "FINDER_PASS": "p"})
os.makedirs(os.environ["STATE_DIR"])

import organizer as o                                          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


EBML = b"\x1a\x45\xdf\xa3" + b"A" * 1024


def setup():
    root = tempfile.mkdtemp(prefix="d1-", dir=BASE)
    os.makedirs(os.path.join(root, "media", "tv", ".keep"), exist_ok=True)
    o.DISKS[:] = [{"id": "d1", "root": root, "label": "d1"}]
    o.DISK_DL.clear(); o.DISK_DL["d1"] = os.path.join(root, "downloads")
    o.DISK_TEMP.clear(); o.DISK_TEMP["d1"] = os.path.join(root, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(root, "media", k)
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o.DL_DIR = os.path.join(root, "downloads")
    o.STATE_FILE = os.path.join(root, "organized.json")
    o.TRASH_DIR = os.path.join(root, ".trash")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._miss.clear()
    o.set_disk_walker(lambda roots: (
        {os.path.normpath(os.path.join(dp, f)) for r in roots
         for dp, _d, fs in os.walk(r) for f in fs}, []))
    o.lib_drop()
    return root


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").write(EBML)
    return path


def main():
    root = setup()
    pack = os.path.join(root, "downloads", "tv", "包甲")
    mkvid(os.path.join(pack, "包甲.S01E01.mkv"))
    mkvid(os.path.join(pack, "包甲.S01E02.mkv"))
    t0 = time.time() - 7200
    os.utime(pack, (t0, t0))
    rec = o.ingest_now(pack, "tv")
    check(isinstance(rec, dict) and rec.get("ok"), "先正常入库", rec)
    # ★ 回收/找漏这些通道都有 STALE_GRACE（180 秒）保护：刚写过的记录先不动。
    #   测试里把 ts 往前推，模拟「这条已经稳定入库一小时」。
    with o._lock:
        rec["ts"] = time.time() - 3600
        o._state["organized"][pack] = rec
        o._save_state()
    o._snap_refresh()
    base_ts = rec["ts"]
    tos = [f["to"] for f in rec["files"]]
    check(len(tos) == 2, "记录里有 2 个文件", len(tos))

    print()
    print("[1] 基线没变：整份写回照旧")
    rec2 = dict(rec, marker="fresh")
    out = o._store_entry(pack, rec2, base_ts)
    check(out.get("marker") == "fresh", "基线一致时用新记录覆盖", out.get("marker"))

    print()
    print("[2] 基线变了 + 旧记录里有一条已被别处摘掉 → 不许加回来（这正是 [3] 偶发红的签名）")
    # 模拟「别处」：reclaim 摘掉第一集（它的库内链接和源都删掉）
    os.remove(tos[0])
    items = [x for x in o.missing_files() if x.get("key") == pack]
    check(len(items) == 1, "回收通道看到 1 项", len(items))
    o.reclaim(pack, items, trash=True)
    now = o.get_entry(pack)
    check(len(now.get("files") or []) == 1, "回收后记录只剩 1 个文件", len(now.get("files") or []))
    stale = dict(rec)                      # 早先算好的那份（还带着两集）
    stale["files"] = list(rec["files"])
    o._store_entry(pack, stale, base_ts)   # 后写的一方用旧基线
    after = o.get_entry(pack)
    check(len(after.get("files") or []) == 1,
          "★ 旧基线写不进去（没有把已删那集加回来）", len(after.get("files") or []))
    check(not os.path.exists(tos[0]), "那集的库内链接仍然不存在")

    print()
    print("[3] 基线变了 + 新记录里有一条真的新文件 → 只并进它，不动其余")
    new_src = mkvid(os.path.join(pack, "包甲.S01E03.mkv"))
    new_to = os.path.join(os.path.dirname(tos[0]), "包甲 S01E03.mkv")
    os.link(new_src, new_to)
    fresh = dict(rec, files=list(rec["files"]) + [{"from": "包甲.S01E03.mkv", "to": new_to, "state": "ok"}])
    o._store_entry(pack, fresh, base_ts)
    merged = o.get_entry(pack)
    tos3 = [f["to"] for f in merged.get("files") or []]
    check(new_to in tos3, "新的那一集被并进来了", tos3)
    check(len(tos3) == 2, "总数 2（原本剩 1 + 新 1）", len(tos3))
    check(tos[0] not in tos3, "已删的那集仍然不在（旧基线里它有，也不许加回）")

    print()
    print("[4] 基线变了 + 新记录里那条其实不在盘上 → 一条都不并（宁缺勿错）")
    ghost = os.path.join(os.path.dirname(tos[0]), "幽灵.mkv")
    stale2 = dict(rec, files=list(rec["files"]) + [{"from": "幽灵.mkv", "to": ghost, "state": "ok"}])
    o._store_entry(pack, stale2, base_ts)
    final = o.get_entry(pack)
    check(ghost not in [f["to"] for f in final.get("files") or []],
          "盘上不存在的条目不会被写进台账")

    print()
    print("[5] 没有现存记录（第一次入库）→ 正常写入")
    pack2 = os.path.join(root, "downloads", "tv", "包乙")
    mkvid(os.path.join(pack2, "包乙.S01E01.mkv"))
    os.utime(pack2, (time.time() - 7200,) * 2)
    r2 = o.organize_entry(pack2, "tv")
    o._store_entry(pack2, r2, None)
    check(pack2 in o._state["organized"], "新记录写进去了")
    check(len(o._state["organized"][pack2]["files"]) == 1, "1 个文件")

    print()
    print("[6] ingest_now 用的是同一条规矩（产品路径）")
    before = len(o._state["organized"][pack]["files"])
    o.ingest_now(pack, "tv")
    check(len(o._state["organized"][pack]["files"]) >= before,
          "重复入库不会把已有的删掉", (before, len(o._state["organized"][pack]["files"])))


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
