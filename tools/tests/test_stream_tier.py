# -*- coding: utf-8 -*-
"""边下边播 L1/L2 分级隔离、未入库聚焦与五态可播性分类单元测试。"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import tier_guard
from routes import stream_routes
from streamerlib import tier as stream_tier


class StreamTierTests(unittest.TestCase):
    def test_cookie_compatibility_with_main_tier_guard(self):
        """streamer 侧校验与主站 tier_guard 签发的 Cookie 必须 100% 互通。"""
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "settings.json"), "w", encoding="utf-8") as fp:
                json.dump({"values": {"adult_pin": "246810", "finder_pass": "secret99"}}, fp)

            with mock.patch.dict(os.environ, {"ADULT_PIN": "246810", "FINDER_PASS": "secret99"}, clear=False):
                ck = tier_guard.make_unlock_cookie()

            self.assertTrue(stream_tier.verify_unlock_cookie(ck, state_dir=td))
            self.assertFalse(stream_tier.verify_unlock_cookie("", state_dir=td))
            self.assertFalse(stream_tier.verify_unlock_cookie(ck[:-4] + "ffff", state_dir=td))

            with open(os.path.join(td, "settings.json"), "w", encoding="utf-8") as fp:
                json.dump({"values": {"adult_pin": ""}}, fp)
            self.assertTrue(stream_tier.verify_unlock_cookie("", state_dir=td))

    def test_three_layer_adult_detection_including_domestic_packs(self):
        """三重判定：台账分类 > 路径/qB分类 > 番号与国产写真套图特征正则。"""
        with tempfile.TemporaryDirectory() as td:
            dbp = os.path.join(td, "resource_ledger.db")
            conn = sqlite3.connect(dbp)
            conn.execute(
                "CREATE TABLE resources (qb_hash TEXT, title TEXT, cat_key TEXT, cat_path TEXT, media_kind TEXT, vault_path TEXT)"
            )
            conn.execute(
                "INSERT INTO resources VALUES (?, ?, ?, ?, ?, ?)",
                ("a" * 40, "秘密片", "adult", "adult/movies", "adult", "/data/.seed_vault/" + "a" * 40),
            )
            conn.execute(
                "INSERT INTO resources VALUES (?, ?, ?, ?, ?, ?)",
                ("b" * 40, "正常电影", "movies", "movies", "movie", "/data/.seed_vault/" + "b" * 40),
            )
            conn.commit()
            conn.close()

            self.assertTrue(stream_tier.is_adult_torrent("a" * 40, name="2026年11月合集", state_dir=td))
            self.assertFalse(stream_tier.is_adult_torrent("b" * 40, name="正常电影", state_dir=td))
            self.assertTrue(stream_tier.is_adult_torrent("c" * 40, name="unknown", save_path="/data/media/adult/xxx", state_dir=td))
            self.assertTrue(stream_tier.is_adult_torrent("d" * 40, name="489155.com@ABW-366-UC.mp4", state_dir=td))
            self.assertTrue(stream_tier.is_adult_torrent("e" * 40, name="【小小t】[176P42V]", state_dir=td))
            self.assertFalse(stream_tier.is_adult_torrent("f" * 40, name="MotoGP 2015", save_path="/data/brush", state_dir=td))

    def test_stream_overview_focuses_on_live_and_brush_only(self):
        """边下边播只展示未入库实时任务（下载中 + 刷流临时），已入库保种种子交由片库管理。"""
        with tempfile.TemporaryDirectory() as td:
            def fake_lib(include_adult=True):
                return {"ok": True, "groups": [{"title": "凡人修仙传", "kind": "tv", "items": []}]}

            fake_srv = SimpleNamespace(
                STATE_DIR=td,
                resource_ledger=None,
                organizer=None,
                jav_meta=None,
                library_payload=fake_lib,
            )
            raw_torrents = [
                # 正在下载的刷流任务 -> 展示
                {
                    "hash": "1" * 40,
                    "name": "MotoGP 2015",
                    "progress": 0.26,
                    "state": "downloading",
                    "size": 41 * 1024 ** 3,
                    "dlspeed": 1024 * 1024,
                    "eta": 3600,
                    "save_path": "/data/brush",
                    "category": "brush",
                    "seq_dl": True,
                },
                # 已入库保种种子（完成且非刷流） -> 不在边下边播重复展示（归片库）
                {
                    "hash": "2" * 40,
                    "name": "Dune.Part.Two.2024.2160p.HDR.WEB-DL",
                    "progress": 1.0,
                    "state": "uploading",
                    "size": 25 * 1024 ** 3,
                    "dlspeed": 0,
                    "eta": 0,
                    "save_path": "/data/.seed_vault/" + "2" * 40,
                    "category": "",
                },
                # 正在下载中的成人任务 -> L1 隐藏，L2 展示
                {
                    "hash": "3" * 40,
                    "name": "489155.com@ABW-366-UC.mp4",
                    "progress": 0.45,
                    "state": "downloading",
                    "size": 9 * 1024 ** 3,
                    "dlspeed": 512 * 1024,
                    "eta": 1200,
                    "save_path": "/data/downloads",
                    "category": "",
                },
            ]

            ov_l1 = stream_routes.build_overview(fake_srv, raw_torrents, {}, allow_adult=False)
            self.assertEqual(ov_l1["counts"]["all"], 1)
            self.assertEqual(ov_l1["counts"]["downloading"], 1)
            self.assertEqual(ov_l1["counts"]["brush"], 1)
            self.assertEqual(ov_l1["counts"]["adult"], 0)
            self.assertEqual(ov_l1["counts"]["library_total"], 1)
            self.assertTrue(ov_l1["items"][0]["seq_dl"])

            ov_l2 = stream_routes.build_overview(fake_srv, raw_torrents, {}, allow_adult=True)
            self.assertEqual(ov_l2["counts"]["all"], 2)
            self.assertEqual(ov_l2["counts"]["adult"], 1)

    def test_five_state_playable_classification(self):
        """验证五态可播性分类（direct / transcode / waiting / bdmv_ts / no_media）及前段可看时长。"""
        # 1. direct + head_sec 计算
        r_direct = stream_routes.classify_playable_item(
            {"state": "ok", "ext": ".mp4", "v": "h264", "pix": "yuv420p", "a": "aac", "size": 1000, "dur": 6000, "progress": 0.3, "nmedia": 1},
            head_bytes=200,
        )
        self.assertEqual(r_direct["status"], "direct")
        self.assertEqual(r_direct["head_sec"], 1200)

        # 2. transcode (HEVC 10bit)
        r_tc = stream_routes.classify_playable_item(
            {"state": "ok", "ext": ".mkv", "v": "hevc", "pix": "yuv420p10le", "a": "dts", "size": 1000, "dur": 3600, "progress": 0.5, "nmedia": 1}
        )
        self.assertEqual(r_tc["status"], "transcode")

        # 3. waiting (首片未就绪)
        r_wait = stream_routes.classify_playable_item(
            {"state": "pending", "ext": ".mp4", "size": 1000, "progress": 0.01, "nmedia": 1}
        )
        self.assertEqual(r_wait["status"], "waiting")

        # 4. bdmv_ts (未下完的蓝光原盘 m2ts)
        r_bd = stream_routes.classify_playable_item(
            {"state": "ok", "ext": ".m2ts", "v": "h264", "a": "ac3", "size": 1000, "progress": 0.4, "nmedia": 1}
        )
        self.assertEqual(r_bd["status"], "bdmv_ts")

        # 5. no_media
        r_none = stream_routes.classify_playable_item({"state": "none", "nmedia": 0})
        self.assertEqual(r_none["status"], "no_media")

    def test_tmdb_year_mismatch_guardrail(self):
        """发布名带年份而 TMDB 兜底结果相差超过 ±2 年时直接拒绝贴错海报。"""
        import server
        self.assertTrue(server._meta_year_compatible("1984", "1984"))
        self.assertTrue(server._meta_year_compatible("1984", "1985"))
        self.assertTrue(server._meta_year_compatible("1984", "1982"))
        self.assertFalse(server._meta_year_compatible("1984", "1976"))
        self.assertTrue(server._meta_year_compatible("", "1976"))
        self.assertTrue(server._meta_year_compatible("1984", ""))


if __name__ == "__main__":
    unittest.main()
