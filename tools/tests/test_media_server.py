#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media_server.py 单元测试（Jellyfin / Emby 抽象层、自动探测、深链、鉴权、ID 校验）。"""

import json
import os
import sys
import unittest
from unittest import mock

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import media_server as ms  # noqa: E402


class _FakeResp:
    def __init__(self, body, status=200):
        self._raw = json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else body
        self.status = status

    def read(self, n=-1):
        return self._raw if n < 0 else self._raw[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestMediaServer(unittest.TestCase):
    def setUp(self):
        ms.invalidate_cache()

    def tearDown(self):
        ms.invalidate_cache()

    def test_infer_kind_from_info(self):
        self.assertEqual(ms.infer_kind_from_info({"ProductName": "Jellyfin Server", "Version": "10.10.3"}), "jellyfin")
        self.assertEqual(ms.infer_kind_from_info({"ProductName": "Emby Server", "Version": "4.8.10.0"}), "emby")
        self.assertEqual(ms.infer_kind_from_info({"ServerName": "My Emby NAS", "Version": "4.8.10"}), "emby")
        self.assertEqual(ms.infer_kind_from_info({"ServerName": "Home", "Version": "4.8.8.0"}), "emby")
        self.assertEqual(ms.infer_kind_from_info({"ServerName": "Home", "Version": "10.9.11"}), "jellyfin")

    def test_item_id_validation_supports_both_jellyfin_and_emby(self):
        # Jellyfin 32-char hex UUID
        self.assertTrue(ms.is_valid_item_id("a1b2c3d4e5f60718293a4b5c6d7e8f90"))
        # Emby short numeric ID
        self.assertTrue(ms.is_valid_item_id("42"))
        self.assertTrue(ms.is_valid_item_id("123456"))
        # Reject traversal / injection
        self.assertFalse(ms.is_valid_item_id(""))
        self.assertFalse(ms.is_valid_item_id("../etc/passwd"))
        self.assertFalse(ms.is_valid_item_id("123?foo=bar"))

    def test_jellyfin_vs_emby_urls_and_headers(self):
        jf = ms.JellyfinClient("http://192.168.1.10:8096", "secret_jf")
        self.assertEqual(jf.api_url("/Items?Limit=10"), "http://192.168.1.10:8096/Items?Limit=10")
        self.assertEqual(jf.stream_path("abc123"), "/Videos/abc123/stream?static=true")
        self.assertIn("Authorization", jf.auth_headers())
        self.assertNotIn("X-Emby-Token", jf.auth_headers())
        self.assertEqual(
            jf.web_item_url("http://192.168.1.10:8096", "abc123", "srv1"),
            "http://192.168.1.10:8096/web/#/details?id=abc123&serverId=srv1",
        )
        self.assertEqual(
            jf.web_apikeys_url("http://192.168.1.10:8096"),
            "http://192.168.1.10:8096/web/index.html#!/apikeys.html",
        )

        em = ms.EmbyClient("http://192.168.1.10:8096", "secret_emby")
        self.assertEqual(em.api_url("/Items?Limit=10"), "http://192.168.1.10:8096/emby/Items?Limit=10")
        # Avoid double /emby/emby when base_url already ends with /emby
        em_sub = ms.EmbyClient("http://192.168.1.10:8096/emby", "secret_emby")
        self.assertEqual(em_sub.api_url("/Items?Limit=10"), "http://192.168.1.10:8096/emby/Items?Limit=10")
        self.assertEqual(em.stream_path("42"), "/emby/Videos/42/stream?static=true")
        self.assertIn("/emby/Videos/42/stream.mp4?", em.stream_path("42", quality="720p"))
        self.assertIn("maxWidth=1280", em.stream_path("42", quality="720p"))
        self.assertIn("videoBitrate=4000000", em.stream_path("42", quality="720p"))
        jf = ms.JellyfinClient("http://127.0.0.1:8096", "secret_jf")
        self.assertEqual(jf.stream_path("abc"), "/Videos/abc/stream?static=true")
        self.assertIn("/Videos/abc/stream.mp4?", jf.stream_path("abc", quality="1080p"))
        self.assertIn("maxWidth=1920", jf.stream_path("abc", quality="1080p"))
        self.assertIn("maxWidth=854", jf.stream_path("abc", quality="480p"))
        self.assertEqual(em.auth_headers().get("X-Emby-Token"), "secret_emby")
        self.assertEqual(
            em.web_item_url("http://192.168.1.10:8096", "42", "srv2"),
            "http://192.168.1.10:8096/web/index.html#!/item?id=42&serverId=srv2",
        )
        self.assertEqual(
            em.web_apikeys_url("http://192.168.1.10:8096"),
            "http://192.168.1.10:8096/web/index.html#!/apikeys",
        )

    def test_fingerprint_and_auto_detect_cache(self):
        fake_opener = mock.Mock()
        fake_opener.open.return_value = _FakeResp(
            {"ProductName": "Emby Server", "ServerName": "LivingRoom", "Version": "4.8.10.0", "Id": "emby-sid-1"}
        )
        fp = ms.fingerprint_server("http://127.0.0.1:26297", opener=fake_opener)
        self.assertIsNotNone(fp)
        self.assertEqual(fp["server_type"], "emby")
        self.assertEqual(fp["server_id"], "emby-sid-1")
        # Cached auto detection should not re-hit network
        self.assertEqual(ms.detect_kind("http://127.0.0.1:26297", configured_type="auto"), "emby")
        # Explicit override wins over auto cache
        self.assertEqual(ms.detect_kind("http://127.0.0.1:26297", configured_type="jellyfin"), "jellyfin")
        meta = ms.detected_meta("http://127.0.0.1:26297", configured_type="auto")
        self.assertEqual(meta["type"], "emby")
        self.assertEqual(meta["display_name"], "Emby")
        self.assertEqual(meta["version"], "4.8.10.0")


if __name__ == "__main__":
    unittest.main()
