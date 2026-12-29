#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一媒体服务器适配层（Jellyfin / Emby）。

职责：
  1. 将 Jellyfin 与 Emby 之间的少量差异（API 前缀、鉴权 Header、Web 详情页/搜索页/API 密钥页深链、
     公开端点探测、管理员 UserId 兜底）集中封装在单一模块中，避免业务代码到处 if/else；
  2. 支持 `media_server_type = "auto" | "jellyfin" | "emby"`：
     - `"auto"`（默认）：通过免鉴权 `/System/Info/Public`（及 `/emby/System/Info/Public`）自动探测
       `ProductName` 与 `Version`，结果内存缓存 10 分钟并在保存设置/测试连接时立即刷新；
     - `"jellyfin"` / `"emby"`：用户显式锁定时跳过猜测，直接生效；
  3. 对老用户 100% 向后兼容：继续复用 `JELLYFIN_URL` / `JELLYFIN_API_KEY` 配置键，同时兼容
     `EMBY_URL` / `EMBY_API_KEY` / `MEDIA_SERVER_*` 环境变量别名。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional, Tuple

VALID_TYPES = ("auto", "jellyfin", "emby")

_LOCK = threading.RLock()
_DETECT_CACHE: Dict[str, Tuple[str, str, str, float]] = {}  # url -> (kind, server_name, version, ts)
_ADMIN_UID_CACHE: Dict[str, Tuple[str, float]] = {}          # (url, key_hash) -> (uid, ts)
_DETECT_TTL = 600.0
_ADMIN_UID_TTL = 600.0

# 合法的 Jellyfin (32位hex) 与 Emby (纯数字或短ID) 条目 ID
ITEM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 外部直链可选转码清晰度档位（默认原画 static=true，不转码）
STREAM_QUALITY_PROFILES: Dict[str, Dict[str, int]] = {
    "1080p": {"max_width": 1920, "video_bitrate": 8_000_000, "audio_bitrate": 192_000},
    "720p": {"max_width": 1280, "video_bitrate": 4_000_000, "audio_bitrate": 160_000},
    "480p": {"max_width": 854, "video_bitrate": 1_500_000, "audio_bitrate": 128_000},
}


def normalize_server_type(raw: Optional[str]) -> str:
    s = (raw or "").strip().lower()
    return s if s in VALID_TYPES else "auto"


def is_valid_item_id(raw: Optional[str]) -> bool:
    return bool(raw and ITEM_ID_RE.match(str(raw).strip()))


def invalidate_cache(url: Optional[str] = None) -> None:
    with _LOCK:
        if url:
            base = url.rstrip("/")
            _DETECT_CACHE.pop(base, None)
            for k in list(_ADMIN_UID_CACHE.keys()):
                if k.startswith(base + "|"):
                    _ADMIN_UID_CACHE.pop(k, None)
        else:
            _DETECT_CACHE.clear()
            _ADMIN_UID_CACHE.clear()


def infer_kind_from_info(info: Dict[str, Any]) -> str:
    """从 /System/Info/Public 或 /System/Info 响应推断服务类型：'emby' 或 'jellyfin'。"""
    if not isinstance(info, dict):
        return "jellyfin"
    prod = str(info.get("ProductName") or "").strip().lower()
    if "emby" in prod:
        return "emby"
    if "jellyfin" in prod:
        return "jellyfin"
    name = str(info.get("ServerName") or "").strip().lower()
    if "emby" in name and "jellyfin" not in name:
        return "emby"
    # 兜底：Jellyfin 版本主号通常 >= 10，Emby 主号通常为 4.x
    ver = str(info.get("Version") or "").strip()
    m = re.match(r"^(\d+)\.", ver)
    if m:
        major = int(m.group(1))
        if 3 <= major <= 5:
            return "emby"
    return "jellyfin"


