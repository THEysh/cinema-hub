# -*- coding: utf-8 -*-
"""多通道消息推送引擎（tools/notifier.py）单元测试。"""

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

    def test_webhook_payload_auto_detects_platforms(self):
        wecom = notifier._build_webhook_payload(
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc",
            "新片入库",
            "沙丘2",
            "organize",
        )
        self.assertEqual(wecom["msgtype"], "markdown")
        self.assertIn("沙丘2", wecom["markdown"]["content"])

        ding = notifier._build_webhook_payload(
            "https://oapi.dingtalk.com/robot/send?access_token=xyz",
            "限流告警",
            "静默 120 秒",
            "throttle",
        )
        self.assertEqual(ding["msgtype"], "markdown")
        self.assertEqual(ding["markdown"]["title"], "限流告警")

        feishu = notifier._build_webhook_payload(
            "https://open.feishu.cn/open-apis/bot/v2/hook/123",
            "标题",
            "内容",
            "test",
        )
        self.assertEqual(feishu["msg_type"], "text")
        self.assertIn("内容", feishu["content"]["text"])

        generic = notifier._build_webhook_payload(
            "https://example.com/hook",
            "标题",
            "内容",
            "daily_ul_cap",
        )
        self.assertEqual(generic["source"], "cinema-hub")
        self.assertEqual(generic["event"], "daily_ul_cap")

    def test_pushplus_auto_detect_raw_32hex_and_prefix_and_serverchan(self):
        raw_token = "c93a1b2c3d4e5f60718293a4b5c6d7e8"
        self.assertTrue(notifier._is_pushplus_key(raw_token))
        self.assertTrue(notifier._is_pushplus_key("pushplus:" + raw_token))
        self.assertFalse(notifier._is_pushplus_key("SCT1234567890abcdef1234567890abcd"))

        with mock.patch.object(notifier, "_http_post_json", return_value=(True, "")) as m_post:
            res = notifier.test_send({"NOTIFY_SCKEY": raw_token})
            self.assertTrue(res["ok"])
            self.assertEqual(res["results"][0]["channel"], "pushplus")
            self.assertEqual(m_post.call_args[0][0], "https://www.pushplus.plus/send")
            self.assertEqual(m_post.call_args[0][1]["token"], raw_token)

    def test_settings_store_apply_to_runtime_syncs_notify_and_pin_env(self):
        with tempfile.TemporaryDirectory() as td:
            tok = "c93a1b2c3d4e5f60718293a4b5c6d7e8"
            with mock.patch.dict(os.environ, {"NOTIFY_SCKEY": "", "ADULT_PIN": ""}, clear=False):
                settings_store.update_settings(
                    {"values": {"notify_sckey": tok, "adult_pin": "246810"}},
                    override_state_dir=td,
                )
                settings_store.apply_to_runtime(None, None, override_state_dir=td)
                self.assertEqual(os.environ.get("NOTIFY_SCKEY"), tok)
                self.assertEqual(os.environ.get("ADULT_PIN"), "246810")
                self.assertEqual(notifier.active_channels(), ["pushplus"])

    def test_send_respects_cooldown_and_event_switch(self):
        env = {
            "NOTIFY_BARK_URL": "https://api.day.app/testkey",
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

            r2 = notifier.send("throttle", "限流", "第 2 次", sync=True, cooldown=600)
            self.assertEqual(r2.get("skipped"), "cooldown")
            self.assertEqual(m_post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
