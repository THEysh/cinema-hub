#!/usr/bin/env python3
"""订阅模块（tools/subscribe.py）单元测试。"""

import os
import sys
import tempfile
import time
import unittest

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import subscribe  # noqa: E402


class TestSubscribe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        subscribe.STATE_DIR = self.tmp.name
        subscribe.SUBS_FILE = os.path.join(self.tmp.name, "subscriptions.json")
        subscribe.TOMBSTONE_FILE = os.path.join(self.tmp.name, "sub_tombstones.json")
        subscribe.LOGS_FILE = os.path.join(self.tmp.name, "sub_logs.json")
        subscribe.MAX_SUBS = 100
        subscribe.TOKEN_BUCKET = subscribe.MteamTokenBucket()
        subscribe._KW_CACHE.clear()
        subscribe._FEED_STATE.update({
            "last_run_at": 0.0, "next_run_at": 0.0,
            "max_tid_normal": 0, "max_tid_adult": 0,
            "last_rows_normal": 0, "last_rows_adult": 0,
            "last_hits": 0, "last_error": "",
        })
        subscribe.load_state(force=True)
        subscribe.configure(
            mteam_latest=None,
            search_source=lambda src, q: [],
            add_torrent=lambda p: {"ok": True, "hash": "abc123", "cat_key": "movies"},
            qb_hashes=lambda: set(),
            ledger_hashes=lambda: set(),
            throttle_state=lambda: (0.0, 0),
            req_stats=lambda w=600.0: {"n": 0, "per_min": 0.0},
            disk_choices=lambda: {"disks": [{"id": "d1", "label": "D1", "free": 500 * 1024**3, "online": True, "writable": True, "is_default": True}], "default": "d1"},
            tmdb_enrich=None,
            local_owned=None,
            qb_info=None,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_token_bucket_channels_and_total(self):
        tb = subscribe.MteamTokenBucket(total=15, manual=4, feed=3, kw=8, window=60.0)
        t0 = 1000.0
        for _ in range(4):
            self.assertTrue(tb.try_acquire("manual", t0)[0])
        self.assertFalse(tb.try_acquire("manual", t0)[0])
        for _ in range(3):
            self.assertTrue(tb.try_acquire("feed", t0)[0])
        self.assertFalse(tb.try_acquire("feed", t0)[0])
        for _ in range(8):
            self.assertTrue(tb.try_acquire("kw", t0)[0])
        self.assertFalse(tb.try_acquire("kw", t0)[0])
        # After 61s window expires
        self.assertTrue(tb.try_acquire("kw", t0 + 61.0)[0])

    def test_prowlarr_does_not_consume_mteam_bucket(self):
        called = []
        subscribe.configure(search_source=lambda src, q: (called.append(src) or []))
        subscribe._search_one_source("3", "test", channel="kw", use_cache=False)
        subscribe._search_one_source("dmhy", "test", channel="kw", use_cache=False)
        snap = subscribe.TOKEN_BUCKET.snapshot()
        self.assertEqual(snap["total_used"], 0)
        self.assertEqual(called, ["3", "dmhy"])

    def test_imdb_match_and_small_descr_and_filters(self):
        res, code = subscribe.create_sub({
            "target": {
                "tmdb_id": 100, "imdb_id": "tt1234567", "type": "movie",
                "title": "沙丘2", "year": 2024, "aliases": ["Dune Part Two"],
            },
            "dest": {"disk": "d1", "cat_key": "movies", "cat_path": "movies"},
            "sources": ["mteam"],
            "rule": {"res": ["2160p"], "subtitle": "zh", "subtitle_loose": False, "exclude": ["CAM"]},
        })
        self.assertEqual(code, 201)
        sub = res["item"]

        # Exact IMDb match with official subtitle + standard=6 (2160p)
        row_ok = {
            "title": "Some.Weird.Release.Name.UHD",
            "small_descr": "",
            "imdb": "tt1234567",
            "standard": "6",
            "sub_official": True,
            "sub_label": "中字（站内标）",
            "size_bytes": 15 * 1024**3,
            "seeders": 40,
            "free": True,
            "url": "mteam:9001",
            "key": "mt:9001",
            "source": "馒头",
        }
        ev = subscribe.evaluate_candidate(row_ok, sub)
        self.assertEqual(ev["decision"], "download")
        self.assertIn("IMDb", ev["match_reason"])

        # Mismatched IMDb rejected even if title matches
        row_wrong_imdb = dict(row_ok, title="沙丘2 2024 2160p", imdb="tt9999999")
        ev2 = subscribe.evaluate_candidate(row_wrong_imdb, sub)
        self.assertEqual(ev2["decision"], "skip")
        self.assertIn("IMDb", ev2["reason"])

        # Strict subtitle_loose=False rejects non-official keyword on M-Team
        row_kw_sub = dict(row_ok, sub_official=False, sub_label="中字", title="沙丘2 中字 2160p")
        ev3 = subscribe.evaluate_candidate(row_kw_sub, sub)
        self.assertEqual(ev3["decision"], "skip")
        self.assertIn("官方中字", ev3["reason"])

    def test_start_episode_auto_and_backfill(self):
        subscribe.configure(tmdb_enrich=lambda tid, kind, sn: {
            "total_episodes": 12,
            "aired_episodes": 5,
            "air_dates": {"5": "2026-12-01", "6": "2026-12-08"},
            "tv_status": "Returning Series",
        })
        res, _ = subscribe.create_sub({
            "target": {"tmdb_id": 200, "type": "tv", "title": "示例番剧", "season": 1},
            "rule": {"backfill": False},
        })
        self.assertEqual(res["item"]["rule"]["start_episode"], 6)

        res2, _ = subscribe.create_sub({
            "target": {"tmdb_id": 201, "type": "tv", "title": "示例番剧2", "season": 1},
            "rule": {"backfill": True},
        })
        self.assertEqual(res2["item"]["rule"]["start_episode"], 1)

    def test_triple_dedup_and_tombstone_and_done(self):
        added = []
        row = {
            "title": "测试电影 2025 2160p 中字",
            "size_bytes": 8 * 1024**3,
            "seeders": 20,
            "free": True,
            "url": "mteam:5001",
            "key": "mt:5001",
            "info_hash": "deadbeef1234",
            "source": "馒头",
            "sub_official": True,
        }
        subscribe.configure(
            search_source=lambda src, q: [row],
            add_torrent=lambda p: (added.append(p) or {"ok": True, "hash": "deadbeef1234", "cat_key": "movies"}),
        )
        res, _ = subscribe.create_sub({
            "target": {"type": "movie", "title": "测试电影", "year": 2025},
            "sources": ["mteam"],
            "rule": {"res": ["2160p"], "subtitle": "zh"},
        })
        sid = res["item"]["id"]
        chk = subscribe.run_check_for_sub(sid, dryrun=False, channel="manual")
        self.assertTrue(chk["ok"])
        self.assertEqual(len(chk["grabbed"]), 1)
        self.assertEqual(len(added), 1)
        self.assertTrue(subscribe.get_sub(sid)["state"]["done"])

        # Delete sub → tombstone prevents re-downloading same torrent in a new sub
        subscribe.delete_sub(sid)
        res2, _ = subscribe.create_sub({
            "target": {"type": "movie", "title": "测试电影", "year": 2025},
            "sources": ["mteam"],
            "rule": {"res": ["2160p"], "subtitle": "zh"},
        })
        dry = subscribe.run_check_for_sub(res2["item"]["id"], dryrun=True, channel="manual")
        self.assertEqual(dry["would_download"], 0)
        self.assertIn("历史记录", dry["items"][0]["reason"])

    def test_disk_full_pauses_sub_without_switching(self):
        subscribe.configure(
            disk_choices=lambda: {"disks": [
                {"id": "d1", "label": "D1", "free": 1 * 1024**3, "online": True, "writable": True},
                {"id": "d2", "label": "D2", "free": 900 * 1024**3, "online": True, "writable": True},
            ], "default": "d1"},
            search_source=lambda src, q: [{
                "title": "大电影 2025 2160p 中字",
                "size_bytes": 20 * 1024**3,
                "seeders": 50,
                "url": "mteam:7001",
                "key": "mt:7001",
                "source": "馒头",
                "sub_official": True,
            }],
        )
        res, _ = subscribe.create_sub({
            "target": {"type": "movie", "title": "大电影", "year": 2025},
            "dest": {"disk": "d1", "cat_key": "movies", "cat_path": "movies"},
            "sources": ["mteam"],
            "rule": {"res": ["2160p"]},
        })
        sid = res["item"]["id"]
        chk = subscribe.run_check_for_sub(sid, dryrun=False, channel="manual")
        self.assertEqual(len(chk["grabbed"]), 0)
        sub = subscribe.get_sub(sid)
        self.assertFalse(sub["enabled"])
        self.assertTrue(sub["state"]["disk_paused"])

    def test_feed_polls_adult_only_when_subscribed(self):
        polled_modes = []
        subscribe.configure(
            mteam_latest=lambda mode, page, size: (polled_modes.append(mode) or []),
        )
        subscribe.create_sub({
            "target": {"type": "movie", "title": "普通电影"},
            "sources": ["mteam"],
        })
        subscribe._poll_mteam_feed()
        self.assertEqual(polled_modes, ["normal"])

        polled_modes.clear()
        subscribe.create_sub({
            "target": {"type": "movie", "title": "成人测试"},
            "sources": ["mteam_adult"],
        })
        subscribe._poll_mteam_feed()
        self.assertEqual(polled_modes, ["normal", "adult"])

    def test_max_subs_limit(self):
        subscribe.MAX_SUBS = 2
        self.assertEqual(subscribe.create_sub({"target": {"type": "movie", "title": "A"}})[1], 201)
        self.assertEqual(subscribe.create_sub({"target": {"type": "movie", "title": "B"}})[1], 201)
        out, code = subscribe.create_sub({"target": {"type": "movie", "title": "C"}})
        self.assertEqual(code, 400)
        self.assertIn("上限", out["error"])

    def test_local_owned_skips_existing_episodes_and_grabs_next(self):
        added = []
        subscribe.configure(
            local_owned=lambda tid, k, sn, t, al: {"owned": True, "episodes": [200, 201]},
            search_source=lambda src, q: [
                {"title": "凡人修仙传 S01E200 2160p 中字", "url": "mteam:8200", "key": "mt:8200", "source": "馒头", "sub_official": True, "seeders": 30},
                {"title": "凡人修仙传 S01E201 2160p 中字", "url": "mteam:8201", "key": "mt:8201", "source": "馒头", "sub_official": True, "seeders": 30},
                {"title": "凡人修仙传 S01E202 2160p 中字", "url": "mteam:8202", "key": "mt:8202", "source": "馒头", "sub_official": True, "seeders": 30},
            ],
            add_torrent=lambda p: (added.append(p["name"]) or {"ok": True, "hash": "h202", "cat_key": "tv"}),
        )
        res, code = subscribe.create_sub({
            "target": {"tmdb_id": 106449, "type": "tv", "title": "凡人修仙传", "season": 1},
            "sources": ["mteam"],
            "rule": {"res": ["2160p"], "subtitle": "zh", "start_episode": 200},
        })
        self.assertEqual(code, 201)
        sid = res["item"]["id"]

        dry = subscribe.run_check_for_sub(sid, dryrun=True, channel="manual")
        self.assertEqual(dry["would_download"], 1)
        by_ep = {it["ep_start"]: it for it in dry["items"]}
        self.assertIn("本地片库已有", by_ep[200]["reason"])
        self.assertIn("本地片库已有", by_ep[201]["reason"])
        self.assertEqual(by_ep[202]["decision"], "download")

        chk = subscribe.run_check_for_sub(sid, dryrun=False, channel="manual")
        self.assertEqual(len(chk["grabbed"]), 1)
        self.assertIn("S01E202", added[0])

    def test_picks_highest_seeders_in_check_and_feed(self):
        added = []
        # 同一集有 3 个达标候选：做种 5（Free）、做种 120（非 Free）、做种 40 → 应选做种 120 的！
        rows = [
            {"title": "凡人修仙传 S01E203 2160p 中字 GroupA", "url": "mteam:9101", "key": "mt:9101", "source": "馒头", "sub_official": True, "free": True, "seeders": 5},
            {"title": "凡人修仙传 S01E203 2160p 中字 GroupB", "url": "mteam:9102", "key": "mt:9102", "source": "馒头", "sub_official": True, "free": False, "seeders": 120},
            {"title": "凡人修仙传 S01E203 2160p 中字 GroupC", "url": "mteam:9103", "key": "mt:9103", "source": "馒头", "sub_official": True, "free": True, "seeders": 40},
        ]
        subscribe.configure(
            search_source=lambda src, q: rows,
            mteam_latest=lambda mode, pg, sz: rows,
            add_torrent=lambda p: (added.append(p["name"]) or {"ok": True, "hash": "h203", "cat_key": "tv"}),
        )
        res, _ = subscribe.create_sub({
            "target": {"tmdb_id": 106449, "type": "tv", "title": "凡人修仙传", "season": 1},
            "sources": ["mteam"],
            "rule": {"res": ["2160p"], "subtitle": "zh", "start_episode": 203},
        })
        sid = res["item"]["id"]

        # 试运行应只标 1 条「会下载」（做种 120），其余 2 条标「同集已有做种数更多的版本」
        dry = subscribe.run_check_for_sub(sid, dryrun=True, channel="manual")
        self.assertEqual(dry["would_download"], 1)
        self.assertIn("GroupB", dry["items"][0]["title"])
        self.assertEqual(dry["items"][0]["decision"], "download")
        self.assertIn("做种数更多", dry["items"][1]["reason"])

        # 最新列表通道同样应先分组排序，只下做种 120 的 GroupB
        subscribe._poll_mteam_feed()
        self.assertEqual(len(added), 1)
        self.assertIn("GroupB", added[0])

    def test_all_season_mode_and_no_pack_misgrab(self):
        rows = [
            {"title": "One Piece 1999 S01 Complete 1080p 中字", "imdb": "tt0388629", "url": "mteam:9201", "key": "mt:9201", "source": "馒头", "sub_official": True, "seeders": 26},
            {"title": "One Piece 1999 S22E1118 2160p 中字", "imdb": "tt0388629", "url": "mteam:9202", "key": "mt:9202", "source": "馒头", "sub_official": True, "seeders": 60},
            {"title": "One Piece 1999 S23E1166 2160p 中字", "imdb": "tt0388629", "url": "mteam:9203", "key": "mt:9203", "source": "馒头", "sub_official": True, "seeders": 80},
        ]
        subscribe.configure(
            search_source=lambda src, q: rows,
            local_owned=lambda tid, k, sn, t, al: {"owned": True, "episodes": [1118]},
        )
        res, code = subscribe.create_sub({
            "target": {"tmdb_id": 37854, "imdb_id": "tt0388629", "type": "tv", "title": "航海王", "season": None},
            "sources": ["mteam"],
            "rule": {"res": ["2160p", "1080p"], "subtitle": "zh", "start_episode": 1100},
        })
        self.assertEqual(code, 201)
        self.assertIsNone(res["item"]["target"]["season"])

        dry = subscribe.run_check_for_sub(res["item"]["id"], dryrun=True, channel="manual")
        self.assertEqual(dry["would_download"], 1)
        by_url = {it["url"]: it for it in dry["items"]}
        self.assertEqual(by_url["mteam:9201"]["decision"], "skip")
        self.assertIn("整季包", by_url["mteam:9201"]["reason"])
        self.assertEqual(by_url["mteam:9202"]["decision"], "skip")
        self.assertIn("本地片库已有", by_url["mteam:9202"]["reason"])
        self.assertEqual(by_url["mteam:9203"]["decision"], "download")

    def test_reconcile_abandoned_qb_and_deleted_movie(self):
        # 1. 剧集第 10 集被订阅加入 qB 后，用户在 qB 删除（放弃下载）
        old_iso = subscribe._iso_from_ts(time.time() - 300)
        res, _ = subscribe.create_sub({
            "target": {"type": "tv", "title": "示例剧集", "season": None},
            "rule": {"start_episode": 10},
        })
        sid = res["item"]["id"]
        with subscribe._LOCK:
            subscribe._SUBS[sid]["state"]["episodes"]["10"] = {
                "got": "2160p/zh", "hash": "dead_hash_1", "title": "示例剧集 E10 Bad", "at": old_iso,
            }
            subscribe._SUBS[sid]["state"]["grabbed"].append({
                "hash": "dead_hash_1", "key": "mt:1001", "name": "示例剧集 E10 Bad", "ep": "E10", "at": old_iso,
            })

        # qB 离线（返回 None）时绝不误清理
        subscribe.configure(qb_hashes=lambda: None, local_owned=lambda *a: {"owned": False, "episodes": []})
        sub_offline = subscribe.get_sub(sid)
        self.assertIn("10", sub_offline["state"]["episodes"])

        # qB 在线且该种子已不在 qB 也不在片库 → 清理 episodes['10'] 并标 grabbed 为 removed
        subscribe.configure(qb_hashes=lambda: set(), local_owned=lambda *a: {"owned": False, "episodes": []})
        sub_after = subscribe.get_sub(sid)
        self.assertNotIn("10", sub_after["state"]["episodes"])
        self.assertEqual(sub_after["state"]["grabbed"][0]["status"], "removed")

        # 2. 电影删库 + qB 无任务 → done 重置为 False
        mres, _ = subscribe.create_sub({"target": {"type": "movie", "title": "测试电影"}})
        msid = mres["item"]["id"]
        with subscribe._LOCK:
            subscribe._SUBS[msid]["state"]["done"] = True
            subscribe._SUBS[msid]["state"]["grabbed"].append({
                "hash": "movie_h1", "key": "mt:2001", "name": "测试电影 2160p", "at": old_iso,
            })
        msub = subscribe.get_sub(msid)
        self.assertFalse(msub["state"]["done"])
        self.assertEqual(msub["state"]["grabbed"][0]["status"], "removed")

    def test_rich_qb_states_and_instant_delete_notify(self):
        now_iso = subscribe._now_iso()
        res, _ = subscribe.create_sub({
            "target": {"type": "tv", "title": "进度测试剧", "season": None},
            "rule": {"start_episode": 1},
        })
        sid = res["item"]["id"]
        with subscribe._LOCK:
            eps = subscribe._SUBS[sid]["state"]["episodes"]
            eps["1"] = {"got": "2160p/zh", "hash": "h_dl", "title": "E01", "at": now_iso}
            eps["2"] = {"got": "2160p/zh", "hash": "h_pause", "title": "E02", "at": now_iso}
            eps["3"] = {"got": "2160p/zh", "hash": "h_done", "title": "E03", "at": now_iso}
            eps["4"] = {"got": "2160p/zh", "hash": "h_err", "title": "E04", "at": now_iso}
            subscribe._SUBS[sid]["state"]["grabbed"].append({
                "hash": "h_dl", "key": "mt:1", "name": "E01", "ep": "E01", "at": now_iso,
            })

        subscribe.configure(
            qb_info=lambda: {
                "h_dl": {"progress": 0.68, "state": "downloading", "dlspeed": 5000000},
                "h_pause": {"progress": 0.25, "state": "pausedDL", "dlspeed": 0},
                "h_done": {"progress": 1.0, "state": "stalledUP", "dlspeed": 0},
                "h_err": {"progress": 0.1, "state": "error", "dlspeed": 0},
            },
            local_owned=lambda *a: {"owned": False, "episodes": []},
        )
        sub = subscribe.get_sub(sid)
        self.assertEqual(sub["ep_qb"]["1"]["label"], "68%")
        self.assertEqual(sub["ep_qb"]["2"]["status"], "paused")
        self.assertEqual(sub["ep_qb"]["3"]["status"], "pending_organize")
        self.assertEqual(sub["ep_qb"]["3"]["label"], "待入库")
        self.assertEqual(sub["ep_qb"]["4"]["status"], "error")
        self.assertEqual(sub["state"]["grabbed"][0]["qb_label"], "68%")

        # 刚入队不到 120s 时主动删种 → notify_qb_deleted 跳过宽限期立即生效
        qb_mock = {
            "h_pause": {"progress": 0.25, "state": "pausedDL", "dlspeed": 0},
            "h_done": {"progress": 1.0, "state": "stalledUP", "dlspeed": 0},
            "h_err": {"progress": 0.1, "state": "error", "dlspeed": 0},
        }
        subscribe.configure(qb_info=lambda: qb_mock)
        touched = subscribe.notify_qb_deleted(["h_dl"])
        self.assertEqual(touched, 1)
        sub2 = subscribe.get_sub(sid)
        self.assertNotIn("1", sub2["state"]["episodes"])
        self.assertEqual(sub2["state"]["grabbed"][0]["status"], "removed")

    def test_periodic_tmdb_refresh_updates_episodes(self):
        calls = []
        subscribe.configure(tmdb_enrich=lambda tid, k, sn: (calls.append(tid) or {
            "total_episodes": 220, "aired_episodes": 210, "tv_status": "Returning Series",
        }))
        res, _ = subscribe.create_sub({
            "target": {"tmdb_id": 106449, "type": "tv", "title": "凡人修仙传"},
            "rule": {"start_episode": 200},
        })
        sid = res["item"]["id"]
        self.assertEqual(len(calls), 1)
        # 未超 24h 时不重复拉 TMDB
        subscribe._maybe_refresh_tmdb_for_sub(sid, max_age_sec=86400.0)
        self.assertEqual(len(calls), 1)
        # 模拟超过 24h → 自动刷新总集数
        with subscribe._LOCK:
            subscribe._SUBS[sid]["target"]["tmdb_refreshed_at"] = subscribe._iso_from_ts(time.time() - 90000)
        subscribe.configure(tmdb_enrich=lambda tid, k, sn: (calls.append(tid) or {
            "total_episodes": 230, "aired_episodes": 215, "tv_status": "Returning Series",
        }))
        subscribe._maybe_refresh_tmdb_for_sub(sid, max_age_sec=86400.0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(subscribe.get_sub(sid)["target"]["total_episodes"], 230)

    def test_imdb_direct_search_and_gap_ep_backfill(self):
        queries = []

        def fake_search(src, q, imdb=None):
            queries.append((src, q, imdb))
            if imdb == "tt0388629" and q == "1157":
                return [{
                    "title": "One Piece 1999 S23E1157 2160p 中字",
                    "imdb": "tt0388629", "url": "mteam:9557", "key": "mt:9557",
                    "source": "馒头", "sub_official": True, "seeders": 29,
                }]
            return []

        added = []
        subscribe.configure(
            search_source=fake_search,
            local_owned=lambda *a: {"owned": True, "episodes": [1156, 1158]},
            add_torrent=lambda p: (added.append(p["name"]) or {"ok": True, "hash": "h1157", "cat_key": "tv"}),
        )
        res, _ = subscribe.create_sub({
            "target": {"tmdb_id": 37854, "imdb_id": "tt0388629", "type": "tv", "title": "航海王", "season": None, "aired_episodes": 1158},
            "sources": ["mteam"],
            "rule": {"res": ["2160p"], "subtitle": "zh", "start_episode": 1156},
        })
        sid = res["item"]["id"]

        # 手动检查：先走 imdb="" 直搜无命中，自动补查缺集 E1157 并成功加种！
        chk = subscribe.run_check_for_sub(sid, dryrun=False, channel="manual")
        self.assertTrue(chk["ok"])
        self.assertEqual(queries, [("mteam", "", "tt0388629"), ("mteam", "1157", "tt0388629")])
        self.assertEqual(len(chk["grabbed"]), 1)
        self.assertIn("S23E1157", added[0])

    def test_schedule_interval_and_realtime_update_reschedule(self):
        res, _ = subscribe.create_sub({
            "target": {"type": "tv", "title": "凡人修仙传", "tv_status": "Returning Series"},
            "schedule": {"hot_interval_min": 60},
        })
        sid = res["item"]["id"]
        sub = subscribe.get_sub(sid)
        # 温档绝不能短于用户设定的 60 分钟
        self.assertEqual(subscribe._tier_interval_sec(sub, "hot"), 3600.0)
        self.assertEqual(subscribe._tier_interval_sec(sub, "warm"), 3600.0)
        self.assertEqual(subscribe._tier_interval_sec(sub, "cold"), 14400.0)

        # 模拟刚检查完（last_check_at = now，原 next_check_at = now + 15min）
        now = time.time()
        with subscribe._LOCK:
            subscribe._SUBS[sid]["state"]["last_check_at"] = subscribe._iso_from_ts(now)
            subscribe._SUBS[sid]["state"]["next_check_at"] = subscribe._iso_from_ts(now + 900)
            subscribe._SUBS[sid]["schedule"]["hot_interval_min"] = 3

        # 仅修改检查间隔为 60 分钟 → next_check_at 立即实时推迟到约 now + 60min
        upd, code = subscribe.update_sub(sid, {"schedule": {"hot_interval_min": 60}})
        self.assertEqual(code, 200)
        nxt = subscribe._parse_iso(upd["item"]["state"]["next_check_at"])
        self.assertGreaterEqual(nxt - now, 3550)

        # 修改匹配规则（如分辨率）→ next_check_at 立即提前到 ~3 秒后马上重查
        upd2, code2 = subscribe.update_sub(sid, {"rule": {"res": ["2160p"]}})
        self.assertEqual(code2, 200)
        nxt2 = subscribe._parse_iso(upd2["item"]["state"]["next_check_at"])
        self.assertLessEqual(nxt2 - time.time(), 10)

    def test_aired_pack_skip_and_no_future_ep_marking(self):
        # 复现《梦响年代》场景：共 22 集，已播 1..15 集，16..22 集未来才播
        air_dates = {str(i): "2020-01-01" for i in range(1, 16)}
        air_dates.update({str(i): "2099-12-25" for i in range(16, 23)})
        pack_row = {
            "title": "Tantara S01 2026 2160p NF WEB-DL DV H.265 DDP 5.1 Atmos-HHWEB",
            "small_descr": "梦响年代",
            "url": "mteam:1317526",
            "key": "mt:1317526",
            "source": "馒头",
            "sub_official": True,
            "seeders": 30,
        }
        added = []
        subscribe.configure(
            search_source=lambda src, q: [pack_row],
            add_torrent=lambda p: (added.append(p["name"]) or {"ok": True, "hash": "pack_h1", "cat_key": "tv"}),
            local_owned=lambda tid, k, sn, t, al: {"owned": True, "episodes": list(range(1, 16))},
        )
        res, code = subscribe.create_sub({
            "target": {
                "tmdb_id": 256726, "type": "tv", "title": "梦响年代", "year": 2026,
                "season": None, "total_episodes": 22, "aired_episodes": 15, "air_dates": air_dates,
            },
            "sources": ["mteam"],
            "rule": {"res": ["2160p", "1080p"], "subtitle": "zh", "backfill": True, "start_episode": 1},
        })
        self.assertEqual(code, 201)
        sid = res["item"]["id"]

        # 1. 已播 1..15 集全部收齐时，无明确集号的 S01 旧包必须跳过，绝不重复抓
        dry = subscribe.run_check_for_sub(sid, dryrun=True, channel="manual")
        self.assertEqual(dry["would_download"], 0)
        self.assertIn("已全部收齐", dry["items"][0]["reason"])

        # 2. 若已播集里还缺集（如本地只有 1..8），抓取无集号 S01 包后也只能标到已播上限 15，绝不误标未播的 16..22
        subscribe.configure(
            local_owned=lambda tid, k, sn, t, al: {"owned": True, "episodes": list(range(1, 9))},
        )
        subscribe.run_check_for_sub(sid, dryrun=False, channel="manual")
        self.assertEqual(len(added), 1)
        sub_after = subscribe.get_sub(sid)
        eps = sub_after["state"]["episodes"]
        self.assertIn("15", eps)
        for future_ep in range(16, 23):
            self.assertNotIn(str(future_ep), eps)


if __name__ == "__main__":
    unittest.main()
