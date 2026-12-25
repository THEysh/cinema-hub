# -*- coding: utf-8 -*-
"""多通道消息推送引擎（Telegram / Bark / 企业微信 / 钉钉 / 飞书 / Server酱 / 通用 Webhook）。

设计原则：
  - 零第三方依赖（纯 stdlib `urllib.request`），不增加镜像体积。
  - 默认异步后台线程发送，绝不阻塞刷流引擎、整理入库或 HTTP 主链路。
  - 内置按事件维度的冷却去重（防限流/告警刷屏）与最近 20 条推送历史。
  - 所有凭据统一由 `settings_store.py` 托管（前端脱敏展示、支持系统设置热重载）。
"""

from __future__ import annotations

import collections
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

UA = "CinemaHub-Notifier/2.9"

_LOCK = threading.Lock()
_COOLDOWN_AT: Dict[str, float] = {}
_HISTORY: collections.deque = collections.deque(maxlen=20)

# 默认事件开关：只要配了任意推送通道即生效
EVENT_KEYS = {
    "organize": "NOTIFY_ON_ORGANIZE",
    "ratio_block": "NOTIFY_ON_RATIO_BLOCK",
    "throttle": "NOTIFY_ON_THROTTLE",
    "daily_ul_cap": "NOTIFY_ON_DAILY_UL_CAP",
}


def _env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or default).strip()