def fingerprint_server(url: str, timeout: float = 1.5, opener: Any = None) -> Optional[Dict[str, Any]]:
    """通过免鉴权公开接口探测 Jellyfin 或 Emby 服务，返回类型/名称/版本/延迟。"""
    base = (url or "").strip().rstrip("/")
    if not base:
        return None
    t0 = time.time()
    op = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
    # 先探测标准路径，再兜底探测 /emby 前缀（适配仅转发 /emby 的反代部署）
    paths = ("/System/Info/Public", "/emby/System/Info/Public")
    if base.lower().endswith("/emby"):
        paths = ("/System/Info/Public",)
    for suffix in paths:
        try:
            req = urllib.request.Request(
                base + suffix,
                headers={"Accept": "application/json", "User-Agent": "CinemaHub/2.9"},
            )
            with op.open(req, timeout=timeout) as resp:
                if getattr(resp, "status", 200) != 200:
                    continue
                info = json.loads(resp.read(8192).decode("utf-8", "replace") or "{}")
                if isinstance(info, dict) and info.get("Version") and (
                    info.get("ServerName") or info.get("ProductName") or info.get("Id")
                ):
                    kind = infer_kind_from_info(info)
                    server_name = str(
                        info.get("ServerName")
                        or info.get("ProductName")
                        or ("Emby" if kind == "emby" else "Jellyfin")
                    )
                    version = str(info.get("Version") or "")
                    server_id = str(info.get("Id") or "")
                    with _LOCK:
                        _DETECT_CACHE[base] = (kind, server_name, version, time.time())
                    return {
                        "url": base,
                        "server_type": kind,
                        "server_name": server_name,
                        "product_name": str(info.get("ProductName") or ""),
                        "version": version,
                        "server_id": server_id,
                        "is_builtin": base == "http://jellyfin:8096",
                        "latency_ms": int((time.time() - t0) * 1000),
                    }
        except Exception:  # noqa: BLE001
            continue
    return None


def detect_kind(url: str, configured_type: str = "auto", timeout: float = 2.0) -> str:
    """获取当前 URL 的有效媒体服务器类型：'jellyfin' 或 'emby'。"""
    cfg = normalize_server_type(configured_type)
    if cfg in ("jellyfin", "emby"):
        return cfg
    base = (url or "").strip().rstrip("/")
    if not base:
        return "jellyfin"
    if base.lower().endswith("/emby"):
        return "emby"
    now = time.time()
    with _LOCK:
        hit = _DETECT_CACHE.get(base)
        if hit and now - hit[3] < _DETECT_TTL:
            return hit[0]
    fp = fingerprint_server(base, timeout=timeout)
    if fp:
        return fp["server_type"]
    # 探测失败（如服务暂离线）时记录短缓存 30s 避免频繁阻塞，默认回落 jellyfin
    with _LOCK:
        _DETECT_CACHE[base] = ("jellyfin", "Jellyfin", "", now - _DETECT_TTL + 30.0)
    return "jellyfin"


def detected_meta(url: str, configured_type: str = "auto") -> Dict[str, str]:
    """返回供 /api/portal 使用的媒体服务器元信息（非阻塞优先读缓存）。"""
    cfg = normalize_server_type(configured_type)
    base = (url or "").strip().rstrip("/")
    with _LOCK:
        hit = _DETECT_CACHE.get(base)
    if cfg in ("jellyfin", "emby"):
        kind = cfg
        name = (hit[1] if hit and hit[0] == kind else ("Emby" if kind == "emby" else "Jellyfin"))
        ver = hit[2] if hit and hit[0] == kind else ""
    elif hit:
        kind, name, ver, _ts = hit
    else:
        kind = "emby" if base.lower().endswith("/emby") else "jellyfin"
        name = "Emby" if kind == "emby" else "Jellyfin"
        ver = ""
    return {
        "type": kind,
        "configured_type": cfg,
        "display_name": "Emby" if kind == "emby" else "Jellyfin",
        "server_name": name,
        "version": ver,
    }


