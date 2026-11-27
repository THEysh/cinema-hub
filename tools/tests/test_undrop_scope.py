# -*- coding: utf-8 -*-
"""还原 A 的批次，不许把 B 的 `dropped` 名单一起清掉。

★ 2026-11-21（第 82 轮）：`undrop_paths()` 只按「文件名」清所有记录。合集包里
  `V-115.mp4` 这种名字到处都是 —— 还原 A 的批次时，B 的 `dropped` 也被清空，
  于是用户在 B 里删过的那一集会被补扫**重新链回库**（qB 还在为它做种，等于
  「删了又回来了」）。现在从回收站清单行的 `src` 字段拿归属，只清那一条记录。
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_undrop_")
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
    dl = os.path.join(root, "downloads")
    media = os.path.join(root, "media")
    o.DISKS[:] = [{"id": "d1", "root": root, "label": "d1"}]
    o.DISK_DL.clear(); o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear(); o.DISK_TEMP["d1"] = os.path.join(root, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(media, k)
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(root, "organized.json")
    o.TRASH_DIR = os.path.join(root, ".trash")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._miss.clear()
    o.set_disk_walker(lambda roots: (
        {os.path.normpath(os.path.join(dp, f)) for r in roots
         for dp, _d, fs in os.walk(r) for f in fs}, []))
    o.lib_drop()
    open(os.path.join(media, "tv", ".keep"), "w").write("x")
    return root, dl, media


def mkvideo(path, payload=EBML):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").write(payload)


def make_two(dl, media):
    """A（两集，同名文件 V-115.mp4 在 A、B 里各有一份）+ B（一集同名）。"""
    pa = os.path.join(dl, "tv", "包A")
    pb = os.path.join(dl, "tv", "包B")
    la = os.path.join(media, "tv", "甲剧", "Season 01")
    lb = os.path.join(media, "tv", "乙剧", "Season 01")
    sa1 = os.path.join(pa, "V", "V-115.mp4"); mkvideo(sa1, EBML + b"a")
    sa2 = os.path.join(pa, "V", "V-116.mp4"); mkvideo(sa2)
    sb1 = os.path.join(pb, "V", "V-115.mp4"); mkvideo(sb1, EBML + b"b")
    for d in (la, lb):
        os.makedirs(d, exist_ok=True)
    ta1 = os.path.join(la, "V-115.mp4"); os.link(sa1, ta1)
    ta2 = os.path.join(la, "V-116.mp4"); os.link(sa2, ta2)
    tb1 = os.path.join(lb, "V-115.mp4"); os.link(sb1, tb1)
    t0 = time.time() - 7200
    for p in (pa, pb):
        os.utime(p, (t0, t0))
    o._state["organized"][pa] = {
        "ok": True, "kind": "tv", "category": "tv", "src": pa, "target": ta1,
        "ts": time.time() - 3600, "dropped": ["V-115.mp4"],
        "files": [{"from": "V/V-115.mp4", "to": ta1, "state": "ok"},
                  {"from": "V/V-116.mp4", "to": ta2, "state": "ok"}],
        "meta": {"title": "甲剧", "year": 2024, "tmdb_id": 1}}
    o._state["organized"][pb] = {
        "ok": True, "kind": "tv", "category": "tv", "src": pb, "target": tb1,
        "ts": time.time() - 3600, "dropped": ["V-115.mp4"],
        "files": [{"from": "V/V-115.mp4", "to": tb1, "state": "ok"}],
        "meta": {"title": "乙剧", "year": 2024, "tmdb_id": 2}}
    o._save_state(); o._snap_refresh()
    return pa, pb, sa1, sa2, sb1, ta1, ta2, tb1


def main():
    print("[1] 还原只清「这条记录」的 dropped")
    root, dl, media = setup()
    pa, pb, sa1, sa2, sb1, ta1, ta2, tb1 = make_two(dl, media)
    os.remove(ta1)          # 用户在 A 里删了这一集
    os.remove(tb1)          # 用户在 B 里也删了同名那一集（B 的源还在）
    mf = [x for x in o.missing_files() if x.get("key") == pa]
    check(len(mf) == 1, "只在 A 里看到 1 个可回收的文件", len(mf))
    out = o.reclaim(pa, mf, trash=True)
    batch = (out.get("trash") or {}).get("batch")
    check(out.get("ok") is True and batch, "回收进回收站成功", out)
    check("V-115.mp4" in (o._state["organized"][pb].get("dropped") or []),
          "B 的 dropped 仍然有这个名字（回收 A 不影响 B）")

    res = o.trash_restore(batch=batch)
    check(res.get("restored") == 1, "还原了 1 个文件", res.get("restored"))
    # 回收动的是**下载区那份**，还原也回到下载区；库内链接要等一次补扫才重建
    check(os.path.exists(sa1), "A 的下载源回到原位")
    check(open(sa1, "rb").read() == EBML + b"a", "内容逐字节一致（是原来那份）")
    o.organize_entry(pa, "tv")
    check(os.path.exists(ta1), "补扫之后库内链接重新建好")
    check(open(ta1, "rb").read() == EBML + b"a", "库内那份内容也对")
    check(o._state["organized"][pa].get("dropped") == [], "A 的 dropped 清空了（补扫会重新链回）")
    check(o._state["organized"][pb].get("dropped") == ["V-115.mp4"],
          "★ B 的 dropped 没被动（否则用户删过的集会自己回来）",
          o._state["organized"][pb].get("dropped"))

    print()
    print("[2] B 补扫时不会把那一集建回来")
    o.organize_entry(pb, "tv")
    check(not os.path.exists(tb1), "B 的库内文件仍然不存在（没有偷偷补链）")
    check(len(o._state["organized"][pb]["files"]) == 1, "B 的记录还是 1 个文件")

    print()
    print("[3] 老批次（清单行没有 src）退回旧行为：清所有同名")
    root2, dl2, media2 = setup()
    pa2, pb2, sa12, sa22, sb12, ta12, ta22, tb12 = make_two(dl2, media2)
    batch2 = o.trash_paths([sa12])              # trash_paths 写的是 {from,to,size}，没有 src
    check((batch2.get("moved") or 0) == 1, "trash_paths 挪走 1 个文件", batch2)
    res2 = o.trash_restore(batch=batch2.get("batch"))
    check(res2.get("restored") == 1, "照样能还原", res2)
    check(o._state["organized"][pb2].get("dropped") == [],
          "没有 src 的老批次按旧行为清（文档里写明的兼容口径）",
          o._state["organized"][pb2].get("dropped"))

    print()
    print("[4] only 参数本身")
    root3, dl3, media3 = setup()
    pa3, pb3, sa13, sa23, sb13, ta13, ta23, tb13 = make_two(dl3, media3)
    n = o.undrop_paths([ta13], only={pa3})
    check(n == 1, "只清 A 的 1 条", n)
    check(o._state["organized"][pa3].get("dropped") == [] and
          o._state["organized"][pb3].get("dropped") == ["V-115.mp4"],
          "A 清空、B 保留")
    o.undrop_paths([ta13])                      # 不给 only
    check(o._state["organized"][pb3].get("dropped") == [],
          "不给 only 时清所有同名（兼容旧调用）")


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
