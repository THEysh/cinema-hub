# -*- coding: utf-8 -*-
"""内容分级（/api/tier/*）HTTP GET & POST 路由处理器。"""

import json

import tier_guard


def _send_json_with_cookie(handler, obj, code=200, set_cookie=None):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    if set_cookie:
        handler.send_header("Set-Cookie", set_cookie)
    handler.end_headers()
    handler.wfile.write(data)


def handle_get(handler, path, qs, srv) -> bool:  # noqa: ARG001
    if path == "/api/tier/status":
        st = tier_guard.tier_state_for_handler(handler)
        _send_json_with_cookie(handler, st, 200)
        return True
    return False


def handle_post(handler, path, payload, srv) -> bool:  # noqa: ARG001
    if path == "/api/tier/unlock":
        pin = str((payload or {}).get("pin") or "").strip()
        ip = tier_guard.client_ip_of(handler)
        code, body, set_cookie = tier_guard.attempt_unlock(pin, client_ip=ip)
        _send_json_with_cookie(handler, body, code, set_cookie=set_cookie)
        return True

    if path == "/api/tier/lock":
        body = {
            "ok": True,
            "tier": "L1" if tier_guard.is_pin_enabled() else "L2",
            "pin_enabled": tier_guard.is_pin_enabled(),
            "adult_allowed": not tier_guard.is_pin_enabled(),
            "can_reset_by_admin_pass": tier_guard.has_admin_password(),
        }
        _send_json_with_cookie(handler, body, 200, set_cookie=tier_guard.build_clear_cookie_header())
        return True

    if path == "/api/tier/reset":
        admin_pw = str((payload or {}).get("admin_password") or "").strip()
        new_pin = str((payload or {}).get("new_pin") or "").strip()
        ip = tier_guard.client_ip_of(handler)
        state_dir = getattr(srv, "STATE_DIR", None)
        code, body, set_cookie = tier_guard.attempt_reset_with_admin_pass(
            admin_pw, new_pin=new_pin, client_ip=ip, override_state_dir=state_dir
        )
        _send_json_with_cookie(handler, body, code, set_cookie=set_cookie)
        return True

    return False
