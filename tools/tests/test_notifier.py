# -*- coding: utf-8 -*-
"""多通道消息推送引擎（tools/notifier.py：Bark + MeoW）单元测试。"""

import os
import sys
import tempfile
import unittest
from unittest import mock

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import notifier
import settings_store


class NotifierTests(unittest.TestCase):
    def setUp(self):
        notifier._COOLDOWN_AT.clear()
        notifier._HISTORY.clear()

    def test_meow_payload_format_with_app_icon(self):
        with mock.patch.object(notifier, "_http_post_json", return_value=(True, "")) as m_post:
            res = notifier.test_send({"NOTIFY_MEOW_URL": "https://api.chuckfang.com/my_nick"})
            self.assertTrue(res["ok"])
            self.assertEqual(res["results"][0]["channel"], "meow")
            url, payload = m_post.call_args[0]
            self.assertEqual(url, "https://api.chuckfang.com/my_nick")
            self.assertEqual(payload["category"], "CinemaHub")
            self.assertEqual(payload["imgUrl"], notifier.DEFAULT_APP_ICON)
            self.assertIn("Cinema Hub", payload["title"])
            self.assertTrue(payload["msg"])

    def test_settings_store_apply_to_runtime_syncs_meow_and_pin_env(self):
        with tempfile.TemporaryDirectory() as td:
            meow_url = "https://api.chuckfang.com/demo_nick"
            with mock.patch.dict(os.environ, {"NOTIFY_MEOW_URL": "", "NOTIFY_BARK_URL": "", "ADULT_PIN": ""}, clear=False):
                settings_store.update_settings(
                    {"values": {"notify_meow_url": meow_url, "adult_pin": "246810"}},
                    override_state_dir=td,
                )
                settings_store.apply_to_runtime(None, None, override_state_dir=td)
                self.assertEqual(os.environ.get("NOTIFY_MEOW_URL"), meow_url)
                self.assertEqual(os.environ.get("ADULT_PIN"), "246810")
                self.assertEqual(notifier.active_channels(), ["meow"])

    def test_bark_icon_cooldown_and_event_switch(self):
        env = {
            "NOTIFY_BARK_URL": "https://api.day.app/testkey",
            "NOTIFY_MEOW_URL": "",
            "NOTIFY_ON_THROTTLE": "1",
            "NOTIFY_ON_ORGANIZE": "0",
        }
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(notifier, "_http_post_json", return_value=(True, "")) as m_post:
            r_off = notifier.send("organize", "入库", "测试", sync=True)
            self.assertEqual(r_off.get("skipped"), "disabled")
            self.assertEqual(m_post.call_count, 0)

            r1 = notifier.send("throttle", "限流", "第 1 次", sync=True, cooldown=600)
            self.assertTrue(r1["ok"])
            self.assertEqual(m_post.call_count, 1)
            self.assertEqual(m_post.call_args[0][1].get("icon"), notifier.DEFAULT_APP_ICON)

            r2 = notifier.send("throttle", "限流", "第 2 次", sync=True, cooldown=600)
            self.assertEqual(r2.get("skipped"), "cooldown")
            self.assertEqual(m_post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