def _bool_env(key: str, default: bool = True) -> bool:
    raw = os.environ.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def get_config(override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """读取当前生效的通知配置（支持传入测试覆盖值）。"""
    ov = override or {}

    def _get(k: str, default: str = "") -> str:
        if k in ov and ov[k] is not None and str(ov[k]).strip() != "":
            return str(ov[k]).strip()
        return _env(k, default)

    return {
        "tg_token": _get("NOTIFY_TG_BOT_TOKEN"),
        "tg_chat_id": _get("NOTIFY_TG_CHAT_ID"),
        "tg_api_base": _get("NOTIFY_TG_API_BASE", "https://api.telegram.org").rstrip("/"),
        "bark_url": _get("NOTIFY_BARK_URL").rstrip("/"),
        "webhook_url": _get("NOTIFY_WEBHOOK_URL"),
        "sckey": _get("NOTIFY_SCKEY"),
        "events": {
            ev: _bool_env(env_k, True) for ev, env_k in EVENT_KEYS.items()
        },
    }


def active_channels(cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    c = cfg or get_config()
    out: List[str] = []
    if c["tg_token"] and c["tg_chat_id"]:
        out.append("telegram")
    if c["bark_url"]:
        out.append("bark")
    if c["webhook_url"]:
        out.append("webhook")
    if c["sckey"]:
        out.append("serverchan")
    return out


def _http_post_json(url: str, payload: Dict[str, Any], timeout: float = 10.0) -> tuple[bool, str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": UA,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2048).decode("utf-8", "ignore")
            if 200 <= resp.status < 300:
                # 兼容企业微信 / 钉钉 / 飞书 200 OK 但 errcode != 0 的返回
                try:
                    obj = json.loads(raw) if raw.strip().startswith("{") else {}
                    if isinstance(obj, dict):
                        if obj.get("errcode") not in (None, 0):
                            return False, str(obj.get("errmsg") or f"errcode={obj.get('errcode')}")
                        if obj.get("code") not in (None, 0, 200) and obj.get("ok") is not True:
                            return False, str(obj.get("msg") or obj.get("message") or f"code={obj.get('code')}")
                except ValueError:
                    pass
                return True, ""
            return False, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(512).decode("utf-8", "ignore").strip()
        except Exception:  # noqa: BLE001
            pass
        return False, f"HTTP {exc.code}{(': ' + detail[:120]) if detail else ''}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def _send_telegram(cfg: Dict[str, Any], title: str, body: str) -> tuple[bool, str]:
    url = f"{cfg['tg_api_base']}/bot{cfg['tg_token']}/sendMessage"
    text = f"*{title}*\n{body}" if body else title
    return _http_post_json(
        url,
        {
            "chat_id": cfg["tg_chat_id"],
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        },
    )


def _send_bark(cfg: Dict[str, Any], title: str, body: str) -> tuple[bool, str]:
    # Bark 支持直接 POST JSON 到 https://api.day.app/<device_key> 或 /push
    base = cfg["bark_url"]
    return _http_post_json(
        base,
        {
            "title": title,
            "body": body or title,
            "group": "CinemaHub",
        },
    )


def _build_webhook_payload(url: str, title: str, body: str, event: str) -> Dict[str, Any]:
    low = url.lower()
    md = f"### {title}\n{body}" if body else f"### {title}"
    if "qyapi.weixin.qq.com" in low:
        return {"msgtype": "markdown", "markdown": {"content": md}}
    if "oapi.dingtalk.com" in low:
        return {"msgtype": "markdown", "markdown": {"title": title, "text": md}}
    if "open.feishu.cn" in low or "open.larksuite.com" in low:
        return {"msg_type": "text", "content": {"text": f"{title}\n{body}" if body else title}}
    return {
        "source": "cinema-hub",
        "event": event,
        "title": title,
        "body": body,
        "ts": int(time.time()),
    }


def _send_webhook(cfg: Dict[str, Any], title: str, body: str, event: str) -> tuple[bool, str]:
    url = cfg["webhook_url"]
    payload = _build_webhook_payload(url, title, body, event)
    return _http_post_json(url, payload)


def _send_serverchan(cfg: Dict[str, Any], title: str, body: str) -> tuple[bool, str]:
    key = cfg["sckey"]
    if key.lower().startswith("pushplus:"):
        token = key.split(":", 1)[1].strip()
        return _http_post_json(
            "https://www.pushplus.plus/send",
            {"token": token, "title": title, "content": body or title, "template": "txt"},
        )
    url = f"https://sctapi.ftqq.com/{urllib.parse.quote(key)}.send"
    return _http_post_json(url, {"title": title, "desp": body or title})


def _dispatch_sync(
    event: str,
    title: str,
    body: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    c = cfg or get_config()
    chs = active_channels(c)
    if not chs:
        return {"ok": False, "error": "未配置任何推送通道", "results": []}

    results: List[Dict[str, Any]] = []
    for ch in chs:
        t0 = time.monotonic()
        if ch == "telegram":
            ok, err = _send_telegram(c, title, body)
        elif ch == "bark":
            ok, err = _send_bark(c, title, body)
        elif ch == "webhook":
            ok, err = _send_webhook(c, title, body, event)
        elif ch == "serverchan":
            ok, err = _send_serverchan(c, title, body)
        else:
            ok, err = False, f"unknown channel: {ch}"
        ms = int((time.monotonic() - t0) * 1000)
        results.append({"channel": ch, "ok": ok, "error": err, "latency_ms": ms})

    any_ok = any(r["ok"] for r in results)
    all_ok = all(r["ok"] for r in results)
    rec = {
        "ts": int(time.time()),
        "event": event,
        "title": title,
        "ok": any_ok,
        "all_ok": all_ok,
        "results": results,
    }
    with _LOCK:
        _HISTORY.appendleft(rec)
    return {
        "ok": any_ok,
        "all_ok": all_ok,
        "results": results,
        "error": "" if any_ok else "; ".join(f"{r['channel']}: {r['error']}" for r in results if not r["ok"]),
    }


def send(
    event: str,
    title: str,
    body: str = "",
    *,
    sync: bool = False,
    cooldown: float = 0.0,
) -> Dict[str, Any]:
    """触发业务事件通知。默认后台异步发送，不阻塞主链路。"""
    cfg = get_config()
    if not active_channels(cfg):
        return {"ok": False, "skipped": "unconfigured"}
    if event in cfg["events"] and not cfg["events"][event]:
        return {"ok": False, "skipped": "disabled"}

    if cooldown > 0:
        now = time.time()
        with _LOCK:
            last = _COOLDOWN_AT.get(event, 0.0)
            if now - last < cooldown:
                return {"ok": False, "skipped": "cooldown"}
            _COOLDOWN_AT[event] = now

    if sync:
        return _dispatch_sync(event, title, body, cfg)

    threading.Thread(
        target=_dispatch_sync,
        args=(event, title, body, cfg),
        name=f"notify-{event}",
        daemon=True,
    ).start()
    return {"ok": True, "async": True}


def test_send(override_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """同步发送测试推送，供系统设置页面「发送测试消息」按钮调用。"""
    cfg = get_config(override_cfg)
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    return _dispatch_sync(
        "test",
        "Cinema Hub 测试通知",
        f"推送通道连接正常！\n发送时间：{now_str}",
        cfg,
    )


def status() -> Dict[str, Any]:
    """返回当前推送通道配置摘要与最近发送历史。"""
    cfg = get_config()
    with _LOCK:
        hist = list(_HISTORY)
    return {
        "ok": True,
        "channels": active_channels(cfg),
        "events": cfg["events"],
        "history": hist,
    }
