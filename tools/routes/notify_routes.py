# -*- coding: utf-8 -*-
"""消息推送通知（/api/notify/*）HTTP GET & POST 路由处理器。"""

import notifier


def handle_get(handler, path, qs, srv) -> bool:  # noqa: ARG001
    if path == "/api/notify/status":
        handler._json(notifier.status())
        return True
    return False


def handle_post(handler, path, payload, srv) -> bool:  # noqa: ARG001
    if path == "/api/notify/test":
        try:
            ov = payload if isinstance(payload, dict) else {}
            res = notifier.test_send(ov if ov else None)
            handler._json(res, 200 if res.get("ok") else 400)
        except Exception as exc:  # noqa: BLE001
            handler._err(exc)
        return True
    return False
