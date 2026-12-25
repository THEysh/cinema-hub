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

    def test_rarity_floors_and_batch_sell_cache_reuse(self):
        sell_calls = []
        list_calls = []

        def fake_post(path, payload=None, timeout=12.0):
            p = payload or {}
            if path == "/pt-card/market/sell":
                sell_calls.append(dict(p))
                return {"code": "0", "data": {"id": 888}}
            if path == "/pt-card/market/list":
                list_calls.append(p.get("rarity"))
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
            return {"code": "0", "data": {"data": []}}

        old_delay = mc._BATCH_DELAY_SEC
        mc._BATCH_DELAY_SEC = 0.01
        try:
            with mock.patch.object(mc, "_post_card_api", side_effect=fake_post):
                rf = mc.get_rarity_floors(["N", "UR"], force=True)
                self.assertEqual(rf["rarities"]["N"]["floorAsk"], 3859)
                self.assertEqual(rf["rarities"]["N"]["floorFilm"], "凡人修仙传 年番4")
                self.assertIsNone(rf["rarities"]["UR"]["floorAsk"])
                self.assertEqual(list_calls, ["N", "UR"])

                # 批量按同类别最低价挂卖 N 卡：应 100% 命中单稀有度缓存，不产生额外 /market/list 请求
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
                self.assertEqual(sell_calls[0]["netPrice"], mc.ask_to_net_price(3859))
                self.assertEqual(list_calls, ["N", "UR"])
        finally:
            mc._BATCH_DELAY_SEC = old_delay

    def test_batch_sell_undercut_and_batch_reprice(self):
        # 验证 5% 市场手续费反推净价精度
        self.assertEqual(mc.ask_to_net_price(1575), 1500)
        self.assertEqual(mc.ask_to_net_price(1574), 1499)
        self.assertEqual(mc.ask_to_net_price(4043), 3850)
        self.assertEqual(mc.ask_to_net_price(1525), 1452)
        self.assertEqual(mc.ask_to_net_price(1), 1)

        sell_calls = []
        cancel_calls = []

        def fake_post(path, payload=None, timeout=12.0):
            if path == "/pt-card/market/list":
                rar = (payload or {}).get("rarity")
                if rar == "R":
                    return {"code": "0", "data": {"data": [{"filmName": "沙丘", "lowestAsk": "1575"}]}}
                return {"code": "0", "data": {"data": [{"filmName": "海贼王", "lowestAsk": "30"}]}}
            if path == "/pt-card/market/sell":
                sell_calls.append(dict(payload or {}))
                return {"code": "0", "data": {"id": 9001}}
            if path == "/pt-card/market/cancel":
                cancel_calls.append(dict(payload or {}))
                return {"code": "0", "data": {"ok": True}}
            return {"code": "0", "data": {}}

        old_delay = mc._BATCH_DELAY_SEC
        old_step = mc._REPRICE_STEP_SEC
        mc._BATCH_DELAY_SEC = 0.01
        mc._REPRICE_STEP_SEC = 0.01
        try:
            with mock.patch.object(mc, "_post_card_api", side_effect=fake_post):
                # 1. 一键卖卡：R 卡最低价 1575 减 50 = 目标挂牌价 1525 → 扣 5% 手续费反推净价 1452；N 卡 30-50 兜底净价 1
                r = mc.start_batch_sell(
                    [
                        {"cardId": 601, "rarity": "R", "pricingMode": "rarity_floor", "name": "R卡测试"},
                        {"cardId": 602, "rarity": "N", "pricingMode": "rarity_floor", "name": "N卡下限保护"},
                    ],
                    undercut=50,
                )
                self.assertTrue(r["ok"])
                for _ in range(50):
                    st = mc.get_batch_status()
                    if st["state"] != "running":
                        break
                    time.sleep(0.02)
                self.assertEqual(mc.get_batch_status()["state"], "done")
                self.assertEqual([c["netPrice"] for c in sell_calls], [1452, 1])

                # 2. 挂单中一键降价：order 701 (1650 > 1525) 撤单并按反推净价 1452 重挂（挂牌价 = 1525）；order 702 (1500 <= 1525) 自动跳过
                sell_calls.clear()
                cancel_calls.clear()
                r2 = mc.start_batch_reprice(
                    [
                        {"orderId": 701, "cardId": 801, "filmId": "f1", "rarity": "R", "price": 1650, "name": "高价挂单"},
                        {"orderId": 702, "cardId": 802, "filmId": "f2", "rarity": "R", "price": 1500, "name": "已最优挂单"},
                    ],
                    undercut=50,
                )
                self.assertTrue(r2["ok"])
                for _ in range(50):
                    st2 = mc.get_batch_status()
                    if st2["state"] != "running":
                        break
                    time.sleep(0.02)
                st2 = mc.get_batch_status()
                self.assertEqual(st2["state"], "done")
                self.assertEqual(st2["ok_count"], 2)
                self.assertEqual(len(cancel_calls), 1)
                self.assertEqual(cancel_calls[0]["orderId"], 701)
                self.assertEqual(len(sell_calls), 1)
                self.assertEqual(sell_calls[0], {"cardId": 801, "netPrice": 1452})
        finally:
            mc._BATCH_DELAY_SEC = old_delay
            mc._REPRICE_STEP_SEC = old_step


if __name__ == "__main__":
    unittest.main()
