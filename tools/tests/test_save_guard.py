# -*- coding: utf-8 -*-
"""台账写不进去的时候，破坏性操作不许动盘。

★ 2026-11-21（第 43 轮实测）：`ep_prune` 先删库内链接、再 `_save_state()`。盘满/权限/
  挂载异常时落盘静默失败，函数照样返回 ok=True —— 磁盘台账还是「2 个文件都在」，
  而盘上已经一个不剩。重启后读回来：target 全没了 → `_detect_stale` 判 gone →
  三向删除把**下载源和 qB 种子**一起清掉。用户什么都没做，种子自己消失了。

规矩（本文件钉住的）：
  1. 动手前先体检 `_save_ready()`：写不进去就当场拒绝，一个字节都不动；
  2. 真写失败了 `_save_after()` 要如实回 `saved=False` + 一句能照着做的话；
  3. 台账写不进去的时间窗里，自动通道（`_detect_stale` / `check_missing`）一律停手
     —— 删了记不住，重启后还会按同一份旧台账再删一次。
"""
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

BASE = tempfile.mkdtemp(prefix="mpj_sg_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"), "QB_URL": "http://127.0.0.1:1",
                   "PROWLARR_URL": "http://127.0.0.1:1", "JELLYFIN_URL": "http://127.0.0.1:1",
                   "TMDB_API_KEY": "", "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
                   # 这里测的是「台账写不进去时自动通道停手」，宽限期另测（test_gone_grace）
                   "GONE_GRACE_SEC": "0",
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
    o.KIND_DIRS.update({"tv": os.path.join(root, "media", "tv")})
    o.DL_DIR = os.path.join(root, "downloads")
    o.STATE_FILE = os.path.join(root, "organized.json")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._SAVE_FAIL.update({"at": 0.0, "file": "", "error": ""})
    o._pending_meta.clear()
    o.set_disk_walker(lambda roots: ({os.path.normpath(os.path.join(dp, f)) for r in roots
                                      for dp, _d, fs in os.walk(r) for f in fs}, []))
    o.lib_drop()
    pack = os.path.join(root, "downloads", "tv", "某剧.S01")
    os.makedirs(pack)
    for n in ("E01", "E02"):
        open(os.path.join(pack, "某剧.S01%s.mkv" % n), "wb").write(EBML)
    os.utime(pack, (time.time() - 7200,) * 2)
    o.ingest_now(pack, "tv")
    return root, pack, o.get_entry(pack) or {}


def broken_save():
    """让落盘必失败（模拟盘满），并把失败窗口打开。"""
    o._atomic_json = lambda path, obj: False
    o._SAVE_FAIL.update({"at": time.time(), "file": "organized.json",
                         "error": "OSError: [Errno 28] No space left on device"})


def main():
    root, pack, rec = setup()
    tos = [f["to"] for f in rec["files"]]
    check(len(tos) == 2 and all(os.path.exists(t) for t in tos), "前置：两集都入库了")

    print()
    print("[1] 正常时 `_save_ready()` 放行")
    ok, why = o._save_ready("测试")
    check(ok is True and why == "", "写得进去就放行")

    print()
    print("[2] 落盘坏掉时 `_save_ready()` 拦住，并说清后果")
    real = o._atomic_json
    broken_save()
    ok2, why2 = o._save_ready("按路径清理")
    check(ok2 is False, "拦住了")
    check("台账写不进去" in why2, "话术直接说台账", why2[:40])
    check("种子" in why2 and "重启" in why2, "把后果讲明白（重启后源和种子会被清）")

    print()
    print("[3] ★ ep_prune 一个字节都不动（这是本轮修的缺陷）")
    r = o.ep_prune(pack, tos)
    check(r.get("ok") is False, "返回失败", r.get("ok"))
    check(r.get("saved") is False, "明说没存下来")
    check(all(os.path.exists(t) for t in tos), "库内链接全都还在（没删）")
    check(len((o.get_entry(pack) or {}).get("files") or []) == 2, "记录没改")

    print()
    print("[4] ep_remove 同样被拦住")
    r2 = o.ep_remove(pack, ["某剧 S01E01.mkv"])
    check(r2.get("ok") is False and "台账写不进去" in (r2.get("error") or ""), "拦住并说明")
    check(all(os.path.exists(t) for t in tos), "链接还在")

    print()
    print("[5] ★ 自动通道停手：台账写不进去时不做失联判定")
    got = []
    o.set_stale_handler(lambda items: got.extend(items))
    o.STALE_GRACE = 0
    for t in tos:                      # 人为把库内链接删掉，制造「gone」的样子
        os.remove(t)
    (o.get_entry(pack) or {})["ts"] = time.time() - 7200
    o.check_stale()
    o.check_stale()
    check(got == [], "三向删除收到空（没有在台账坏着的时候删源）")

    print()
    print("[6] 落盘恢复后自动通道立刻能干活")
    o._atomic_json = real
    o._SAVE_FAIL.update({"at": 0.0, "file": "", "error": ""})
    check(o.save_health()["ok"] is True, "健康了")
    (o.get_entry(pack) or {})["ts"] = time.time() - 7200
    if hasattr(o, "_STALE_CONFIRM"):
        o._STALE_CONFIRM = 1            # 老版本要连判两轮才算数
    o.check_stale()
    o.check_stale()
    check(any(k == "某剧.S01" for k, _v in got), "该判的照旧判（不因为加护栏就永远不动）", got)

    print()
    print("[7] 正常路径不受影响：`_save_after()` 如实回 saved=True")
    root2, pack2, rec2 = setup()
    tos2 = [f["to"] for f in rec2["files"]]
    r3 = o.ep_prune(pack2, tos2)
    check(r3.get("ok") is True, "清理成功")
    check(r3.get("saved") is True, "并且写进了台账")
    check(all(not os.path.exists(t) for t in tos2), "文件确实删了")
    check("save_error" not in r3, "没有多余的错误话术")

    print()
    print("[8] 动手之后才坏：`saved=False` + 一句提醒（不谎称成功也不谎称失败）")
    root3, pack3, rec3 = setup()
    real2 = o._atomic_json
    calls = {"n": 0}

    def half(path, obj):
        # 第一次（动手前的体检）成功，之后全失败 → 盘上动了、台账没记住
        calls["n"] += 1
        if calls["n"] == 1:
            return real2(path, obj)
        return False
    o._atomic_json = half
    o._SAVE_FAIL.update({"at": 0.0})
    r4 = o.ep_remove(pack3, ["某剧 S01E01.mkv"])
    o._atomic_json = real2
    check(r4.get("ok") is True, "盘上确实动了 → 不说失败", r4.get("ok"))
    check(r4.get("saved") is False, "但明说没存进台账")
    check("重启后状态会不一致" in (r4.get("save_error") or ""), "给出提醒", (r4.get("save_error") or "")[:40])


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
