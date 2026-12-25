# -*- coding: utf-8 -*-
"""端到端 HTTP 冒烟测试 + atomic_io 写盘重试单测。

在不依赖真实 qBittorrent / M-Team / TMDB 外网的情况下，启动本地临时
`ThreadingHTTPServer(("127.0.0.1", 0), server.H)`，验证核心 API 路由返回
HTTP 200 与合法 JSON，防止后续模块化拆解时引入回归或 500 崩溃。
"""

import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import atomic_io
import server


class AtomicIOTests(unittest.TestCase):
    def test_atomic_write_json_recovers_from_transient_permission_error(self):
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "state.json")
            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(src, dst):
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise PermissionError("simulated WinError 32 lock")
                return real_replace(src, dst)

            with mock.patch.object(atomic_io.os, "replace", side_effect=flaky_replace), \
                 mock.patch.object(atomic_io.time, "sleep", return_value=None):
                atomic_io.atomic_write_json(target, {"ok": True, "v": 2})

            self.assertEqual(calls["n"], 3)
            with open(target, "r", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"ok": True, "v": 2})
            # 确保没有残留 .tmp 文件
            self.assertEqual(os.listdir(td), ["state.json"])

    def test_atomic_write_json_cleans_tmp_when_retries_exhausted(self):
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "state.json")
            with mock.patch.object(atomic_io.os, "replace", side_effect=PermissionError("locked")), \
                 mock.patch.object(atomic_io.time, "sleep", return_value=None):
                with self.assertRaises(PermissionError):
                    atomic_io.atomic_write_json(target, {"ok": False}, retries=2)
            self.assertEqual(os.listdir(td), [])


class _FakeQB:
    """最小可用的 qB 客户端替身，供 HTTP 冒烟测试使用。"""

    def info(self):
        return []

    def transfer_info(self):
        return {"dl_info_speed": 0, "up_info_speed": 0}

    def sync_maindata(self):
        return {"server_state": {"dl_info_speed": 0, "up_info_speed": 0}, "torrents": {}}

    def preferences(self):
        return {"save_path": "/downloads"}


class _QuietHandler(server.Handler):
    def log_message(self, format, *args):  # noqa: A002
        pass


class HttpSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
        cls._port = cls._srv.server_address[1]
        cls._thread = threading.Thread(target=cls._srv.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls._srv.shutdown()
        cls._srv.server_close()

    def _get_json(self, path: str):
        url = f"http://127.0.0.1:{self._port}{path}"
        with urllib.request.urlopen(url, timeout=8) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body)

    def test_ping_and_portal(self):
        code, data = self._get_json("/api/ping")
        self.assertEqual(code, 200)
        self.assertIsInstance(data, dict)

        with mock.patch.object(server, "QB_CLIENT", _FakeQB()):
            code, portal = self._get_json("/api/portal")
        self.assertEqual(code, 200)
        self.assertIn("scope", portal)
        self.assertIn("qbittorrent", portal)

    def test_jobs_and_settings(self):
        with mock.patch.object(server, "QB_CLIENT", _FakeQB()):
            code, jobs = self._get_json("/api/jobs")
        self.assertEqual(code, 200)
        self.assertIsInstance(jobs, dict)

        code, cfg = self._get_json("/api/settings")
        self.assertEqual(code, 200)
        self.assertIsInstance(cfg, dict)

    def test_brush_status_and_qb_import_status(self):
        with mock.patch.object(server, "QB_CLIENT", _FakeQB()):
            code, st = self._get_json("/api/brush/status")
        self.assertEqual(code, 200)
        self.assertIsInstance(st, dict)

        code, imp = self._get_json("/api/qb/import/status")
        self.assertEqual(code, 200)
        self.assertIsInstance(imp, dict)

    def test_mteam_cards_overview_smoke(self):
        fake_overview = {
            "ok": True,
            "configured": True,
            "balance": 0,
            "stats": {},
            "floors": {},
            "ts": 1,
        }
        with mock.patch.object(server.mteam_cards, "get_overview", return_value=fake_overview):
            code, ov = self._get_json("/api/mteam/cards/overview")
        self.assertEqual(code, 200)
        self.assertTrue(ov.get("ok"))

    def test_notify_status_smoke(self):
        code, st = self._get_json("/api/notify/status")
        self.assertEqual(code, 200)
        self.assertTrue(st.get("ok"))
        self.assertIn("channels", st)
        self.assertIn("events", st)


if __name__ == "__main__":
    unittest.main()
