# -*- coding: utf-8 -*-
"""两级内容分级锁（L1 纯净模式 ↔ L2 完整模式，6 位数字 PIN 码）。

设计原则：
  - 未配置 `ADULT_PIN` 时默认保持 L2（完全兼容老用户）。
  - 配置 6 位数字 `ADULT_PIN` 后，所有新会话默认处于 L1 纯净模式（前后端双隔离）。
  - 输入正确 6 位 PIN 后，签发 HttpOnly + SameSite=Lax 的 Session Cookie（关闭浏览器即失效），
    同时在签名字串内嵌入过期时间戳，默认 30 分钟无操作自动过期落锁；活跃访问自动滑动续期。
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
_DEFAULT_UNLOCK_MIN = 30
_MIN_UNLOCK_MIN = 5
_MAX_UNLOCK_MIN = 240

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


def get_unlock_minutes() -> int:
    raw = (os.environ.get("ADULT_UNLOCK_MINUTES") or "").strip()
    try:
        n = int(raw) if raw else _DEFAULT_UNLOCK_MIN
    except ValueError:
        n = _DEFAULT_UNLOCK_MIN
    return max(_MIN_UNLOCK_MIN, min(_MAX_UNLOCK_MIN, n))


def validate_pin_format(pin: str) -> bool:
    return bool(_PIN_RE.match((pin or "").strip()))


def _signing_key(pin: str) -> bytes:
    # 混入进程级/配置级固定前缀 + PIN，修改 PIN 后所有旧 Cookie 立刻失效
    salt = os.environ.get("FINDER_PASS") or "cinema-hub-tier-v1"
    return hashlib.sha256(f"tier-l2|{salt}|{pin}".encode("utf-8")).digest()


def make_unlock_cookie(now: Optional[float] = None) -> str:
    pin = get_pin()
    if not pin:
        return ""
    ts = time.time() if now is None else float(now)
    exp = int(ts + get_unlock_minutes() * 60)
    sig = hmac.new(_signing_key(pin), str(exp).encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{exp}.{sig}"


def verify_unlock_cookie(val: str, now: Optional[float] = None) -> Tuple[bool, int]:
    """校验解锁 Cookie，返回 (是否有效, 剩余有效秒数)。"""
    pin = get_pin()
    if not pin:
        return True, 0
    if not val or "." not in val:
        return False, 0
    parts = val.strip().split(".", 1)
    if len(parts) != 2:
        return False, 0
    exp_str, sig = parts
    try:
        exp = int(exp_str)
    except ValueError:
        return False, 0
    ts = time.time() if now is None else float(now)
    left = int(exp - ts)
    if left <= 0:
        return False, 0
    expected = hmac.new(_signing_key(pin), exp_str.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        return False, 0
    return True, left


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


def adult_allowed_for_handler(handler, now: Optional[float] = None) -> bool:
    if not is_pin_enabled():
        return True
    ok, _left = verify_unlock_cookie(_extract_cookie(handler), now=now)
    return ok


def tier_state_for_handler(handler, now: Optional[float] = None) -> Dict[str, Any]:
    enabled = is_pin_enabled()
    mins = get_unlock_minutes()
    if not enabled:
        return {
            "ok": True,
            "tier": "L2",
            "pin_enabled": False,
            "adult_allowed": True,
            "unlock_left": 0,
            "unlock_minutes": mins,
        }
    ok, left = verify_unlock_cookie(_extract_cookie(handler), now=now)
    return {
        "ok": True,
        "tier": "L2" if ok else "L1",
        "pin_enabled": True,
        "adult_allowed": ok,
        "unlock_left": left if ok else 0,
        "unlock_minutes": mins,
    }


def build_set_cookie_header(cookie_val: str) -> str:
    # Session Cookie（不设 Max-Age / Expires）：关闭浏览器即自动失效
    return f"{COOKIE_NAME}={cookie_val}; Path=/; HttpOnly; SameSite=Lax"


def build_clear_cookie_header() -> str:
    return f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"


def should_renew_cookie(handler, now: Optional[float] = None) -> Optional[str]:
    """L2 活跃状态下剩余时长低于 80% 时返回刷新后的 Set-Cookie 值，实现无操作滑动过期。"""
    if not is_pin_enabled():
        return None
    ok, left = verify_unlock_cookie(_extract_cookie(handler), now=now)
    if not ok:
        return None
    full_sec = get_unlock_minutes() * 60
    if left < int(full_sec * 0.8):
        return build_set_cookie_header(make_unlock_cookie(now=now))
    return None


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

    cookie_val = make_unlock_cookie(now=ts)
    mins = get_unlock_minutes()
    return 200, {
        "ok": True,
        "tier": "L2",
        "pin_enabled": True,
        "adult_allowed": True,
        "unlock_left": mins * 60,
        "unlock_minutes": mins,
    }, build_set_cookie_header(cookie_val)


def client_ip_of(handler) -> str:
    return _client_ip(handler)


def reset_fail_counters() -> None:
    with _FAIL_LOCK:
        _FAIL_STATE.clear()