class MediaServerClient:
    """Jellyfin / Emby 统一客户端基类（90% 公共逻辑在此复用）。"""

    kind: str = "jellyfin"
    api_prefix: str = ""

    def __init__(self, base_url: str, api_key: str = "") -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()

    def api_url(self, path: str) -> str:
        p = "/" + (path or "").lstrip("/")
        prefix = self.api_prefix
        if prefix and not self.base_url.lower().endswith(prefix) and not p.lower().startswith(prefix + "/"):
            return self.base_url + prefix + p
        return self.base_url + p

    def auth_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        hdrs: Dict[str, str] = {"Accept": "application/json"}
        if self.api_key:
            hdrs["Authorization"] = f'MediaBrowser Token="{self.api_key}"'
        if extra:
            hdrs.update(extra)
        return hdrs

    def stream_path(self, item_id: str, quality: str = "") -> str:
        jid = urllib.parse.quote(str(item_id))
        q = (quality or "").strip().lower()
        prof = STREAM_QUALITY_PROFILES.get(q)
        if prof:
            p = (
                f"/Videos/{jid}/stream.mp4?"
                f"videoCodec=h264&audioCodec=aac&maxWidth={prof['max_width']}"
                f"&videoBitrate={prof['video_bitrate']}&audioBitrate={prof['audio_bitrate']}"
                f"&audioChannels=2"
            )
        else:
            p = f"/Videos/{jid}/stream?static=true"
        prefix = self.api_prefix
        if prefix and not self.base_url.lower().endswith(prefix):
            return prefix + p
        return p

    def poster_url(self, item_id: str, width: int = 420, quality: int = 88) -> str:
        jid = urllib.parse.quote(str(item_id))
        return self.api_url(f"/Items/{jid}/Images/Primary?fillWidth={width}&quality={quality}")

    def web_item_url(self, public_base: str, item_id: str, server_id: str = "") -> str:
        base = public_base.rstrip("/") + "/web/"
        if server_id:
            return f"{base}#/details?id={urllib.parse.quote(item_id)}&serverId={urllib.parse.quote(server_id)}"
        return f"{base}#/details?id={urllib.parse.quote(item_id)}"

    def web_search_url(self, public_base: str, query: str, server_id: str = "") -> str:
        base = public_base.rstrip("/") + "/web/"
        q = urllib.parse.quote(query)
        if server_id:
            return f"{base}#/search?query={q}&serverId={urllib.parse.quote(server_id)}"
        return f"{base}#/search?query={q}"

    def web_home_url(self, public_base: str) -> str:
        return public_base.rstrip("/") + "/web/#/home"

    def web_apikeys_url(self, public_base: str) -> str:
        return public_base.rstrip("/") + "/web/index.html#!/apikeys.html"

    def request_json(
        self,
        path: str,
        method: str = "GET",
        data: Optional[bytes] = None,
        timeout: float = 5.0,
        extra_headers: Optional[Dict[str, str]] = None,
        opener: Any = None,
    ) -> Any:
        url = self.api_url(path)
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers=self.auth_headers(extra_headers),
        )
        op = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with op.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace").strip()
            return json.loads(raw) if raw else {}

    def probe(self, timeout: float = 8.0, opener: Any = None) -> Dict[str, Any]:
        """校验地址与 API Key 有效性，同时刷新自动识别缓存。"""
        t0 = time.time()
        info = self.request_json("/System/Info", timeout=timeout, opener=opener)
        if not isinstance(info, dict) or not info.get("Version"):
            raise ValueError("服务响应异常（缺少 Version 字段）")
        kind = infer_kind_from_info(info)
        name = str(info.get("ServerName") or ("Emby" if kind == "emby" else "Jellyfin"))
        ver = str(info.get("Version") or "")
        ms = int((time.time() - t0) * 1000)
        with _LOCK:
            _DETECT_CACHE[self.base_url] = (kind, name, ver, time.time())
        display = "Emby" if kind == "emby" else "Jellyfin"
        return {
            "ok": True,
            "target": "jellyfin",
            "server_type": kind,
            "display_name": display,
            "server_name": name,
            "version": ver,
            "latency_ms": ms,
            "message": f"连接成功！{display} · {name} {ver}（{ms}ms）",
        }


