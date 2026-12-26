# -*- coding: utf-8 -*-
"""馒头分类库（tools/mteam_catalog.py + /api/mteam/catalog/*）单元测试。

覆盖全部 8 类缓存更新边界与 L1 纯净模式隔离：
1. 新种拉取与本地持久缓存；
2. 跨页漂移 tid 全局主键去重；
3. 免费促销到期后实时降级（不再显示免费 / 不命中仅免费过滤）；
4. 站内删种后单条刷新自动标记 deleted=1 并隐藏；
5. mallSingleFree（免费商城）与 promotionRule 生效及过期；
6. 置顶种（toppingLevel > 0）不阻断第 1 页增量全量扫描；
7. 标题/分类变更原位 UPSERT 无重复；
8. 超过 24h 缓存陈旧标记 + 单条现查刷新更新做种数；
9. L1 纯净模式隐藏成人分类并拦截成人查询（PermissionError / HTTP 403）。
"""

import os
import sys
import tempfile
import unittest

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import mteam_catalog


def _raw_torrent(
    tid: str,
    name: str = "Sample.Movie.2026.2160p.WEB-DL-GRP",
    category: str = "401",
    created: str = "2026-12-26 12:00:00",
    size: int = 10 * 1024 ** 3,
    seeders: int = 25,
    leechers: int = 3,
    discount: str = "NORMAL",
    discount_end: str = "",
    promo_discount: str = "",
    mall_free_end: str = "",
    topping_level: int = 0,
    labels=None,
    small_descr: str = "测试副标题",
):
    status = {
        "seeders": str(seeders),
        "leechers": str(leechers),
        "discount": discount,
        "toppingLevel": str(topping_level),
    }
    if discount_end:
        status["discountEndTime"] = discount_end
    if promo_discount:
        status["promotionRule"] = {"discount": promo_discount}
    if mall_free_end:
        status["mallSingleFree"] = {"status": "ONGOING", "endDate": mall_free_end}
    return {
        "id": tid,
        "name": name,
        "smallDescr": small_descr,
        "category": category,
        "size": str(size),
        "createdDate": created,
        "labelsNew": list(labels or []),
        "status": status,
    }


class MteamCatalogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_sync_pagination_dedup_and_pinned_not_truncating(self):
        """覆盖边界 1/2/6：第 1 页置顶种不截断后续新种，第 2 页漂移重复 tid 原位去重。"""
        base_now = 1_800_000_000.0
        pages = {
            1: {
                "total": 400,
                "totalPages": 2,
                "data": [
                    _raw_torrent("100", "Pinned.Old.Torrent.1080p", created="2026-12-01 00:00:00", topping_level=2),
                    _raw_torrent("202", "New.Movie.4K.2160p", created="2026-12-26 14:00:00", discount="FREE"),
                    _raw_torrent("201", "Prev.Movie.1080p", created="2026-12-26 13:00:00"),
                ],
            },
            2: {
                "total": 400,
                "totalPages": 2,
                "data": [
                    # 模拟翻页漂移：201 在第 2 页再次出现
                    _raw_torrent("201", "Prev.Movie.1080p", created="2026-12-26 13:00:00", seeders=99),
                    _raw_torrent("200", "Older.Movie.1080p", created="2026-12-26 12:00:00"),
                ],
            },
        }

        def fake_call(path, payload, **kwargs):
            self.assertEqual(path, "/api/torrent/search")
            self.assertEqual(payload["mode"], "normal")
            return pages[payload["pageNumber"]]

        r1 = mteam_catalog.sync_page(self.state_dir, "movies", action="latest", mteam_call_fn=fake_call, now_fn=lambda: base_now)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["loaded_pages"], 1)
        self.assertEqual(r1["cached_count"], 3)

        # 翻第 2 页：201 原位更新做种数到 99，总数应为 4（零重复）
        r2 = mteam_catalog.sync_page(self.state_dir, "movies", action="next", mteam_call_fn=fake_call, now_fn=lambda: base_now + 10)
        self.assertEqual(r2["page"], 2)
        self.assertEqual(r2["loaded_pages"], 2)
        self.assertEqual(r2["cached_count"], 4)
        q2 = mteam_catalog.query_items(self.state_dir, "movies", now_fn=lambda: base_now + 10)
        item_201 = next(it for it in q2["items"] if it["tid"] == "201")
        self.assertEqual(item_201["seeders"], 99)

        # 再次刷最新第 1 页，顶部置顶种 100 已存在，但后面新增 203 必须被完整写入
        pages[1]["data"].insert(1, _raw_torrent("203", "Brand.New.Movie.2160p", created="2026-12-26 15:00:00"))
        r3 = mteam_catalog.sync_page(self.state_dir, "movies", action="latest", mteam_call_fn=fake_call, now_fn=lambda: base_now + 20)
        self.assertEqual(r3["cached_count"], 5)

        q = mteam_catalog.query_items(self.state_dir, "movies", now_fn=lambda: base_now + 20)
        tids = [it["tid"] for it in q["items"]]
        self.assertEqual(tids[0], "203")
        self.assertIn("201", tids)

    def test_realtime_discount_expiry_and_mall_single_free(self):
        """覆盖边界 3/5：促销到期自动降级，免费商城（mallSingleFree）与 promotionRule 生效及过期。"""
        t0 = mteam_catalog._parse_ts("2026-12-26 10:00:00")
        t_after_end = mteam_catalog._parse_ts("2026-12-26 13:00:00")

        rows = [
            # 普通 FREE，12:00 到期
            _raw_torrent("301", "Temp.Free.Movie.2160p", discount="FREE", discount_end="2026-12-26 12:00:00"),
            # 商城单种免费，12:00 到期（status.discount 仍是 PERCENT_50）
            _raw_torrent("302", "Mall.Free.Movie.1080p", discount="PERCENT_50", mall_free_end="2026-12-26 12:00:00"),
            # promotionRule 覆盖为 _2X_FREE（永久无到期时间）
            _raw_torrent("303", "Promo.Forever.2160p", discount="NORMAL", promo_discount="_2X_FREE"),
        ]
        mteam_catalog.sync_page(
            self.state_dir,
            "movies",
            action="latest",
            mteam_call_fn=lambda *a, **kw: {"total": 3, "totalPages": 1, "data": rows},
            now_fn=lambda: t0,
        )

        # 10:00 时三条均免费
        q_before = mteam_catalog.query_items(self.state_dir, "movies", only_free=True, now_fn=lambda: t0)
        self.assertEqual({it["tid"] for it in q_before["items"]}, {"301", "302", "303"})

        # 13:00 过期后：仅 303 保持免费；301 降级无促销，302 退回 50%
        q_after_free = mteam_catalog.query_items(self.state_dir, "movies", only_free=True, now_fn=lambda: t_after_end)
        self.assertEqual([it["tid"] for it in q_after_free["items"]], ["303"])

        q_after_all = mteam_catalog.query_items(self.state_dir, "movies", now_fn=lambda: t_after_end)
        by_tid = {it["tid"]: it for it in q_after_all["items"]}
        self.assertFalse(by_tid["301"]["free"])
        self.assertEqual(by_tid["301"]["discount"], "")
        self.assertFalse(by_tid["302"]["free"])
        self.assertEqual(by_tid["302"]["discount"], "50%")

    def test_category_edit_and_stale_refresh_and_deleted_hide(self):
        """覆盖边界 4/7/8：分类迁移无重复、24h 标记陈旧、单条刷新更新做种数、删种自动隐藏。"""
        t0 = 1_800_000_000.0
        mteam_catalog.sync_page(
            self.state_dir,
            "movies",
            action="latest",
            mteam_call_fn=lambda *a, **kw: {
                "total": 1,
                "totalPages": 1,
                "data": [_raw_torrent("401", "Edited.Show.S01.1080p", category="401", seeders=5)],
            },
            now_fn=lambda: t0,
        )

        # 25 小时后查询：stale 必须为 True
        q_stale = mteam_catalog.query_items(self.state_dir, "movies", now_fn=lambda: t0 + 90000)
        self.assertTrue(q_stale["items"][0]["stale"])

        # 版主把它从电影(401)改到了剧集(402)，并涨到 88 做种：拉取剧集页 UPSERT 后电影区不再出现，剧集区出现且无重复
        mteam_catalog.sync_page(
            self.state_dir,
            "tv",
            action="latest",
            mteam_call_fn=lambda *a, **kw: {
                "total": 1,
                "totalPages": 1,
                "data": [_raw_torrent("401", "Edited.Show.S01.1080p", category="402", seeders=88, labels=["中字"])],
            },
            now_fn=lambda: t0 + 90100,
        )
        q_movies = mteam_catalog.query_items(self.state_dir, "movies", now_fn=lambda: t0 + 90100)
        q_tv = mteam_catalog.query_items(self.state_dir, "tv", now_fn=lambda: t0 + 90100)
        self.assertEqual(q_movies["total"], 0)
        self.assertEqual(q_tv["total"], 1)
        self.assertEqual(q_tv["items"][0]["seeders"], 88)
        self.assertTrue(q_tv["items"][0]["sub_zh"])
        self.assertFalse(q_tv["items"][0]["stale"])

        # 单条刷新：做种数变为 120
        ref = mteam_catalog.refresh_item(
            self.state_dir,
            "401",
            detail_fn=lambda tid: _raw_torrent(tid, "Edited.Show.S01.1080p", category="402", seeders=120),
            now_fn=lambda: t0 + 90200,
        )
        self.assertTrue(ref["ok"])
        self.assertFalse(ref["deleted"])
        self.assertEqual(ref["item"]["seeders"], 120)

        # 站内删种：detail 返回 None 时标记 deleted=1，列表自动隐藏
        ref_del = mteam_catalog.refresh_item(
            self.state_dir,
            "401",
            detail_fn=lambda tid: None,
            now_fn=lambda: t0 + 90300,
        )
        self.assertTrue(ref_del["ok"])
        self.assertTrue(ref_del["deleted"])
        q_tv_after = mteam_catalog.query_items(self.state_dir, "tv", now_fn=lambda: t0 + 90300)
        self.assertEqual(q_tv_after["total"], 0)

    def test_l1_tier_hides_and_blocks_adult_catalog(self):
        """L1 纯净模式：隐藏成人分类与成人收藏，并拒绝查询成人数据。"""
        cats_l1 = mteam_catalog.list_categories(self.state_dir, include_adult=False)
        cats_l2 = mteam_catalog.list_categories(self.state_dir, include_adult=True)
        self.assertFalse(any(c["adult"] for c in cats_l1))
        self.assertTrue(any(c["adult"] for c in cats_l2))
        self.assertTrue(any(c["id"] == "fav_normal" for c in cats_l1))
        self.assertFalse(any(c["id"] == "fav_adult" for c in cats_l1))
        self.assertTrue(any(c["id"] == "fav_adult" for c in cats_l2))

        with self.assertRaises(PermissionError):
            mteam_catalog.query_items(self.state_dir, "av_censored", include_adult=False)
        with self.assertRaises(PermissionError):
            mteam_catalog.query_items(self.state_dir, "fav_adult", include_adult=False)
        with self.assertRaises(PermissionError):
            mteam_catalog.query_items(self.state_dir, "410", include_adult=False)

    def test_dynamic_category_tree_sync_and_subcategories(self):
        """动态同步 /api/torrent/categoryList 两级树，并支持按二级子分类精准查询。"""
        fake_tree = {
            "adult": ["410", "431"],
            "list": [
                {"id": "100", "parent": None, "nameChs": "电影", "order": "1"},
                {"id": "419", "parent": "100", "nameChs": "电影/HD", "order": "1"},
                {"id": "421", "parent": "100", "nameChs": "电影/BluRay", "order": "2"},
                {"id": "450", "parent": None, "nameChs": "其他", "order": "8"},
                {"id": "427", "parent": "450", "nameChs": "电子书", "order": "1"},
                {"id": "115", "parent": None, "nameChs": "AV(有码)", "order": "20"},
                {"id": "410", "parent": "115", "nameChs": "AV(有码)/HD Censored", "order": "31"},
                {"id": "431", "parent": "115", "nameChs": "AV(有码)/Blu-Ray Censored", "order": "37"},
            ],
        }
        res = mteam_catalog.sync_category_tree(
            self.state_dir,
            mteam_call_fn=lambda path, payload, **kw: fake_tree,
            force=True,
            now_fn=lambda: 1_800_000_000.0,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 8)

        cats = mteam_catalog.list_categories(self.state_dir, include_adult=True)
        movie_cat = next(c for c in cats if c["id"] == "100")
        self.assertEqual([ch["id"] for ch in movie_cat["children"]], ["419", "421"])
        # 子分类自动精简展示名（去掉重复前缀）
        self.assertEqual([ch["label"] for ch in movie_cat["children"]], ["HD", "BluRay"])

        # 写入一条 HD(419) 和一条 BluRay(421)，按子分类 421 查询只命中 BluRay
        mteam_catalog.sync_page(
            self.state_dir,
            "100",
            action="latest",
            mteam_call_fn=lambda *a, **kw: {
                "total": 2,
                "totalPages": 1,
                "data": [
                    _raw_torrent("501", "Movie.HD.1080p", category="419"),
                    _raw_torrent("502", "Movie.BluRay.2160p", category="421"),
                ],
            },
        )
        q_parent = mteam_catalog.query_items(self.state_dir, "100")
        q_sub = mteam_catalog.query_items(self.state_dir, "421")
        self.assertEqual(q_parent["total"], 2)
        self.assertEqual([it["tid"] for it in q_sub["items"]], ["502"])

    def test_favorites_sync_and_toggle(self):
        """我的收藏：支持 onlyFav=1 同步、星标收藏/取消收藏并同步本地缓存。"""
        seen_payloads = []

        def fake_call(path, payload=None, form=None, **kw):
            seen_payloads.append((path, payload, form))
            if path == "/api/torrent/search":
                return {
                    "total": 1,
                    "totalPages": 1,
                    "data": [_raw_torrent("601", "My.Fav.Movie.2160p", category="421")],
                }
            return {}

        r = mteam_catalog.sync_page(self.state_dir, "fav_normal", action="latest", mteam_call_fn=fake_call)
        self.assertTrue(r["ok"])
        self.assertEqual(seen_payloads[0][1].get("onlyFav"), 1)

        q = mteam_catalog.query_items(self.state_dir, "fav_normal")
        self.assertEqual(q["total"], 1)
        self.assertTrue(q["items"][0]["is_fav"])

        # 验证 imdb 链接自动提取为标准 tt 编号并持久落库
        raw_with_imdb = _raw_torrent("602", "Interstellar.2014.2160p", category="421")
        raw_with_imdb["imdb"] = "https://www.imdb.com/title/tt0816692/"
        mteam_catalog.sync_page(
            self.state_dir,
            "100",
            action="latest",
            mteam_call_fn=lambda *a, **kw: {"total": 1, "totalPages": 1, "data": [raw_with_imdb]},
        )
        q_imdb = mteam_catalog.query_items(self.state_dir, "100")
        it_602 = next(it for it in q_imdb["items"] if it["tid"] == "602")
        self.assertEqual(it_602["imdb"], "tt0816692")

        # 取消收藏
        tog = mteam_catalog.toggle_favorite(self.state_dir, "601", False, mteam_call_fn=fake_call)
        self.assertTrue(tog["ok"])
        self.assertFalse(tog["is_fav"])
        self.assertEqual(seen_payloads[-1][0], "/api/torrent/collection")
        self.assertEqual(seen_payloads[-1][2], {"id": "601", "make": "false"})

        q_after = mteam_catalog.query_items(self.state_dir, "fav_normal")
        self.assertEqual(q_after["total"], 0)

    def test_passive_ingest_and_local_instant_search(self):
        """刷流/订阅/搜片顺路喂库不污染翻页进度，本地秒搜支持关键词/IMDb 命中与 L1 成人隔离。"""
        n_norm = mteam_catalog.ingest_raw_rows(
            self.state_dir,
            [
                {
                    **_raw_torrent("701", "Dune.Part.Two.2024.2160p.WEB-DL", category="419", seeders=88, discount="FREE"),
                    "smallDescr": "沙丘2 | 2024 | 科幻",
                    "imdb": "https://www.imdb.com/title/tt15239678/",
                }
            ],
            mode="normal",
        )
        n_adult = mteam_catalog.ingest_raw_rows(
            self.state_dir,
            [_raw_torrent("702", "ABW-366.1080p", category="410", seeders=30, small_descr="沙丘测试成人")],
            mode="adult",
        )
        self.assertEqual(n_norm, 1)
        self.assertEqual(n_adult, 1)

        # 不应污染 cat_progress（loaded_pages 仍为 0）
        q_movies = mteam_catalog.query_items(self.state_dir, "100")
        self.assertEqual(q_movies["total"], 1)
        self.assertEqual(q_movies["progress"]["loaded_pages"], 0)

        # L1 模式下本地秒搜「沙丘」只命中普通区 701，绝不泄露成人 702
        hits_l1 = mteam_catalog.search_local_rows(self.state_dir, "沙丘", include_adult=False)
        self.assertEqual([h["tid"] for h in hits_l1], ["701"])

        # L2 模式下可同时命中
        hits_l2 = mteam_catalog.search_local_rows(self.state_dir, "沙丘", include_adult=True)
        self.assertEqual({h["tid"] for h in hits_l2}, {"701", "702"})

        # 支持按 IMDb 精确秒搜
        hits_imdb = mteam_catalog.search_local_rows(self.state_dir, "", imdb="tt15239678", include_adult=False)
        self.assertEqual([h["tid"] for h in hits_imdb], ["701"])


if __name__ == "__main__":
    unittest.main()
