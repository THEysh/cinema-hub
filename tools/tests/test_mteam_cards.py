#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：M-Team 卡片实时查价、盘口、单卡挂卖与安全串行批量挂卖。"""

import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import mteam_cards as mc  # noqa: E402


class TestMteamCards(unittest.TestCase):
    def setUp(self):
        mc._CACHE.clear()
        mc._LAST_WRITE_TS = 0.0
        mc._BATCH_JOB["state"] = "idle"
        mc.configure(key_getter=lambda: "mock-api-key", hosts_getter=lambda: ["api.m-team.cc"])

    def test_market_rarity_summary_and_orderbook(self):
        fake_mkt = {
            "code": "0",
            "data": {
                "pageNumber": "1",
                "pageSize": "50",
                "total": "2",
                "totalPages": "1",
                "data": [
                    {
                        "filmName": "朝九晚六",
                        "title": "星火",
                        "year": "2026",
                        "lowestAsk": "3000",
                        "highestBid": "2500",
                        "last": "2800",
                        "chg24h": "2.5",
                        "vol24h": "4",
                        "variant": {"filmId": "douban:1", "rarity": "N", "provenance": "real"},
                    },
                    {
                        "filmName": "测试电影",
                        "title": "薪火",
                        "year": "2025",
                        "lowestAsk": "4000",
                        "highestBid": None,
                        "last": None,
                        "chg24h": "0.0",
                        "vol24h": "0",
                        "variant": {"filmId": "douban:2", "rarity": "N", "provenance": "real"},
                    },
                ],
            },
        }
        with mock.patch.object(mc, "_post_card_api", return_value=fake_mkt):
            res = mc.get_market(rarity="N", force=True)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["rows"]), 2)
        self.assertEqual(res["summary"]["minAsk"], 3000)
        self.assertEqual(res["summary"]["maxAsk"], 4000)
        self.assertEqual(res["summary"]["avgAsk"], 3500)

        fake_ob = {
            "code": "0",
            "data": {
                "asks": [{"price": "3000", "qty": "2", "orderCount": "1"}],
                "bids": [{"price": "2500", "qty": "1", "orderCount": "1"}],
                "recentTrades": [],
            },
        }
        with mock.patch.object(mc, "_post_card_api", return_value=fake_ob):
            ob = mc.get_orderbook("douban:1", "N", "real", force=True)
        self.assertEqual(ob["lowestAsk"], 3000)
        self.assertEqual(ob["highestBid"], 2500)

    def test_sell_validation_and_batch_circuit_breaker(self):
        with self.assertRaises(ValueError):
            mc.sell_card(0, 100)
        with self.assertRaises(ValueError):
            mc.sell_card(1001, 0)

        calls = []

        def fake_post(path, payload=None, timeout=12.0):
            calls.append((path, dict(payload or {})))
            # 第 2 张卡连续限流（1 次首次 + 2 次退避重试），应在第 2 张重试耗尽后熔断，绝不打第 3 张
            if payload and payload.get("cardId") == 102:
                raise RuntimeError("馒头接口触发限流（请求过于频繁），请稍等片刻再试")
            return {"code": "0", "data": {"id": 999}}

        old_delay = mc._BATCH_DELAY_SEC
        old_retries = mc._BATCH_RETRY_DELAYS
        mc._BATCH_DELAY_SEC = 0.01
        mc._BATCH_RETRY_DELAYS = (0.01, 0.01)
        try:
            with mock.patch.object(mc, "_post_card_api", side_effect=fake_post):
                r = mc.start_batch_sell([
                    {"cardId": 101, "netPrice": 3989, "name": "卡1"},
                    {"cardId": 102, "netPrice": 3989, "name": "卡2"},
                    {"cardId": 103, "netPrice": 3989, "name": "卡3"},
                ])
                self.assertTrue(r["ok"])
                for _ in range(80):
                    st = mc.get_batch_status()
                    if st["state"] != "running":
                        break
                    time.sleep(0.02)
            st = mc.get_batch_status()
            self.assertEqual(st["state"], "error")
            self.assertEqual(st["ok_count"], 1)
            self.assertEqual(st["fail_count"], 1)
            # 卡1 成功 1 次 + 卡2 首次及 2 次重试共 3 次 = 4 次，绝不触碰卡3
            self.assertEqual([c[1].get("cardId") for c in calls], [101, 102, 102, 102])

            # 偶发 1 次限流后自动退避重试成功，整批应顺利完成
            calls.clear()
            hit_once = {"n": 0}

            def fake_post_transient(path, payload=None, timeout=12.0):
                calls.append((path, dict(payload or {})))
                if payload and payload.get("cardId") == 202 and hit_once["n"] == 0:
                    hit_once["n"] += 1
                    raise RuntimeError("馒头接口触发限流（请求过于频繁），请稍等片刻再试")
                return {"code": "0", "data": {"id": 999}}

            with mock.patch.object(mc, "_post_card_api", side_effect=fake_post_transient):
                r2 = mc.start_batch_sell([
                    {"cardId": 201, "netPrice": 3989, "name": "卡A"},
                    {"cardId": 202, "netPrice": 3989, "name": "卡B"},
                ])
                self.assertTrue(r2["ok"])
                for _ in range(80):
                    st2 = mc.get_batch_status()
                    if st2["state"] != "running":
                        break
                    time.sleep(0.02)
            st2 = mc.get_batch_status()
            self.assertEqual(st2["state"], "done")
            self.assertEqual(st2["ok_count"], 2)
            self.assertEqual(st2["fail_count"], 0)
        finally:
            mc._BATCH_DELAY_SEC = old_delay
            mc._BATCH_RETRY_DELAYS = old_retries

    def test_rarity_recent_avg_and_card_min_trade_quote(self):
        sell_calls = []

        def fake_post(path, payload=None, timeout=12.0):
            p = payload or {}
            if path == "/pt-card/market/sell":
                sell_calls.append(dict(p))
                return {"code": "0", "data": {"id": 888}}
            if path == "/pt-card/market/list":
                if p.get("rarity") == "N":
                    return {
                        "code": "0",
                        "data": {
                            "data": [
                                {"filmName": "凡人修仙传 年番4", "lowestAsk": "3859"},
                                {"filmName": "雾镜狐月", "lowestAsk": "3990"},
                            ]
                        },
                    }
                return {"code": "0", "data": {"data": []}}
            if p.get("filmId") == "douban:empty":
                return {"code": "0", "data": {"data": []}}
            if p.get("filmId") == "douban:1453238":
                return {
                    "code": "0",
                    "data": {
                        "data": [
                            {"price": "4082", "fee": "194", "tradedAt": "2026-12-14 12:03:20"},
                            {"price": "3800", "fee": "180", "tradedAt": "2026-12-11 14:16:22"},
                        ]
                    },
                }
            if p.get("rarity") == "N":
                return {
                    "code": "0",
                    "data": {
                        "data": [
                            {"price": "1500", "filmName": "A", "tradedAt": "2026-12-21 12:05:00"},
                            {"price": "1600", "filmName": "B", "tradedAt": "2026-12-21 12:04:00"},
                            {"price": "1700", "filmName": "C", "tradedAt": "2026-12-21 12:03:00"},
                            {"price": "1500", "filmName": "D", "tradedAt": "2026-12-21 12:02:00"},
                            {"price": "1700", "filmName": "E", "tradedAt": "2026-12-21 12:01:00"},
                        ]
                    },
                }
            return {"code": "0", "data": {"data": []}}

        old_delay = mc._BATCH_DELAY_SEC
        mc._BATCH_DELAY_SEC = 0.01
        try:
            with mock.patch.object(mc, "_post_card_api", side_effect=fake_post):
                ra = mc.get_rarity_recent_avg(["N", "UR"], limit=5, force=True)
                self.assertEqual(ra["rarities"]["N"]["avg"], 1600)
                self.assertEqual(ra["rarities"]["N"]["count"], 5)
                self.assertEqual(ra["rarities"]["N"]["floorAsk"], 3859)
                self.assertEqual(ra["rarities"]["N"]["floorFilm"], "凡人修仙传 年番4")
                self.assertFalse(ra["rarities"]["UR"]["hasTrades"])
                self.assertIsNone(ra["rarities"]["UR"]["avg"])
                self.assertIsNone(ra["rarities"]["UR"]["floorAsk"])

                q_hit = mc.get_card_trade_quote("douban:1453238", "N", "real", force=True)
                self.assertTrue(q_hit["hasTrades"])
                self.assertEqual(q_hit["minPrice"], 3800)

                q_miss = mc.get_card_trade_quote("douban:empty", "N", "real", force=True)
                self.assertFalse(q_miss["hasTrades"])
                self.assertIsNone(q_miss["minPrice"])

                r = mc.start_batch_sell(
                    [{"cardId": 501, "rarity": "N", "pricingMode": "rarity_floor", "name": "海贼王"}],
                )
                self.assertTrue(r["ok"])
                for _ in range(50):
                    st = mc.get_batch_status()
                    if st["state"] != "running":
                        break
                    time.sleep(0.02)
                st = mc.get_batch_status()
                self.assertEqual(st["state"], "done")
                self.assertEqual(st["ok_count"], 1)
                self.assertEqual(len(sell_calls), 1)
                self.assertEqual(sell_calls[0]["netPrice"], 3859)
        finally:
            mc._BATCH_DELAY_SEC = old_delay


if __name__ == "__main__":
    unittest.main()
