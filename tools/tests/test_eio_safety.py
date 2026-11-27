# -*- coding: utf-8 -*-
"""EIO 安全网：盘「读不了」时，任何一条删文件的通道都不许动手。

背景（2026-11-20 事故）：9p 挂载半死（能列目录、读文件 EIO），三向删除把
「读不到」当成「用户删了」，删掉 3 个种子（含 29 集）、摘空 8 条记录、
823 个库内视频变成「无人认领」。

这一组测试把**每个破坏性入口**都压一遍：

  [1] `_exists_soft()` 三态：读不了返回 None，绝不抛
  [2] `check_stale()`：读不全 → 整轮不判、不调删除回调
  [3] `sync_deletions()`：执行端复核，读不到不删种子
  [4] `reclaim()`：库侧读不了 → 不删源、不摘记录
  [5] `reclaim()`：源删不成（移不进回收站）→ 记录同样不摘
  [6] `ep_prune()`：库内文件读不了 → 这条不摘、如实回 errors
  [7] `delete_entries()`：读不了也不抛裸异常
"""
import os
import shutil
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="eio-")
os.environ.update({
    "STATE_DIR": os.path.join(TMP, "state"),
    "FINDER_DISKS": "/data",
    "QB_URL": "http://127.0.0.1:1",
    "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1",
    "JELLYFIN_API_KEY": "", "TMDB_API_KEY": "", "MTEAM_API_KEY": "",
    "FINDER_USER": "u", "FINDER_PASS": "p",
    "SETTLE_SECONDS": "0", "STALE_GRACE": "0", "RECLAIM_ON_DELETE": "1",
    "DELETE_ON_MEDIA_REMOVE": "1", "RECLAIM_SCAN_SEC": "10", "TRASH_DIR": os.path.join(TMP, ".trash"),
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)
sys.path.insert(0, TOOLS)

import organizer as o  # noqa: E402

FAILED = []


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


class Patch(object):
    def __init__(self, pairs):
        self.pairs, self.old = pairs, []

    def __enter__(self):
        for mod, name, val in self.pairs:
            self.old.append((mod, name, getattr(mod, name)))
            setattr(mod, name, val)
        return self

    def __exit__(self, *exc):
        for mod, name, val in reversed(self.old):
            setattr(mod, name, val)
        return False


# 用真实磁盘（临时目录）造一个包：下载区一份 + 库内一份硬链接
DL_ROOT = os.path.join(TMP, "downloads")
MEDIA_ROOT = os.path.join(TMP, "media")
PKG = os.path.join(DL_ROOT, "movies", "EIO片 (2026)")
LIBDIR = os.path.join(MEDIA_ROOT, "movies", "EIO片 (2026)")
os.makedirs(PKG, exist_ok=True)
os.makedirs(LIBDIR, exist_ok=True)
SRC = os.path.join(PKG, "EIO片 (2026).mkv")
LIB = os.path.join(LIBDIR, "EIO片 (2026).mkv")
with open(SRC, "wb") as fh:
    fh.write(b"\x1a\x45\xdf\xa3" + b"A" * 4096)
os.link(SRC, LIB)

BASE_REC = {
    "src": "EIO片 (2026)", "category": "movies", "kind": "movies", "ok": True,
    "ts": time.time() - 9999, "hash": "a" * 40, "dest": LIBDIR, "target": LIB,
    "files": [{"from": "EIO片 (2026).mkv", "to": LIB, "state": "ok", "size": 4100}],
}


def seed():
    o._load_state()
    o._snap_refresh()
    o._state["organized"] = {PKG: dict(BASE_REC)}
    o._save_state()
    o._snap_refresh()


def rec():
    return (o._state.get("organized") or {}).get(PKG)


def test_exists_soft():
    print("\n[1] _exists_soft：三态，读不了返回 None")
    check(o._exists_soft(SRC) is True, "[1] 真文件 → True")
    check(o._exists_soft(os.path.join(TMP, "nope.mkv")) is False, "[1] 不存在 → False")
    real = os.path.exists

    def boom(p):
        raise OSError(5, "Input/output error", p)

    with Patch([(o.os.path, "exists", boom)]):
        check(o._exists_soft(SRC) is None, "[1] OSError → None（不知道，别当不存在）")
    os.path.exists = real
    check(o._exists_soft("") is False, "[1] 空串 → False")


def test_check_stale_blind():
    print("\n[2] check_stale：读不全 → 整轮不判")
    seed()
    hits = []
    real_handler = o._stale_handler
    o._stale_handler = lambda items: hits.append(list(items))
    try:
        with Patch([(o, "_lib_blind", lambda: True),
                    (o, "_guard_warn", lambda msg: None)]):
            got = o.check_stale()
        check(got == [], "[2] 返回空（实际 %r）" % (got,))
        check(hits == [], "[2] 不调删除回调")
        check(os.path.exists(SRC) and os.path.exists(LIB), "[2] 两边文件都在")

        # 单条记录：target 读不了 → 不判 gone
        with Patch([(o, "_lib_blind", lambda: False),
                    (o, "_media_root_alive", lambda: True),
                    (o, "_disk_alive", lambda d: True),
                    (o, "lib_paths", lambda: None),
                    (o, "_exists_safe", lambda p, paths=None: None),
                    (o, "_org_items", lambda: [(PKG, dict(BASE_REC))]),
                    (o, "_src_alive", lambda k: True),
                    (o, "cats", lambda: []),
                    (o, "STALE_GRACE", 0)]):
            check(o._detect_stale() == {}, "[2] 单条 target 读不了 → 跳过，不判 gone")
    finally:
        o._stale_handler = real_handler


def test_sync_deletions_blind():
    print("\n[3] sync_deletions：执行端复核，读不到不删种子")
    import json
    import server

    calls = []

    class FakeQB(object):
        def delete_hashes(self, hashes, delete_files=False):
            calls.append(("delete", list(hashes), delete_files))
            return True

        def call(self, path, form=None, retry=True):
            if "torrents/info" in path:
                return json.dumps({"content_path": PKG, "save_path": DL_ROOT})
            return "{}"

    old = server.QB_CLIENT
    server.QB_CLIENT = FakeQB()
    try:
        seed()
        with Patch([(o, "_exists_soft", lambda p: None)]):
            server.sync_deletions([("EIO片 (2026)", "gone")])
        check(calls == [], "[3] 一次都没删（实际 %r）" % (calls,))
        check(os.path.exists(SRC), "[3] 源文件还在")
        check(rec() is not None, "[3] 记录还在")
    finally:
        server.QB_CLIENT = old


def test_reclaim_refuses():
    print("\n[4] reclaim：库侧读不了 → 不删源、不摘记录")
    seed()
    items = [{"to": LIB, "dl": SRC, "from": "EIO片 (2026).mkv", "size": 4100}]
    with Patch([(o, "_exists_soft", lambda p: None)]):
        res = o.reclaim("EIO片 (2026)", items)
    check(os.path.exists(SRC), "[4] 源文件没被删")
    check(res.get("ok") is False, "[4] 明确回「没做」（实际 ok=%r）" % (res.get("ok"),))
    check(rec() is not None and len(rec()["files"]) == 1, "[4] 记录一个文件都没摘")
    check("读不了" in str(res.get("error") or ""), "[4] 原因说清楚是「读不了」（%r）" % (res.get("error"),))

    print("\n[5] reclaim：源删不成（移不进回收站）→ 记录也不摘")
    seed()
    with Patch([(o, "_trash_put", lambda *a, **k: "")]):
        res2 = o.reclaim("EIO片 (2026)", items, trash=True)
    check(os.path.exists(SRC), "[5] 源文件还在")
    check(rec() is not None and len(rec()["files"]) == 1, "[5] 记录没被摘（不会变成无人认领）")


def test_ep_prune_refuses():
    print("\n[6] ep_prune：库内文件读不了 → 不摘、如实报错")
    seed()
    with Patch([(o, "_exists_soft", lambda p: None)]):
        res = o.ep_prune("EIO片 (2026)", [LIB])
    check(res.get("ok") is False, "[6] 不报成功（实际 %r）" % (res.get("ok"),))
    check(rec() is not None and len(rec()["files"]) == 1, "[6] 记录没被摘")
    check(os.path.exists(LIB), "[6] 库内文件也没动")


def test_delete_entries_no_bare_raise():
    print("\n[7] delete_entries：读不了也不抛裸异常")
    seed()
    try:
        with Patch([(o, "_exists_soft", lambda p: None)]):
            res = o.delete_entries(["EIO片 (2026)"], drop_files=True)
        check(isinstance(res, (dict, list, tuple)) or res is None,
              "[7] 返回可预期（%r）" % (type(res).__name__,))
    except OSError as exc:
        check(False, "[7] 抛了裸 OSError：%r" % (exc,))


def main():
    test_exists_soft()
    test_check_stale_blind()
    test_sync_deletions_blind()
    test_reclaim_refuses()
    test_ep_prune_refuses()
    test_delete_entries_no_bare_raise()
    shutil.rmtree(TMP, ignore_errors=True)
    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
