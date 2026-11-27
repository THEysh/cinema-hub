# -*- coding: utf-8 -*-
"""`pending_meta`（用户确认过的片名）的生命周期。

★ 2026-11-21（第 42 轮）：原来 `_organize_entry_impl` 一查到就 pop。可后面照样会失败
  （目标名被别人占着、建链接失败、写 nfo 出错），一失败用户确认过的片名就永久丢了 ——
  再点「重试入库」只能按文件名猜，落成 media/movies/<原名>.mkv 这种 Jellyfin 认不出来
  的平铺条目（实测：冲突那一次把 pending 吃空，第二次 naming=flat、meta 为空）。

  现在的规矩：**成功返回 rec 的那一刻才消费**；失败路径一律留着，下次重试还能用上。
  另外两件配套：`_lookup_meta()` 返回副本（调用方改返回值不该改到缓存），
  条目数有上限 `META_MAX`（失败会留条目，必须有个兜底）。
"""
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_pmeta_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
                   "FINDER_USER": "u", "FINDER_PASS": "p"})
os.makedirs(os.environ["STATE_DIR"])

import organizer as o                                          # noqa: E402

PASSED, FAILED = [], []
EBML = b"\x1a\x45\xdf\xa3" + b"A" * 2048


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def setup():
    root = tempfile.mkdtemp(prefix="d1-", dir=BASE)
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        os.makedirs(os.path.join(root, "media", k), exist_ok=True)
    open(os.path.join(root, "media", "movies", ".keep"), "w").write("x")
    o.DISKS[:] = [{"id": "d1", "root": root}]
    o.DISK_DL["d1"] = os.path.join(root, "downloads")
    o.DISK_TEMP["d1"] = os.path.join(root, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(root, "media", k)
    o.DL_DIR = os.path.join(root, "downloads")
    o.STATE_FILE = os.path.join(root, "organized.json")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._pending_meta.clear()
    o.set_disk_walker(lambda roots: ({os.path.normpath(os.path.join(dp, f)) for r in roots
                                      for dp, _d, fs in os.walk(r) for f in fs}, []))
    o.lib_drop()
    return root


def pack_with(root, name, sub, head=EBML):
    pack = os.path.join(root, "downloads", sub, name)
    os.makedirs(pack, exist_ok=True)
    src = os.path.join(pack, name + ".mkv")
    open(src, "wb").write(head)
    os.utime(pack, (time.time() - 7200,) * 2)
    return pack, src


def disk_keys():
    try:
        return set(json.load(open(o.META_FILE, encoding="utf-8")).keys())
    except (OSError, ValueError):
        return set()


def main():
    root = setup()

    print("[1] 魔数闸门拒收（一个文件都不合格）时，不许吃掉确认过的片名")
    pack1, src1 = pack_with(root, "PACKA.2024", "movies", head=b"\xde\xad\xbe\xef" * 400)
    o.set_pending_meta("PACKA.2024", {"title": "甲片", "year": 2024, "tmdb_id": 11, "kind": "movies"})
    r = o.ingest_now(pack1, "movies")
    check(not (r or {}).get("ok"), "这一轮没入库", (r or {}).get("error"))
    check("packa2024" in o._pending_meta, "内存里还留着")
    check("packa2024" in disk_keys(), "磁盘上也还留着")

    print()
    print("[2] ★ 目标名被别人占着（建链接冲突）时，同样不许吃 —— 这是本轮修的缺陷")
    pack2, src2 = pack_with(root, "PACKB.2024", "movies")
    tgt_dir = os.path.join(root, "media", "movies", "乙片 (2024)")
    os.makedirs(tgt_dir, exist_ok=True)
    taken = os.path.join(tgt_dir, "乙片 (2024).mkv")
    open(taken, "wb").write(EBML + b"Z" * 4096)            # 同名不同 inode
    o.set_pending_meta("PACKB.2024", {"title": "乙片", "year": 2024, "tmdb_id": 22, "kind": "movies"})
    r2 = o.ingest_now(pack2, "movies")
    check(not (r2 or {}).get("ok"), "这一轮失败了", (r2 or {}).get("error"))
    check("packb2024" in o._pending_meta, "★ 确认过的片名还在（以前会被吃空）")
    check("packb2024" in disk_keys(), "磁盘上也还在")
    check(open(taken, "rb").read()[:4] == EBML[:4] and os.path.getsize(taken) > 3000,
          "别人的文件没被顶掉")

    print()
    print("[3] 腾开位置后重试：用上确认的名字，并且成功后消费一次")
    os.remove(taken)
    r3 = o.ingest_now(pack2, "movies")
    rec = o.get_entry(pack2) or {}
    check((r3 or {}).get("ok") is True, "重试入库成功", (r3 or {}).get("error"))
    check((rec.get("meta") or {}).get("title") == "乙片", "记录用的是确认过的片名", rec.get("meta"))
    check(rec.get("naming") != "flat", "不是平铺条目", rec.get("naming"))
    check("packb2024" not in o._pending_meta, "内存里已消费")
    check("packb2024" not in disk_keys(), "磁盘上已消费（否则重启后会复活）")
    tgt = rec.get("target") or ""
    check("乙片 (2024)" in tgt, "落点用了确认的名字", tgt)

    print()
    print("[4] 已经消费过的条目再入库一次：不会把 meta 又加回来")
    o.ingest_now(pack2, "movies")
    check("packb2024" not in o._pending_meta, "仍然是空的")

    print()
    print("[5] `_lookup_meta()` 返回副本：调用方改返回值不许改到缓存")
    o.set_pending_meta("PACKC.2024", {"title": "丙片"})
    m, k = o._lookup_meta("PACKC.2024")
    m["title"] = "被调用方改了"
    check(o._pending_meta[k]["title"] == "丙片", "缓存没被改", o._pending_meta[k]["title"])
    check(o._lookup_meta("PACKC.2024")[0]["title"] == "丙片", "再查一次还是原值")

    print()
    print("[6] 条目数上限：失败会留条目，必须有兜底")
    o._pending_meta.clear()
    for i in range(o.META_MAX + 30):
        o.set_pending_meta("条目%d" % i, {"title": "T%d" % i})
    check(len(o._pending_meta) <= o.META_MAX, "不超过上限", len(o._pending_meta))
    check("条目0" not in o._pending_meta, "按插入顺序丢了最旧的")
    check(len(disk_keys()) <= o.META_MAX, "磁盘上也收住了", len(disk_keys()))
    last = "条目%d" % (o.META_MAX + 29)
    check(o._norm_key(last) in o._pending_meta, "最新的那条还在")

    print()
    print("[7] 失败留下的条目仍然能被后来的成功消费（重试路径闭环）")
    pack3, _ = pack_with(root, "PACKD.2024", "movies")
    o._pending_meta.clear()
    o.set_pending_meta("PACKD.2024", {"title": "丁片", "year": 2024, "tmdb_id": 44, "kind": "movies"})
    os.makedirs(os.path.join(root, "media", "movies", "丁片 (2024)"), exist_ok=True)
    open(os.path.join(root, "media", "movies", "丁片 (2024)", "丁片 (2024).mkv"), "wb").write(EBML + b"Q" * 4096)
    check(not (o.ingest_now(pack3, "movies") or {}).get("ok"), "第一次失败")
    check("packd2024" in o._pending_meta, "留着")
    os.remove(os.path.join(root, "media", "movies", "丁片 (2024)", "丁片 (2024).mkv"))
    check((o.ingest_now(pack3, "movies") or {}).get("ok") is True, "第二次成功")
    check("packd2024" not in o._pending_meta, "成功后消费掉")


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
