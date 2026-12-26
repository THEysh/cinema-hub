# -*- coding: utf-8 -*-
"""两级内容分级锁（L1 纯净模式 ↔ L2 完整模式，6 位数字 PIN 码）。

设计原则：
  - 未配置 `ADULT_PIN` 时默认保持 L2（完全兼容老用户）。
  - 配置 6 位数字 `ADULT_PIN` 后，所有新会话默认处于 L1 纯净模式（前后端双隔离）。
  - 输入正确 6 位 PIN 后，签发 HttpOnly + SameSite=Lax 的 Session Cookie（关闭浏览器即失效），
    不再做无操作超时自动踢回，完全由用户在系统设置或顶栏自由切换 L1 ↔ L2。
  - 修改或清空 PIN 码后，HMAC 密钥随之变化，所有旧解锁 Cookie 立刻作废。
  - 防暴力试错：单 IP 连续输错 5 次锁定 5 分钟（返回 429 与剩余秒数）。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
import time
from typing import Any, Dict, Optional, Tuple

COOKIE_NAME = "mpj_adult_l2"
_PIN_RE = re.compile(r"^\d{6}$")

_MAX_FAILS = 5
_LOCKOUT_SEC = 300.0

_FAIL_LOCK = threading.Lock()
# ip -> [fail_count, locked_until_epoch]
_FAIL_STATE: Dict[str, list] = {}


def get_pin() -> str:
    raw = (os.environ.get("ADULT_PIN") or "").strip()
    return raw if _PIN_RE.match(raw) else ""


def is_pin_enabled() -> bool:
    return bool(get_pin())


def has_admin_password() -> bool:
    return bool((os.environ.get("FINDER_USER") or "").strip() and (os.environ.get("FINDER_PASS") or "").strip())


def validate_pin_format(pin: str) -> bool:
    return bool(_PIN_RE.match((pin or "").strip()))


def _signing_key(pin: str) -> bytes:
    salt = os.environ.get("FINDER_PASS") or "cinema-hub-tier-v1"
    return hashlib.sha256(f"tier-l2|{salt}|{pin}".encode("utf-8")).digest()


def make_unlock_cookie() -> str:
    pin = get_pin()
    if not pin:
        return ""
    sig = hmac.new(_signing_key(pin), b"l2-unlocked", hashlib.sha256).hexdigest()[:32]
    return f"l2.{sig}"


def verify_unlock_cookie(val: str) -> bool:
    """校验解锁 Cookie 是否有效（改 PIN 立即作废）。"""
    pin = get_pin()
    if not pin:
        return True
    if not val or "." not in val:
        return False
    prefix, sig = val.strip().split(".", 1)
    if prefix != "l2":
        return False
    expected = hmac.new(_signing_key(pin), b"l2-unlocked", hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(sig, expected)


def _extract_cookie(handler) -> str:
    raw = ""
    try:
        raw = handler.headers.get("Cookie") or ""
    except Exception:  # noqa: BLE001
        return ""
    for part in raw.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == COOKIE_NAME:
            return v.strip()
    return ""


def adult_allowed_for_handler(handler) -> bool:
    if not is_pin_enabled():
        return True
    return verify_unlock_cookie(_extract_cookie(handler))


def tier_state_for_handler(handler) -> Dict[str, Any]:
    enabled = is_pin_enabled()
    can_reset = has_admin_password()
    if not enabled:
        return {
            "ok": True,
            "tier": "L2",
            "pin_enabled": False,
            "adult_allowed": True,
            "can_reset_by_admin_pass": can_reset,
        }
    ok = verify_unlock_cookie(_extract_cookie(handler))
    return {
        "ok": True,
        "tier": "L2" if ok else "L1",
        "pin_enabled": True,
        "adult_allowed": ok,
        "can_reset_by_admin_pass": can_reset,
    }


def build_set_cookie_header(cookie_val: str) -> str:
    # Session Cookie（不设 Max-Age / Expires）：关闭浏览器即自动失效
    return f"{COOKIE_NAME}={cookie_val}; Path=/; HttpOnly; SameSite=Lax"


def build_clear_cookie_header() -> str:
    return f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"


def _client_ip(handler) -> str:
    try:
        fwd = (handler.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if fwd:
            return fwd
    except Exception:  # noqa: BLE001
        pass
    try:
        return str(handler.client_address[0])
    except Exception:  # noqa: BLE001
        return "local"


def attempt_unlock(pin_input: str, client_ip: str = "local", now: Optional[float] = None) -> Tuple[int, Dict[str, Any], Optional[str]]:
    """尝试使用 6 位 PIN 解锁 L2。返回 (http_status, json_body, set_cookie_header_or_none)。"""
    ts = time.time() if now is None else float(now)
    expected_pin = get_pin()
    if not expected_pin:
        return 200, {"ok": True, "tier": "L2", "adult_allowed": True, "pin_enabled": False}, None

    with _FAIL_LOCK:
        st = _FAIL_STATE.get(client_ip)
        if st and st[1] > ts:
            retry = max(1, int(st[1] - ts))
            return 429, {
                "ok": False,
                "error": f"密码输错次数过多，请 {retry} 秒后再试",
                "retry_after": retry,
            }, None

    cleaned = str(pin_input or "").strip()
    if not validate_pin_format(cleaned) or not hmac.compare_digest(cleaned, expected_pin):
        with _FAIL_LOCK:
            st = _FAIL_STATE.get(client_ip)
            fails = (st[0] if st and st[1] <= ts else 0) + 1
            if fails >= _MAX_FAILS:
                _FAIL_STATE[client_ip] = [0, ts + _LOCKOUT_SEC]
                return 429, {
                    "ok": False,
                    "error": f"连续输错 {_MAX_FAILS} 次，已锁定 {int(_LOCKOUT_SEC // 60)} 分钟",
                    "retry_after": int(_LOCKOUT_SEC),
                }, None
            _FAIL_STATE[client_ip] = [fails, 0.0]
            left_tries = _MAX_FAILS - fails
        return 403, {
            "ok": False,
            "error": f"PIN 码错误（还可尝试 {left_tries} 次）",
            "attempts_left": left_tries,
        }, None

    with _FAIL_LOCK:
        _FAIL_STATE.pop(client_ip, None)

    cookie_val = make_unlock_cookie()
    return 200, {
        "ok": True,
        "tier": "L2",
        "pin_enabled": True,
        "adult_allowed": True,
    }, build_set_cookie_header(cookie_val)


def client_ip_of(handler) -> str:
    return _client_ip(handler)


def reset_fail_counters() -> None:
    with _FAIL_LOCK:
        _FAIL_STATE.clear()


def attempt_reset_with_admin_pass(
    admin_password: str,
    new_pin: str = "",
    client_ip: str = "local",
    override_state_dir: Optional[str] = None,
    now: Optional[float] = None,
) -> Tuple[int, Dict[str, Any], Optional[str]]:
    """通过管理员登录密码（FINDER_PASS）验证并重置/清空 6 位 PIN 码。"""
    import settings_store

    ts = time.time() if now is None else float(now)
    if not has_admin_password():
        return 400, {
            "ok": False,
            "error": "未开启管理员登录密码，请在宿主机执行 docker exec finder python tier_guard.py --reset 重置",
        }, None

    lock_key = f"reset:{client_ip}"
    with _FAIL_LOCK:
        st = _FAIL_STATE.get(lock_key)
        if st and st[1] > ts:
            retry = max(1, int(st[1] - ts))
            return 429, {
                "ok": False,
                "error": f"管理员密码输错次数过多，请 {retry} 秒后再试",
                "retry_after": retry,
            }, None

    expected_admin = (os.environ.get("FINDER_PASS") or "").strip()
    if not hmac.compare_digest(str(admin_password or "").strip(), expected_admin):
        with _FAIL_LOCK:
            st = _FAIL_STATE.get(lock_key)
            fails = (st[0] if st and st[1] <= ts else 0) + 1
            if fails >= _MAX_FAILS:
                _FAIL_STATE[lock_key] = [0, ts + _LOCKOUT_SEC]
                return 429, {
                    "ok": False,
                    "error": f"管理员密码连续输错 {_MAX_FAILS} 次，已锁定 {int(_LOCKOUT_SEC // 60)} 分钟",
                    "retry_after": int(_LOCKOUT_SEC),
                }, None
            _FAIL_STATE[lock_key] = [fails, 0.0]
            left_tries = _MAX_FAILS - fails
        return 403, {
            "ok": False,
            "error": f"管理员登录密码不正确（还可尝试 {left_tries} 次）",
            "attempts_left": left_tries,
        }, None

    clean_new = str(new_pin or "").strip()
    if clean_new and not validate_pin_format(clean_new):
        return 400, {"ok": False, "error": "新 PIN 码必须是 6 位纯数字（留空表示关闭分级锁）"}, None

    with _FAIL_LOCK:
        _FAIL_STATE.pop(lock_key, None)
        _FAIL_STATE.pop(client_ip, None)

    if clean_new:
        settings_store.update_settings({"values": {"adult_pin": clean_new}}, override_state_dir)
        os.environ["ADULT_PIN"] = clean_new
        cookie_val = make_unlock_cookie()
        return 200, {
            "ok": True,
            "tier": "L2",
            "pin_enabled": True,
            "adult_allowed": True,
            "msg": "已重设新的 6 位 PIN 码并解锁 L2 完整模式",
        }, build_set_cookie_header(cookie_val)

    settings_store.update_settings({"clear_secrets": ["adult_pin"]}, override_state_dir)
    os.environ["ADULT_PIN"] = ""
    return 200, {
        "ok": True,
        "tier": "L2",
        "pin_enabled": False,
        "adult_allowed": True,
        "msg": "已清空 PIN 码并关闭内容分级锁",
    }, build_clear_cookie_header()


def cli_reset(override_state_dir: Optional[str] = None) -> None:
    """宿主机命令行一键清空 PIN 码：docker exec finder python tier_guard.py --reset"""
    import settings_store

    settings_store.update_settings({"clear_secrets": ["adult_pin"]}, override_state_dir)
    os.environ["ADULT_PIN"] = ""
    print("[tier_guard] 已清空内容分级 PIN 码。如容器正在运行，请刷新页面或重启容器生效。")


if __name__ == "__main__":
    import sys

    if "--reset" in sys.argv:
        cli_reset()
    else:
        print("用法: python tier_guard.py --reset   # 清空内容分级 6 位 PIN 码")