class JellyfinClient(MediaServerClient):
    kind = "jellyfin"
    api_prefix = ""


class EmbyClient(MediaServerClient):
    """Emby 差异覆写：/emby 前缀 + X-Emby-Token 鉴权 + #!/item 深链 + 管理员 UserId 兜底。"""

    kind = "emby"
    api_prefix = "/emby"

    def auth_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        hdrs: Dict[str, str] = {"Accept": "application/json"}
        if self.api_key:
            # Emby 原生使用 X-Emby-Token，同时附带 MediaBrowser Token 保持最大兼容
            hdrs["X-Emby-Token"] = self.api_key
            hdrs["Authorization"] = f'MediaBrowser Token="{self.api_key}"'
        if extra:
            hdrs.update(extra)
        return hdrs

    def web_item_url(self, public_base: str, item_id: str, server_id: str = "") -> str:
        base = public_base.rstrip("/") + "/web/index.html"
        if server_id:
            return f"{base}#!/item?id={urllib.parse.quote(item_id)}&serverId={urllib.parse.quote(server_id)}"
        return f"{base}#!/item?id={urllib.parse.quote(item_id)}"

    def web_search_url(self, public_base: str, query: str, server_id: str = "") -> str:
        base = public_base.rstrip("/") + "/web/index.html"
        q = urllib.parse.quote(query)
        if server_id:
            return f"{base}#!/search?query={q}&serverId={urllib.parse.quote(server_id)}"
        return f"{base}#!/search?query={q}"

    def web_home_url(self, public_base: str) -> str:
        return public_base.rstrip("/") + "/web/index.html#!/home"

    def web_apikeys_url(self, public_base: str) -> str:
        return public_base.rstrip("/") + "/web/index.html#!/apikeys"

    def admin_user_id(self, timeout: float = 4.0) -> str:
        """部分 Emby 查询需要 UserId 才能返回完整 MediaSources，懒缓存首个管理员 ID。"""
        if not self.api_key:
            return ""
        ck = f"{self.base_url}|{hash(self.api_key)}"
        now = time.time()
        with _LOCK:
            hit = _ADMIN_UID_CACHE.get(ck)
            if hit and now - hit[1] < _ADMIN_UID_TTL:
                return hit[0]
        uid = ""
        try:
            users = self.request_json("/Users", timeout=timeout)
            if isinstance(users, list) and users:
                admins = [u for u in users if isinstance(u, dict) and (u.get("Policy") or {}).get("IsAdministrator")]
                pick = admins[0] if admins else users[0]
                uid = str(pick.get("Id") or "")
        except Exception:  # noqa: BLE001
            uid = ""
        with _LOCK:
            _ADMIN_UID_CACHE[ck] = (uid, now)
        return uid


def make_client(
    base_url: str,
    api_key: str = "",
    configured_type: str = "auto",
    timeout: float = 2.0,
) -> MediaServerClient:
    kind = detect_kind(base_url, configured_type=configured_type, timeout=timeout)
    if kind == "emby":
        return EmbyClient(base_url, api_key)
    return JellyfinClient(base_url, api_key)


def get_runtime_client() -> MediaServerClient:
    """从当前环境变量 / organizer 运行时状态构造活跃的媒体服务器客户端。"""
    url = (
        os.environ.get("MEDIA_SERVER_URL")
        or os.environ.get("JELLYFIN_URL")
        or os.environ.get("EMBY_URL")
        or "http://jellyfin:8096"
    ).strip()
    key = (
        os.environ.get("MEDIA_SERVER_API_KEY")
        or os.environ.get("JELLYFIN_API_KEY")
        or os.environ.get("EMBY_API_KEY")
        or ""
    ).strip()
    cfg_type = os.environ.get("MEDIA_SERVER_TYPE") or "auto"
    return make_client(url, key, configured_type=cfg_type)
