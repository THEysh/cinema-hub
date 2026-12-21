#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抗 SSLEOFError 的轻量 HTTP/TLS 传输层（供 M-Team 及未来所有 PT 站复用）。

解决 Python 3.13 (OpenSSL 3.x) 访问 Cloudflare 等 CDN 边缘节点时的经典坑：
  1. 边缘节点发完完整 HTTP 响应体后常不发 TLS close_notify 直接断开 TCP；
  2. OpenSSL 3.x 默认对此抛 `ssl.SSLEOFError: [SSL: UNEXPECTED_EOF_WHILE_READING]`，
     导致已经完整收到的响应被白白丢弃；
  3. 本模块按 HTTP 响应边界（Content-Length / chunked 结束块 0\\r\\n\\r\\n）提前结束读取，
     并在触发 SSLEOFError 时把已收字节交给严格的 HTTP 完整性校验：完整即成功，截断才重试；
  4. 维护边缘 IP 健康度表（EdgeIPHealth），对近期握手/EOF 失败的 IP 短期降权 60 秒。
"""

from __future__ import annotations

import ssl
import threading
import time
from typing import Dict, List, Optional, Tuple


def create_tls_context() -> ssl.SSLContext:
    """创建保持完整证书校验、但兼容对端缺少 close_notify 的 TLS 上下文。

    说明：开启 OP_IGNORE_UNEXPECTED_EOF 仅允许底层将无 close_notify 的关闭视作 EOF；
    响应体是否被中途截断，仍由 HTTP 层的 Content-Length / chunked 严格校验把关，
    绝不会静默接受半截响应。
    """
    ctx = ssl.create_default_context()
    ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
    if ignore_eof:
        ctx.options |= ignore_eof
    return ctx


def _is_chunked_complete(body: bytes) -> bool:
    """严格判断 chunked 响应体是否已收到完整结束块（0\\r\\n...\\r\\n）。"""
    pos = 0
    n = len(body)
    while True:
        crlf = body.find(b"\r\n", pos)
        if crlf < 0:
            return False
        size_token = body[pos:crlf].split(b";", 1)[0].strip()
        try:
            size = int(size_token, 16)
        except ValueError:
            return False
        if size < 0:
            return False
        if size == 0:
            # 结束块后面紧跟 \r\n（无 trailer）或 trailer + \r\n\r\n
            tail = body[crlf + 2:]
            return tail.startswith(b"\r\n") or (b"\r\n\r\n" in tail)
        next_pos = crlf + 2 + size + 2
        if next_pos > n:
            return False
        pos = next_pos


def _parse_frame_hint(buf: bytes) -> Tuple[Optional[int], bool, int]:
    """解析已收到的响应头，返回 (content_length_or_none, is_chunked, body_offset)。

    若响应头尚未收齐（未见 \\r\\n\\r\\n），返回 (None, False, -1)。
    """
    sep = buf.find(b"\r\n\r\n")
    if sep < 0:
        return None, False, -1
    head_lines = buf[:sep].decode("iso-8859-1", "ignore").split("\r\n")
    cl: Optional[int] = None
    chunked = False
    for ln in head_lines[1:]:
        if ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        kl = k.strip().lower()
        vl = v.strip().lower()
        if kl == "content-length" and vl.isdigit():
            cl = int(vl)
        elif kl == "transfer-encoding" and "chunked" in vl:
            chunked = True
    return cl, chunked, sep + 4


def read_http_response(tls, max_bytes: int = 64 * 1024 * 1024) -> bytes:
    """从已握手的 TLS socket 读取完整 HTTP 响应，规避 OpenSSL 3.x UNEXPECTED_EOF 误杀。

    - 一旦收齐 Content-Length 或 chunked 结束块，立即返回，不等对端 close_notify；
    - 若 recv 抛 ssl.SSLEOFError 且已收到部分字节，交由上层 _http_parts 做严格完整性校验；
      若空包则直接重抛 ssl.SSLEOFError 触发换 IP 重试。
    """
    buf = bytearray()
    cl: Optional[int] = None
    chunked = False
    body_off = -1

    while True:
        try:
            chunk = tls.recv(65536)
        except ssl.SSLEOFError:
            if buf:
                break
            raise
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise RuntimeError(f"响应过大（>{max_bytes} 字节）")

        if body_off < 0:
            cl, chunked, body_off = _parse_frame_hint(bytes(buf))

        if body_off >= 0:
            if cl is not None and (len(buf) - body_off) >= cl:
                break
            if chunked and _is_chunked_complete(bytes(buf[body_off:])):
                break

    return bytes(buf)


class EdgeIPHealth:
    """边缘 IP 短期健康度跟踪：近期失败的 IP 冷却降权，优先走健康节点。"""

    def __init__(self, cooldown_sec: float = 60.0):
        self._cooldown = float(cooldown_sec)
        self._lock = threading.Lock()
        self._bad_until: Dict[Tuple[str, str], float] = {}

    def mark_bad(self, host: str, ip: str) -> None:
        now = time.time()
        with self._lock:
            if len(self._bad_until) > 512:
                self._bad_until = {k: t for k, t in self._bad_until.items() if t > now}
            self._bad_until[(host, ip)] = now + self._cooldown

    def mark_good(self, host: str, ip: str) -> None:
        with self._lock:
            self._bad_until.pop((host, ip), None)

    def sort_ips(self, host: str, ips: List[str]) -> List[str]:
        """健康 IP 排在前面，冷却中的 IP 排在末尾（不彻底剔除，全挂时仍可兜底）。"""
        now = time.time()
        with self._lock:
            good = [ip for ip in ips if self._bad_until.get((host, ip), 0.0) <= now]
            bad = [ip for ip in ips if self._bad_until.get((host, ip), 0.0) > now]
        return good + bad


EDGE_IP_HEALTH = EdgeIPHealth(cooldown_sec=60.0)
