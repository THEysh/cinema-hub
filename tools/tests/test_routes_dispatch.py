# -*- coding: utf-8 -*-
"""抽离后的 tools/routes/*_routes.py 模块分发与参数校验单元测试。"""

from __future__ import annotations

import ast
import glob
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import server  # noqa: E402
from routes import adult_routes, library_routes, ops_routes, search_routes, system_routes  # noqa: E402


class _MockHandler:
    def __init__(self):
        self.resp = None
        self.headers = {}

    def _json(self, data, code=200):
        self.resp = (code, "json", data)

    def _send(self, code, body, ctype, cache=""):
        self.resp = (code, ctype, body)

    def _err(self, exc):
        self.resp = (500, "err", str(exc))


class RouteDispatchTests(unittest.TestCase):
    def test_miss_returns_false(self):
        h = _MockHandler()
        p = SimpleNamespace(path="/api/__nonexistent__", query="")
        self.assertFalse(library_routes.handle_get(h, "/api/__nonexistent__", {}, server))
        self.assertFalse(library_routes.handle_post(h, p, {}, server))
        self.assertFalse(search_routes.handle_get(h, "/api/__nonexistent__", {}, server))
        self.assertFalse(search_routes.handle_post(h, "/api/__nonexistent__", {}, server))
        self.assertFalse(adult_routes.handle_get(h, "/api/__nonexistent__", {}, server))
        self.assertFalse(adult_routes.handle_post(h, "/api/__nonexistent__", {}, server))
        self.assertFalse(system_routes.handle_get(h, "/api/__nonexistent__", {}, server))
        self.assertFalse(system_routes.handle_post(h, "/api/__nonexistent__", {}, server))
        self.assertFalse(ops_routes.handle_get(h, "/api/__nonexistent__", {}, server))
        self.assertFalse(ops_routes.handle_post(h, "/api/__nonexistent__", {}, server))

    def test_library_routes_validation(self):
        h = _MockHandler()
        self.assertTrue(library_routes.handle_get(h, "/api/library/detail", {"k": ["bad"]}, server))
        self.assertEqual(h.resp[0], 400)

        h2 = _MockHandler()
        self.assertTrue(library_routes.handle_get(h2, "/api/jf/sync", {}, server))
        self.assertEqual(h2.resp[0], 400)

        h3 = _MockHandler()
        p = SimpleNamespace(path="/api/media/play-ticket", query="")
        self.assertTrue(library_routes.handle_post(h3, p, {"kind": "unknown"}, server))
        self.assertEqual(h3.resp[0], 400)

        h4 = _MockHandler()
        p4 = SimpleNamespace(path="/api/library/match", query="")
        self.assertTrue(library_routes.handle_post(h4, p4, {}, server))
        self.assertEqual(h4.resp[0], 400)

    def test_search_routes_validation(self):
        h = _MockHandler()
        self.assertTrue(search_routes.handle_get(h, "/api/meta", {}, server))
        self.assertEqual(h.resp[0], 400)

        h2 = _MockHandler()
        self.assertTrue(search_routes.handle_get(h2, "/api/poster", {"u": ["https://evil.example/x.jpg"]}, server))
        self.assertEqual(h2.resp[0], 400)

        h3 = _MockHandler()
        self.assertTrue(search_routes.handle_get(h3, "/api/search", {}, server))
        self.assertEqual(h3.resp[0], 400)

        h4 = _MockHandler()
        self.assertTrue(search_routes.handle_post(h4, "/api/add", {}, server))
        self.assertEqual(h4.resp[0], 400)

        h5 = _MockHandler()
        self.assertTrue(search_routes.handle_post(h5, "/api/jav/check-exists", {"titles": []}, server))
        self.assertEqual(h5.resp[0], 200)
        self.assertEqual(h5.resp[2], {"ok": True, "matches": {}})

    def test_adult_routes_validation(self):
        h = _MockHandler()
        self.assertTrue(adult_routes.handle_get(h, "/api/adult/hls/bad/index.m3u8", {}, server))
        self.assertEqual(h.resp[0], 400)

        h2 = _MockHandler()
        self.assertTrue(adult_routes.handle_post(h2, "/api/adult/jav_scrape_batch", {"rels": []}, server))
        self.assertEqual(h2.resp[0], 400)

        h3 = _MockHandler()
        self.assertTrue(adult_routes.handle_post(h3, "/api/adult/delete", {"rels": []}, server))
        self.assertEqual(h3.resp[0], 400)

        h4 = _MockHandler()
        self.assertTrue(adult_routes.handle_post(h4, "/api/adult/hls/stop", {}, server))
        self.assertEqual(h4.resp[0], 200)
        self.assertEqual(h4.resp[2], {"ok": True})

    def test_system_and_ops_routes_validation(self):
        h = _MockHandler()
        self.assertTrue(system_routes.handle_get(h, "/api/disks/impact", {}, server))
        self.assertEqual(h.resp[0], 400)

        h2 = _MockHandler()
        self.assertTrue(system_routes.handle_post(h2, "/api/health/smart/ack", {}, server))
        self.assertEqual(h2.resp[0], 400)

        h3 = _MockHandler()
        self.assertTrue(ops_routes.handle_get(h3, "/api/resources/files", {}, server))
        self.assertEqual(h3.resp[0], 400)

        h4 = _MockHandler()
        self.assertTrue(ops_routes.handle_post(h4, "/api/seed/fix", {}, server))
        self.assertEqual(h4.resp[0], 400)

        h5 = _MockHandler()
        self.assertTrue(ops_routes.handle_post(h5, "/api/eps/prio", {}, server))
        self.assertEqual(h5.resp[0], 400)

    def test_all_route_srv_refs_exist(self):
        routes_dir = os.path.join(os.path.dirname(__file__), "..", "routes")
        route_files = sorted(glob.glob(os.path.join(routes_dir, "*_routes.py")))
        self.assertGreaterEqual(len(route_files), 11)
        missing = []
        for fp in route_files:
            with open(fp, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=fp)
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "srv"
                    and not hasattr(server, node.attr)
                ):
                    missing.append(f"{os.path.basename(fp)}:{node.lineno} srv.{node.attr}")
        self.assertEqual(missing, [], f"路由模块引用了 server.py 不存在的符号: {missing}")

    def test_adult_play_ticket_tier_and_scope(self):
        # 1. L1 纯净模式禁止签发成人播放票据
        h_l1 = _MockHandler()
        p = SimpleNamespace(path="/api/media/play-ticket", query="")
        with patch("tier_guard.adult_allowed_for_handler", return_value=False):
            self.assertTrue(
                library_routes.handle_post(h_l1, p, {"kind": "adult", "rel": "movies/demo/VAGU-289.mp4"}, server)
            )
        self.assertEqual(h_l1.resp[0], 403)

        # 2. L2 签发的单文件票据：仅放行对应 /api/adult/file* 与 /api/adult/stream 且 rel 精确匹配，拒绝篡改路径或其他成人接口
        rel = "movies/demo/VAGU-289.mp4"
        tok = server._issue_play_ticket("adult", rel)
        self.assertTrue(server._play_ticket_ok("/api/adult/file/video.mp4", {"rel": [rel], "pt": [tok]}))
        self.assertTrue(server._play_ticket_ok("/api/adult/stream", {"rel": [rel], "pt": [tok], "q": ["720p"]}))
        self.assertFalse(server._play_ticket_ok("/api/adult/file/video.mp4", {"rel": ["movies/other.mp4"], "pt": [tok]}))
        self.assertFalse(server._play_ticket_ok("/api/adult/stream", {"rel": ["movies/other.mp4"], "pt": [tok]}))
        self.assertFalse(server._play_ticket_ok("/api/adult/file/video.mp4", {"rel": [rel], "pt": ["bogus"]}))
        self.assertFalse(server._play_ticket_ok("/api/adult/movies", {"rel": [rel], "pt": [tok]}))


if __name__ == "__main__":
    unittest.main()
