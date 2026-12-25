# -*- coding: utf-8 -*-
"""多通道消息推送引擎（tools/notifier.py）单元测试。"""

import os
import sys
import unittest
from unittest import mock

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import notifier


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

    def test_send_respects_cooldown_and_event_switch(self):
        env = {
            "NOTIFY_BARK_URL": "https://api.day.app/testkey",
            "NOTIFY_ON_THROTTLE": "1",
            "NOTIFY_ON_ORGANIZE": "0",
        }
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(notifier, "_http_post_json", return_value=(True, "")) as m_post:
            # 关闭的事件直接跳过
            r_off = notifier.send("organize", "入库", "测试", sync=True)
            self.assertEqual(r_off.get("skipped"), "disabled")
            self.assertEqual(m_post.call_count, 0)

            # 首次发送成功
            r1 = notifier.send("throttle", "限流", "第 1 次", sync=True, cooldown=600)
            self.assertTrue(r1["ok"])
            self.assertEqual(m_post.call_count, 1)

            # 冷却期内去重跳过
            r2 = notifier.send("throttle", "限流", "第 2 次", sync=True, cooldown=600)
            self.assertEqual(r2.get("skipped"), "cooldown")
            self.assertEqual(m_post.call_count, 1)

    def test_test_send_multi_channel_and_history(self):
        ov = {
            "NOTIFY_TG_BOT_TOKEN": "123:ABC",
            "NOTIFY_TG_CHAT_ID": "999",
            "NOTIFY_SCKEY": "pushplus:tok123",
        }
        with mock.patch.object(notifier, "_http_post_json", return_value=(True, "")) as m_post:
            res = notifier.test_send(ov)
            self.assertTrue(res["ok"])
            self.assertTrue(res["all_ok"])
            self.assertEqual(len(res["results"]), 2)
            self.assertEqual(m_post.call_count, 2)
            st = notifier.status()
            self.assertEqual(len(st["history"]), 1)
            self.assertEqual(st["history"][0]["event"], "test")


if __name__ == "__main__":
    unittest.main()
