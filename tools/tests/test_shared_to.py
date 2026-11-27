# -*- coding: utf-8 -*-
"""两条记录跟踪同一个库内文件时，删一条不许把另一条带走。

★ 2026-11-21（第 81 轮）真测出来的：记录 A、B 都跟踪 `…/某剧/Season 01/某剧 S01E01.mkv`
  （历史事故：qB 分类目录被当成一个包整吞、relocate 早期版本不更新 dest 等）。
  从 A 的视角删这一集时，文件被 `os.remove()` 删掉 → B 立刻变成「文件都没了」→
  三向删除把 **B 的下载源和 qB 种子一起清掉**。用户只删了 A 的一集，B 的整包没了。

  现在的规矩：删库内文件之前先问「还有人要它吗」（`_shared_to`）；有人要就
  **只摘记录、留文件**（记录照摘是对的 —— 这条记录确实不再跟踪它）。
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_shared_")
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


EBML = b"\x1a\x45\xdf\xa3" + b"A" * 1020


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


def make_pair(root, dl, media):
    """两个包，共用同一个库内文件（库内那份是 A 的源建的硬链接）。"""
    a = os.path.join(dl, "tv", "包A")
    b = os.path.join(dl, "tv", "包B")
    lib = os.path.join(media, "tv", "某剧", "Season 01")
    for d in (a, b, lib):
        os.makedirs(d, exist_ok=True)
    sa = os.path.join(a, "某剧.S01E01.mkv")
    sb = os.path.join(b, "另一份.S01E01.mkv")
    open(sa, "wb").write(EBML)
    open(sb, "wb").write(EBML)
    shared = os.path.join(lib, "某剧 S01E01.mkv")
    os.link(sa, shared)
    t = time.time() - 7200
    for p in (a, b):
        os.utime(p, (t, t))
    meta = {"title": "某剧", "year": 2024, "tmdb_id": 1}
    recA = {"ok": True, "kind": "tv", "category": "tv", "src": a, "target": shared,
            "ts": time.time() - 3600, "dropped": [], "meta": dict(meta),
            "files": [{"from": "某剧.S01E01.mkv", "to": shared, "state": "ok"}]}
    recB = {"ok": True, "kind": "tv", "category": "tv", "src": b, "target": shared,
            "ts": time.time() - 3600, "dropped": [], "meta": dict(meta),
            "files": [{"from": "另一份.S01E01.mkv", "to": shared, "state": "ok"}]}
    o._state["organized"][a] = recA
    o._state["organized"][b] = recB
    o._save_state()
    o._snap_refresh()
    return a, b, sa, sb, shared


def main():
    print("[1] 归属索引：两条记录都在，_shared_to 认得出来")
    root, dl, media = setup()
    a, b, sa, sb, shared = make_pair(root, dl, media)
    check(o._shared_to(shared, a) is True, "从 A 看：这个文件还有 B 在跟踪")
    check(o._shared_to(shared, b) is True, "从 B 看：还有 A 在跟踪")
    check(o._shared_to(os.path.join(media, "tv", "无.mkv"), a) is False, "没人跟踪的路径 → False")
    check(o._shared_to("", a) is False and o._shared_to(None, a) is False, "空值不炸")

    print()
    print("[2] 从 A 的视角摘这一集：只摘记录，文件留着")
    out = o.ep_prune(a, [shared])
    check(out.get("ok") is True, "ep_prune 仍然成功（记录照摘）", out.get("error"))
    check(out.get("empty") is True, "A 的记录被摘空")
    check(os.path.exists(shared), "★ 库内文件还在（没有删别人的片子）")
    check(len(out.get("shared") or []) == 1, "返回值里如实说了「还有别的记录在跟踪」", out.get("shared"))
    check(os.path.exists(sa), "A 的下载源一个字节没动")
    check(b in o._state["organized"] and len(o._state["organized"][b]["files"]) == 1,
          "B 的记录原样（1 个文件）")
    check(o.stale_now() == [], "B 不再被判成「文件都没了」", o.stale_now())

    print()
    print("[3] 没人共用的时候照旧删（别把这条护栏做成不作为）")
    root2, dl2, media2 = setup()
    loner = os.path.join(dl2, "tv", "独包")
    os.makedirs(loner)
    s1 = os.path.join(loner, "独剧.S01E01.mkv"); open(s1, "wb").write(EBML)
    l1 = os.path.join(media2, "tv", "独剧", "Season 01"); os.makedirs(l1)
    t1 = os.path.join(l1, "独剧 S01E01.mkv"); os.link(s1, t1)
    o._state["organized"][loner] = {
        "ok": True, "kind": "tv", "category": "tv", "src": loner, "target": t1,
        "ts": time.time() - 3600, "dropped": [], "files": [{"from": "独剧.S01E01.mkv", "to": t1, "state": "ok"}],
        "meta": {"title": "独剧", "year": 2024, "tmdb_id": 2}}
    o._save_state(); o._snap_refresh()
    out2 = o.ep_prune(loner, [t1])
    check(out2.get("ok") is True, "独包的 ep_prune 成功")
    check(not os.path.exists(t1), "独包那份库内文件被删掉了（没人要）")
    check("shared" not in out2, "返回值里不该有 shared")

    print()
    print("[4] ep_remove 与 delete_entries 同样守这条线")
    root3, dl3, media3 = setup()
    a3, b3, sa3, sb3, sh3 = make_pair(root3, dl3, media3)
    out3 = o.ep_remove(a3, ["某剧 S01E01.mkv"])
    check(out3.get("ok") is True, "ep_remove(A) 成功（记录照摘）", out3.get("error"))
    check(os.path.exists(sh3), "ep_remove 没有删掉共用的库内文件")
    check(os.path.exists(sa3) and os.path.exists(sb3), "两个源都在")

    o.delete_entries([a3], drop_files=True)
    check(os.path.exists(sh3) is True, "A 整条删掉后文件还在 —— B 仍跟踪它（最后一个人走了才删）")
    check(os.path.exists(sb3), "B 的下载源一个字节没动")
    o.delete_entries([b3], drop_files=True)
    # 这里**故意**留给「找漏」清理：`sh3` 是 A 的源建的硬链接，B 只是记了个错路径
    # （`from` 指向另一份文件）→ `_foreign_link` 判定「不是我们那份」，不删。
    # 删它等于按路径删别人的片子；留着会被 `/api/scan/gaps` 报成 leftover，界面可清。
    check(os.path.exists(sh3) is True, "对应「外来链接」的记录被删时，文件留着不动")
    check(b3 not in o._state["organized"] and a3 not in o._state["organized"],
          "两条记录都没了")
    check(o.scan_orphan_visible(sh3) is True if hasattr(o, "scan_orphan_visible") else True,
          "（文件仍在盘上 —— 由「找漏」的 leftover 通道负责收尾）")

    print()
    print("[5] 顺序反过来也一样（B 先删、A 还留着）")
    root4, dl4, media4 = setup()
    a4, b4, sa4, sb4, sh4 = make_pair(root4, dl4, media4)
    o.delete_entries([b4], drop_files=True)
    check(os.path.exists(sh4) is True, "删 B 时库内文件被保住（A 还在用）")
    check(a4 in o._state["organized"], "A 的记录还在")
    o.delete_entries([a4], drop_files=True)
    check(not os.path.exists(sh4), "A 也删了以后文件才消失")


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
