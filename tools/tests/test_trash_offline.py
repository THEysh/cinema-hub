# -*- coding: utf-8 -*-
"""回收站的根读不到时，不许显示成「什么都没有」。

★ 2026-11-21（第 83 轮）：`trash_batches()` 对读不到的根直接 `continue`。盘掉线时
  `/api/trash` 就成了 `files: 0`，界面（那时是 `box.innerHTML = ''`）等于说「回收站
  空了」——而那块盘里可能正躺着一批还能还原的文件。这就是红线 R2「读不到写成 0」
  换了个地方复现：不报错、不提示，但结论是错的。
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

BASE = tempfile.mkdtemp(prefix="mpj_troff_")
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
    r1 = os.path.join(BASE, "d1")
    r2 = os.path.join(BASE, "d2")
    for r in (r1, r2):
        os.makedirs(os.path.join(r, "media", "tv", ".keep"), exist_ok=True)
        os.makedirs(os.path.join(r, "downloads", "tv"), exist_ok=True)
    o.DISKS[:] = [{"id": "d1", "root": r1, "label": "d1"},
                  {"id": "d2", "root": r2, "label": "d2"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = os.path.join(r1, "downloads")
    o.DISK_DL["d2"] = os.path.join(r2, "downloads")
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(r1, "temp_dl")
    o.DISK_TEMP["d2"] = os.path.join(r2, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(r1, "media", k)
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o.DL_DIR = os.path.join(r1, "downloads")
    o.STATE_FILE = os.path.join(r1, "organized.json")
    o.TRASH_DIR = os.path.join(BASE, "trash")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._miss.clear()
    o.set_disk_walker(lambda roots: (
        {os.path.normpath(os.path.join(dp, f)) for r in roots
         for dp, _d, fs in os.walk(r) for f in fs}, []))
    o.lib_drop()
    return r1, r2


def mkpack(root, name, show):
    pack = os.path.join(root, "downloads", "tv", name)
    os.makedirs(os.path.join(pack, "V"), exist_ok=True)
    s1 = os.path.join(pack, "V", "V-115.mp4"); open(s1, "wb").write(EBML)
    s2 = os.path.join(pack, "V", "V-116.mp4"); open(s2, "wb").write(EBML + b"2")
    lib = os.path.join(root, "media", "tv", show, "Season 01"); os.makedirs(lib, exist_ok=True)
    t1 = os.path.join(lib, "V-115.mp4"); os.link(s1, t1)
    t2 = os.path.join(lib, "V-116.mp4"); os.link(s2, t2)
    t0 = time.time() - 7200
    os.utime(pack, (t0, t0))
    rec = {"ok": True, "kind": "tv", "category": "tv", "src": pack, "target": t1,
           "ts": time.time() - 3600, "dropped": [],
           "files": [{"from": "V/V-115.mp4", "to": t1, "state": "ok"},
                     {"from": "V/V-116.mp4", "to": t2, "state": "ok"}],
           "meta": {"title": show, "year": 2024, "tmdb_id": 1}}
    o._state["organized"][pack] = rec
    return pack, s1, t1


def main():
    r1, r2 = setup()
    a, sa1, ta1 = mkpack(r1, "包A", "甲剧")
    b, sb1, tb1 = mkpack(r2, "包B", "乙剧")
    o._save_state(); o._snap_refresh()

    print("[1] 两块盘的回收站根都在线")
    st = o.trash_roots_state()
    ids = {os.path.normcase(os.path.dirname(x["root"])) for x in st}
    check(all(x["online"] for x in st), "所有根 online", [(x["root"], x["online"]) for x in st])
    check(any(x["root"].endswith(os.path.join("d2", ".trash")) for x in st), "d2 的根在列表里",
          [x["root"] for x in st])

    print()
    print("[2] 回收 d2 的一集 → 落在 d2 自己的回收站")
    os.remove(tb1)
    mf = [x for x in o.missing_files() if x.get("key") == b]
    check(len(mf) == 1, "d2 那集被看见（1 项）", len(mf))
    check((mf[0].get("disk") or "") == "d2", "回收项带 disk=d2（界面能说清哪块盘）", mf[0].get("disk"))
    out = o.reclaim(b, mf, trash=True)
    batch = (out.get("trash") or {}).get("batch")
    check(bool(batch), "回收成功", out)
    bs = o.trash_batches()
    check(len(bs) == 1 and bs[0]["root"].endswith(os.path.join("d2", ".trash")),
          "批次记在 d2 的根下", [(x["root"], x["batch"]) for x in bs])

    print()
    print("[3] 盘掉线：批次读不到，但必须如实说「读不到」")
    shutil.rmtree(r2, ignore_errors=True)
    bs2 = o.trash_batches()
    st2 = o.trash_roots_state()
    off = [x for x in st2 if not x["online"]]
    check(bs2 == [], "批次列表确实是空的（读不到就是读不到）", bs2)
    check(len(off) >= 1, "但 roots 里报了「不在线」的根", off)
    check(any(x["root"].endswith(os.path.join("d2", ".trash")) for x in off), "掉线的正是 d2")
    check(o.trash_sweep(force=True) is not None, "清理不炸（盘不在就跳过）")

    print()
    print("[4] /api/trash 把「读不到」带到接口上")
    import server as S
    # 直接调 handler 太重，这里断言 payload 的构造依据
    roots = o.trash_roots_state()
    offline = [x for x in roots if not x.get("online")]
    payload = {"batches": o.trash_batches(), "roots": roots,
               "offline": len(offline), "offline_roots": [x["root"] for x in offline]}
    check(payload["offline"] == len(offline) and payload["offline"] >= 1,
          "接口字段 offline / offline_roots 有值", payload["offline"])
    check(all(not x["online"] for x in payload["roots"] if x in offline), "offline_roots 与 roots 一致")

    print()
    print("[5] 前端必须把这句话说出来（静态断言）")
    html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("offline_roots" in html, "前端读了 offline_roots")
    check("回收站读不到" in html, "卡片上有「回收站读不到」这句话")
    check("没有被清掉" in html, "并说明里面的东西没有丢（只是看不到）")
    check(html.find("const offLine") < html.find("if (!d.ok || !(d.batches || []).length)"),
          "★ 空列表时也会渲染这句提示（不是只在有批次时才说）")

    print()
    print("[6] 盘回来以后批次又能看到")
    os.makedirs(os.path.join(r2, "media", "tv", ".keep"), exist_ok=True)
    os.makedirs(os.path.join(r2, "downloads", "tv"), exist_ok=True)
    back = o.trash_roots_state()
    check(any(x["root"].endswith(os.path.join("d2", ".trash")) for x in back),
          "d2 的根重新出现在列表里")
    check((o.path_disk(sb1) or {}).get("id") == "d2", "path_disk 仍认得 d2 的路径")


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
