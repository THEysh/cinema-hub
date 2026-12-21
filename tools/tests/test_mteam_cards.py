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
            if len(calls) == 2:
                raise RuntimeError("馒头接口触发限流（请求过于频繁），请稍等片刻再试")
            return {"code": "0", "data": {"id": 999}}

        old_delay = mc._BATCH_DELAY_SEC
        mc._BATCH_DELAY_SEC = 0.01
        try:
            with mock.patch.object(mc, "_post_card_api", side_effect=fake_post):
                r = mc.start_batch_sell([
                    {"cardId": 101, "netPrice": 3989, "name": "卡1"},
                    {"cardId": 102, "netPrice": 3989, "name": "卡2"},
                    {"cardId": 103, "netPrice": 3989, "name": "卡3"},
                ])
                self.assertTrue(r["ok"])
                # 等待后台线程跑完（第 2 张限流后应自动熔断，绝不打第 3 张）
                for _ in range(50):
                    st = mc.get_batch_status()
                    if st["state"] != "running":
                        break
                    time.sleep(0.02)
            st = mc.get_batch_status()
            self.assertEqual(st["state"], "error")
            self.assertEqual(st["ok_count"], 1)
            self.assertEqual(st["fail_count"], 1)
            self.assertEqual(len(calls), 2)
        finally:
            mc._BATCH_DELAY_SEC = old_delay


if __name__ == "__main__":
    unittest.main()
