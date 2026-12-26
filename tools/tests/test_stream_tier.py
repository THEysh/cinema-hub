# -*- coding: utf-8 -*-
"""边下边播 L1/L2 分级隔离（streamerlib.tier + routes.stream_routes）单元测试。"""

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

            # 清空 PIN 后自动恢复放行
            with open(os.path.join(td, "settings.json"), "w", encoding="utf-8") as fp:
                json.dump({"values": {"adult_pin": ""}}, fp)
            self.assertTrue(stream_tier.verify_unlock_cookie("", state_dir=td))

    def test_three_layer_adult_detection(self):
        """三重判定：台账分类 > 路径/qB分类 > 番号特征正则。"""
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

            # 台账命中成人
            self.assertTrue(stream_tier.is_adult_torrent("a" * 40, name="2026年11月合集", state_dir=td))
            # 台账明确标注为正常电影，即使标题奇特也不误伤
            self.assertFalse(stream_tier.is_adult_torrent("b" * 40, name="正常电影", state_dir=td))
            # 路径命中成人
            self.assertTrue(stream_tier.is_adult_torrent("c" * 40, name="unknown", save_path="/data/media/adult/xxx", state_dir=td))
            # 番号特征兜底命中
            self.assertTrue(stream_tier.is_adult_torrent("d" * 40, name="489155.com@ABW-366-UC.mp4", state_dir=td))
            self.assertTrue(stream_tier.is_adult_torrent("e" * 40, name="ABF-087", state_dir=td))
            # 正常资源放行
            self.assertFalse(stream_tier.is_adult_torrent("f" * 40, name="MotoGP 2015", save_path="/data/brush", state_dir=td))
            self.assertFalse(
                stream_tier.is_adult_torrent("1" * 40, name="Like.Someone.in.Love.2012.1080p.Blu-ray", save_path="/data/brush", state_dir=td)
            )

    def test_stream_overview_l1_isolation_and_grouping(self):
        """聚合接口在 L1 下彻底隐藏成人任务与成人续播，并正确分组与隐藏哈希路径。"""
        with tempfile.TemporaryDirectory() as td:
            fake_srv = SimpleNamespace(STATE_DIR=td, resource_ledger=None, organizer=None, jav_meta=None)
            raw_torrents = [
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
                },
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
                {
                    "hash": "3" * 40,
                    "name": "489155.com@ABW-366-UC.mp4",
                    "progress": 1.0,
                    "state": "uploading",
                    "size": 9 * 1024 ** 3,
                    "dlspeed": 0,
                    "eta": 0,
                    "save_path": "/data/.seed_vault/" + "3" * 40,
                    "category": "",
                },
            ]
            raw_resumes = {
                f"{'2' * 40}:0": {"t": 600, "dur": 3600, "ts": 1000},
                f"{'3' * 40}:0": {"t": 300, "dur": 3600, "ts": 2000},
            }

            # L1 纯净模式
            ov_l1 = stream_routes.build_overview(fake_srv, raw_torrents, raw_resumes, allow_adult=False)
            self.assertEqual(ov_l1["counts"]["all"], 2)
            self.assertEqual(ov_l1["counts"]["adult"], 0)
            self.assertEqual(ov_l1["counts"]["brush"], 1)
            self.assertEqual(ov_l1["counts"]["library"], 1)
            self.assertEqual(len(ov_l1["resumes"]), 1)
            self.assertEqual(ov_l1["resumes"][0]["hash"], "2" * 40)

            # L2 完整模式
            ov_l2 = stream_routes.build_overview(fake_srv, raw_torrents, raw_resumes, allow_adult=True)
            self.assertEqual(ov_l2["counts"]["all"], 3)
            self.assertEqual(ov_l2["counts"]["adult"], 1)
            self.assertEqual(len(ov_l2["resumes"]), 2)
            dune = next(it for it in ov_l2["items"] if it["hash"] == "2" * 40)
            self.assertEqual(dune["res"], "4K")
            self.assertTrue(dune["hdr"])
            self.assertNotIn(".seed_vault", dune["source_label"])

    def test_stream_overview_reuses_library_poster_and_metadata(self):
        """已入库保种种子直接复用片库的封面、中文片名、简介、评分与 Jellyfin ID。"""
        with tempfile.TemporaryDirectory() as td:
            def fake_lib(include_adult=True):
                return {
                    "ok": True,
                    "groups": [
                        {
                            "key": "tv:凡人修仙传",
                            "kind": "tv",
                            "title": "凡人修仙传",
                            "year": "2020",
                            "tmdb_id": "106449",
                            "tmk": "tv",
                            "jf_id": "jf_999",
                            "vote": 8.6,
                            "overview": "一个普通山村穷小子，偶然之下跨入江湖小门派。",
                            "poster": "/api/jf/img/jf_999/Primary",
                            "items": [],
                        }
                    ],
                }

            fake_srv = SimpleNamespace(
                STATE_DIR=td,
                resource_ledger=None,
                organizer=None,
                jav_meta=None,
                library_payload=fake_lib,
            )
            raw_torrents = [
                {
                    "hash": "4" * 40,
                    "name": "[凡人修仙传].A.Mortal's.Journey.S01.2020.2160p.WEB-DL.H265.10bit.HDR.AAC-OurTV",
                    "progress": 1.0,
                    "state": "uploading",
                    "size": 185 * 1024 ** 3,
                    "dlspeed": 0,
                    "eta": 0,
                    "save_path": "/data/.seed_vault/" + "4" * 40,
                    "category": "",
                }
            ]
            ov = stream_routes.build_overview(fake_srv, raw_torrents, {}, allow_adult=False)
            self.assertEqual(len(ov["items"]), 1)
            it = ov["items"][0]
            self.assertEqual(it["display_title"], "凡人修仙传")
            self.assertEqual(it["poster"], "/api/jf/img/jf_999/Primary")
            self.assertEqual(it["year"], "2020")
            self.assertEqual(it["rating"], 8.6)
            self.assertEqual(it["tmdb_id"], "106449")
            self.assertEqual(it["jf_id"], "jf_999")
            self.assertEqual(it["source_label"], "剧集 · 已入库")


if __name__ == "__main__":
    unittest.main()
