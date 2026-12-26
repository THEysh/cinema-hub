# -*- coding: utf-8 -*-
"""两级内容分级锁（tools/tier_guard.py + /api/tier/* + L1 全链路拦截）单元测试。"""

import http.server
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import server
import tier_guard


class TierGuardUnitTests(unittest.TestCase):
    def setUp(self):
        tier_guard.reset_fail_counters()

    def test_disabled_by_default_allows_l2(self):
        with mock.patch.dict(os.environ, {"ADULT_PIN": ""}, clear=False):
            self.assertFalse(tier_guard.is_pin_enabled())
            self.assertTrue(tier_guard.verify_unlock_cookie(""))

    def test_cookie_sign_verify_and_pin_change_invalidation(self):
        with mock.patch.dict(os.environ, {"ADULT_PIN": "246810"}, clear=False):
            self.assertTrue(tier_guard.is_pin_enabled())
            ck = tier_guard.make_unlock_cookie()
            self.assertTrue(tier_guard.verify_unlock_cookie(ck))

            # 篡改签名必拒
            bad_ck = ck[:-4] + "0000"
            self.assertFalse(tier_guard.verify_unlock_cookie(bad_ck))

        # 修改 PIN 码后，旧 Cookie 立刻作废
        with mock.patch.dict(os.environ, {"ADULT_PIN": "999999"}, clear=False):
            self.assertFalse(tier_guard.verify_unlock_cookie(ck))

    def test_bruteforce_lockout_after_5_failures(self):
        with mock.patch.dict(os.environ, {"ADULT_PIN": "123456"}, clear=False):
            for i in range(4):
                code, body, ck = tier_guard.attempt_unlock("000000", client_ip="10.0.0.8", now=1000.0 + i)
                self.assertEqual(code, 403)
                self.assertIsNone(ck)
                self.assertEqual(body["attempts_left"], 4 - i)

            code, body, ck = tier_guard.attempt_unlock("000000", client_ip="10.0.0.8", now=1010.0)
            self.assertEqual(code, 429)
            self.assertGreaterEqual(body["retry_after"], 290)

            code2, _body2, ck2 = tier_guard.attempt_unlock("123456", client_ip="10.0.0.8", now=1050.0)
            self.assertEqual(code2, 429)
            self.assertIsNone(ck2)

            code3, body3, ck3 = tier_guard.attempt_unlock("123456", client_ip="10.0.0.8", now=1400.0)
            self.assertEqual(code3, 200)
            self.assertTrue(body3["adult_allowed"])
            self.assertIn("HttpOnly", ck3)
            self.assertNotIn("Max-Age", ck3)

    def test_admin_password_reset_lockout_and_new_pin(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"ADULT_PIN": "123456", "FINDER_USER": "admin", "FINDER_PASS": "adminpass99", "STATE_DIR": td}, clear=False):
                self.assertTrue(tier_guard.has_admin_password())
                # 错误密码连续 5 次触发 429 锁定
                for i in range(4):
                    code, body, _ = tier_guard.attempt_reset_with_admin_pass(
                        "wrong", new_pin="654321", client_ip="10.0.0.9", now=2000.0 + i, override_state_dir=td
                    )
                    self.assertEqual(code, 403)
                    self.assertEqual(body["attempts_left"], 4 - i)
                code5, body5, _ = tier_guard.attempt_reset_with_admin_pass(
                    "wrong", new_pin="654321", client_ip="10.0.0.9", now=2010.0, override_state_dir=td
                )
                self.assertEqual(code5, 429)
                self.assertGreaterEqual(body5["retry_after"], 290)

                # 冷却期满后使用正确密码重设新 PIN
                code_ok, body_ok, ck = tier_guard.attempt_reset_with_admin_pass(
                    "adminpass99", new_pin="654321", client_ip="10.0.0.9", now=2400.0, override_state_dir=td
                )
                self.assertEqual(code_ok, 200)
                self.assertTrue(body_ok["ok"])
                self.assertTrue(body_ok["pin_enabled"])
                self.assertEqual(os.environ.get("ADULT_PIN"), "654321")
                self.assertIn("mpj_adult_l2=", ck)

                # 使用正确密码留空 new_pin 直接关闭分级锁
                code_clr, body_clr, _ = tier_guard.attempt_reset_with_admin_pass(
                    "adminpass99", new_pin="", client_ip="10.0.0.9", now=2410.0, override_state_dir=td
                )
                self.assertEqual(code_clr, 200)
                self.assertFalse(body_clr["pin_enabled"])
                self.assertEqual(os.environ.get("ADULT_PIN"), "")

    def test_cli_reset_clears_pin(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"ADULT_PIN": "888888", "STATE_DIR": td}, clear=False):
                tier_guard.cli_reset(override_state_dir=td)
                self.assertEqual(os.environ.get("ADULT_PIN"), "")


class _QuietHandler(server.Handler):
    def log_message(self, format, *args):  # noqa: A002
        pass


class TierHttpIntegrationTests(unittest.TestCase):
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

    def setUp(self):
        tier_guard.reset_fail_counters()

    def _req(self, method: str, path: str, body=None, cookie: str = ""):
        url = f"http://127.0.0.1:{self._port}{path}"
        headers = {}
        data = None
        if cookie:
            headers["Cookie"] = cookie
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8")), resp.headers.get("Set-Cookie") or ""
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), exc.headers.get("Set-Cookie") or ""

    def test_l1_blocks_adult_and_pin_tamper_then_unlocks_and_locks(self):
        with mock.patch.dict(os.environ, {"ADULT_PIN": "654321"}, clear=False):
            code, st, _ = self._req("GET", "/api/tier/status")
            self.assertEqual(code, 200)
            self.assertEqual(st["tier"], "L1")
            self.assertFalse(st["adult_allowed"])

            code, body, _ = self._req("GET", "/api/adult/movies")
            self.assertEqual(code, 403)
            self.assertFalse(body["ok"])

            code, body, _ = self._req("POST", "/api/settings", {"clear_secrets": ["adult_pin"]})
            self.assertEqual(code, 403)

            code, body, set_ck = self._req("POST", "/api/tier/unlock", {"pin": "654321"})
            self.assertEqual(code, 200)
            self.assertEqual(body["tier"], "L2")
            self.assertIn("mpj_adult_l2=", set_ck)
            ck_pair = set_ck.split(";", 1)[0]

            code, st2, _ = self._req("GET", "/api/tier/status", cookie=ck_pair)
            self.assertEqual(code, 200)
            self.assertEqual(st2["tier"], "L2")
            self.assertTrue(st2["adult_allowed"])

            code, st3, clr_ck = self._req("POST", "/api/tier/lock", {}, cookie=ck_pair)
            self.assertEqual(code, 200)
            self.assertEqual(st3["tier"], "L1")
            self.assertIn("Max-Age=0", clr_ck)


if __name__ == "__main__":
    unittest.main()
