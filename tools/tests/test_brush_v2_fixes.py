#!/usr/bin/env python3
"""Regression tests for Cinema Hub Brush v2 fixes:
1. candidates() annotates in_brush & recomputes fit/in_brush on cache hit
2. status() returns 0..100 progress, free_left_h, by, disk, and live keeps progress (downloading/ingesting)
3. add() returns friendly Chinese throttle error & exact GB quota error
4. BrushSection.tsx does NOT double-multiply progress (no 10000.0%) and draws dl/up chart colors accurately
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)

import organizer
import brush as B


FAILS = 0


def check(cond, msg):
    global FAILS
    if cond:
        print("  ✓", msg)
    else:
        print("  ✗ FAIL:", msg)
        FAILS += 1


class FakeQB:
    def __init__(self, brush_rows=None, keep_rows=None):
        self.brush_rows = brush_rows or []
        self.keep_rows = keep_rows or []

    def call(self, path, data=None):
        import json
        if "tag=brush" in path:
            return json.dumps(self.brush_rows)
        if "hashes=" in path:
            hs = set(path.split("hashes=", 1)[1].split("|"))
            all_rows = list(self.brush_rows) + list(self.keep_rows)
            return json.dumps([r for r in all_rows if r.get("hash") in hs])
        if path == "/api/v2/sync/maindata":
            return json.dumps({"server_state": {}, "torrents": {}})
        return "[]"

    def add_brush_file(self, *a, **k):
        return True

    def pause(self, *a, **k):
        return True


def main():
    tmp = tempfile.mkdtemp(prefix="mpj_brush_v2_")
    d1 = os.path.join(tmp, "d1")
    os.makedirs(d1, exist_ok=True)
    orig_disks = list(organizer.DISKS)
    orig_state_file = B.STATE_FILE
    orig_keep_file = B.KEEP_FILE
    try:
        organizer.DISKS[:] = [{"id": "d1", "root": d1, "label": "D1"}]
        B.STATE_FILE = os.path.join(tmp, "brush.json")
        B.KEEP_FILE = os.path.join(tmp, "brush_keep.json")
        B._cfg.clear()
        B._cfg.update(B.DEFAULTS)
        B._cfg["quota_ratio"] = 0.5
        B._state["items"].clear()
        B._keeps.clear()
        B._LAST_CAND.update({"ts": 0.0, "rows": []})
        B._MODE_CACHE.clear()
        B._MODE_ERR.clear()

        h1 = "a" * 40
        h2 = "b" * 40
        now = time.time()
        fqb = FakeQB(
            brush_rows=[
                {
                    "hash": h1,
                    "name": "Alpha.Movie",
                    "size": 20 * 1024 ** 3,
                    "progress": 1.0,
                    "uploaded": 5 * 1024 ** 3,
                    "upspeed": 1024 * 500,
                    "dlspeed": 0,
                    "ratio": 0.25,
                    "seeding_time": 7200,
                    "state": "uploading",
                }
            ],
            keep_rows=[
                {
                    "hash": h2,
                    "name": "Kept.Show",
                    "size": 30 * 1024 ** 3,
                    "progress": 0.456,
                    "state": "downloading",
                }
            ],
        )

        class MteamThrottled(Exception):
            pass

        def fake_search(mode, page, size):
            return [
                {
                    "id": "10001",
                    "name": "Alpha.Movie",
                    "smallDescr": "阿尔法电影 4K 中字",
                    "size": str(20 * 1024 ** 3),
                    "createdDate": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 1800)),
                    "status": {
                        "seeders": "3",
                        "leechers": "120",
                        "discount": "FREE",
                        "discountEndTime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now + 24 * 3600)),
                    },
                },
                {
                    "id": "10002",
                    "name": "Beta.Movie",
                    "smallDescr": "贝塔电影 2x免费",
                    "size": str(25 * 1024 ** 3),
                    "createdDate": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 1200)),
                    "status": {
                        "seeders": "2",
                        "leechers": "90",
                        "discount": "2XFREE",
                        "discountEndTime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now + 24 * 3600)),
                    },
                },
                {
                    "id": "10003",
                    "name": "Small.Great.Free.Movie.2025.1080p",
                    "smallDescr": "高分免费电影 1080p",
                    "size": str(5 * 1024 ** 3),
                    "createdDate": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 30 * 3600)),
                    "status": {
                        "seeders": "45",
                        "leechers": "6",
                        "discount": "FREE",
                        "discountEndTime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now + 48 * 3600)),
                    },
                },
            ]

        def fake_torrent(tid):
            raise MteamThrottled("請求過於頻繁")

        B.configure(fqb, fake_search, fake_torrent, throttle=lambda: (42.0, 2))

        print("[1] candidates() strict vs include_all + in_brush annotation + cache-hit refresh")
        cands = B.candidates(force=True)
        check(len(cands) == 2, f"strict mode returns 2 high-yield candidates ({len(cands)})")
        cands_all = B.candidates(force=False, include_all=True)
        check(len(cands_all) == 3, f"include_all mode includes 5GB free movie too ({len(cands_all)})")
        by_all = {c["tid"]: c for c in cands_all}
        check(by_all["10003"].get("strict") is False and by_all["10003"].get("small_descr") == "高分免费电影 1080p",
              "relaxed free item has strict=False and small_descr")
        check(all(c.get("in_brush") is False for c in cands), "none in_brush initially")

        B._state["items"][h1] = {
            "tid": "10001",
            "name": "Alpha.Movie",
            "size": 20 * 1024 ** 3,
            "save_path": os.path.join(d1, "brush", "Alpha.Movie"),
            "dir": os.path.join(d1, "brush"),
            "disk": "d1",
            "added": now - 600,
            "free_end": now + 3600 * 5.5,
            "mode": "normal",
            "by": "manual",
        }
        # Cache hit (force=False) MUST immediately mark tid=10001 as in_brush=True
        cands2 = B.candidates(force=False)
        by_tid = {c["tid"]: c for c in cands2}
        check(by_tid["10001"].get("in_brush") is True, "cache-hit candidate 10001 marked in_brush=True")
        check(by_tid["10002"].get("in_brush") is False, "cache-hit candidate 10002 still in_brush=False")

        print("[2] status() progress scale (0..100), free_left_h, and live keeps progress")
        B._keeps[h2] = {
            "hash": h2,
            "cat": "tv",
            "at": now - 300,
            "state": "downloading",
            "error": "",
            "name": "Kept.Show",
            "size": 30 * 1024 ** 3,
            "dest": os.path.join(d1, "downloads", "tv"),
            "at_state": now - 200,
            "tries": 0,
        }
        st = B.status()
        it1 = st["items"][0]
        check(it1["progress"] == 100.0, f"progress is 100.0 (not 10000): {it1['progress']}")
        check(it1["free_left_h"] is not None and 5.0 <= it1["free_left_h"] <= 6.0,
              f"free_left_h computed live: {it1['free_left_h']}")
        check(it1["by"] == "manual" and it1["disk"] == "d1", "by and disk included")
        kp = st["keeps"][0]
        check(kp["progress"] == 45.6, f"kept downloading torrent progress queried from qB: {kp['progress']}")

        print("[3] add() friendly throttle & duplicate error messages")
        ok_dup, msg_dup = B.add("10001")
        check(not ok_dup and "已经在刷" in msg_dup, f"duplicate returns clear message: {msg_dup}")
        ok_th, msg_th = B.add("10002")
        check(not ok_th and "限流" in msg_th and "42" in msg_th and "MteamThrottled" not in msg_th,
              f"throttle translated to friendly Chinese: {msg_th}")

        print("[4] Frontend BrushSection.tsx & api.ts static sanity checks")
        tsx = open(os.path.join(ROOT, "web", "src", "components", "admin", "BrushSection.tsx"), encoding="utf-8").read()
        api_ts = open(os.path.join(ROOT, "web", "src", "lib", "api.ts"), encoding="utf-8").read()
        check("(it.progress || 0) * 100" not in tsx, "no double *100 progress multiplication")
        check("clampPct(it.progress)" in tsx, "uses clampPct(it.progress)")
        check('toPath(1)} fill="none" stroke="#3B82F6"' in tsx and 'toPath(2)} fill="none" stroke="#10B981"' in tsx,
              "SpeedChart index 1=dl(blue), index 2=up(green)")
        check("obj.error || obj.msg" in api_ts, "apiFetch surfaces backend msg when error missing")
        check("api.brushKeep(hash, cat)" in tsx, "keep sends chosen category")
        check("api.brushGc(true)" in tsx and "api.brushGc(false)" in tsx, "gc supports preview + confirm cleanup")
        check("api.brushNetcheck" in tsx and "v2rayN" in tsx and "vmmemWSL" in tsx and "com.docker.backend.exe" in tsx,
              "UI integrates netcheck and 4-rule v2rayN TUN split-tunnel JSON guide (process + protocol + domain + ip)")
        check("streamMetaBatch" in tsx and "MediaDetailModal" in tsx and "poolScope" in tsx,
              "BrushSection integrates TMDB recognition, MediaDetailModal, and all/strict pool scope")
        check("TorrentFilesModal" in tsx and "qbtorrent:${it.hash}" in tsx and "mteam:${c.tid}" in tsx,
              "BrushSection integrates TorrentFilesModal for both active brush items and free candidates")
        check("setCandSentinelEl" in tsx, "BrushSection uses callback-ref IntersectionObserver for candidate pool")
        search_tsx = open(os.path.join(ROOT, "web", "src", "pages", "SearchPage.tsx"), encoding="utf-8").read()
        check("displayedUnits" in search_tsx and "setListSentinelEl" in search_tsx and "IntersectionObserver" in search_tsx,
              "SearchPage uses unified displayedUnits + callback-ref IntersectionObserver")
        check("metaSentinelRef" not in search_tsx and "tmdbQuota" not in search_tsx,
              "SearchPage removed fragile mid-list metaSentinelRef / tmdbQuota split")
        check("filterGroupRows" in search_tsx and "pickIntentRows" in search_tsx and "extractGroupVariantChips" in search_tsx,
              "SearchPage integrates flexible group filter, variant chips, and intent auto-checkboxes")

        print("[5] Proxy egress guard (netcheck + auto-pause/block + recovery)")
        orig_probe = B._probe_cf_trace
        try:
            B._NET_CACHE.update({"ok": False, "checked_at": 0.0, "ip": "", "loc": "", "colo": "", "target": "", "error": ""})
            B._cfg["proxy_guard"] = True
            B._cfg["expect_loc"] = "CN"
            # Simulate JP proxy egress
            B._probe_cf_trace = lambda host, sni="tracker.m-team.cc", timeout=5.0: {
                "ip": "154.36.178.154", "loc": "JP", "colo": "NRT"
            }
            nv_jp = B.netcheck(force=True)
            check(nv_jp["ok"] and nv_jp["loc"] == "JP" and nv_jp["proxy_suspect"] and nv_jp["guard_active"],
                  f"JP proxy triggers guard_active: {nv_jp}")
            # Warm cache hit MUST NOT deadlock on _NET_LOCK!
            nv_cached = B.netcheck(force=False)
            check(nv_cached["ok"] and nv_cached["loc"] == "JP" and nv_cached["guard_active"],
                  "netcheck(force=False) warm cache hit returns without deadlock")
            st_jp = B.status()
            check(st_jp["net"]["guard_active"] and st_jp["frozen"],
                  "status() returns live netcheck guard_active without blocking")
            ok_blk, msg_blk = B.add("10002")
            check(not ok_blk and "代理出口" in msg_blk and "154.36.178.154" in msg_blk,
                  f"add() blocked while on proxy: {msg_blk}")
            # Turning off proxy_guard allows bypass
            B.set_config({"proxy_guard": False})
            check(not B._proxy_blocked(), "proxy_guard=False disables blocking")
            B.set_config({"proxy_guard": True})
            check(B._proxy_blocked(), "proxy_guard=True re-enables blocking")
            # Simulate recovery to CN home broadband
            B._probe_cf_trace = lambda host, sni="tracker.m-team.cc", timeout=5.0: {
                "ip": "117.136.1.2", "loc": "CN", "colo": "HKG"
            }
            nv_cn = B.netcheck(force=True)
            check(nv_cn["ok"] and nv_cn["loc"] == "CN" and not nv_cn["proxy_suspect"] and not nv_cn["guard_active"],
                  f"CN direct clears guard_active: {nv_cn}")
            check(not B._proxy_blocked(), "CN direct unblocks brush")
        finally:
            B._probe_cf_trace = orig_probe
            B._NET_CACHE.update({"ok": False, "checked_at": 0.0, "ip": "", "loc": "", "colo": "", "target": "", "error": ""})
    finally:
        organizer.DISKS[:] = orig_disks
        B.STATE_FILE = orig_state_file
        B.KEEP_FILE = orig_keep_file

    print(f"\nResult: {'ALL PASSED' if FAILS == 0 else f'{FAILS} FAILED'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
