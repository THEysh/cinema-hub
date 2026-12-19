#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PT 站点适配层与抗 SSLEOFError 传输层回归测试。"""

import ssl
import sys
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import server
from pt_sites import (
    EdgeIPHealth,
    MTeamAdapter,
    NexusPHPAdapter,
    PTSiteRegistry,
    create_tls_context,
    read_http_response,
)


class _FakeTLSSocket:
    """模拟 OpenSSL 3.x：按序返回字节块，或在收完响应体后抛 SSLEOFError。"""

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.recv_calls = 0

    def recv(self, _n):
        self.recv_calls += 1
        if not self._chunks:
            return b""
        nxt = self._chunks.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt


class TestResilientTLSRead(unittest.TestCase):
    def test_content_length_stops_early_before_close_notify(self):
        body = b'{"code":"0","data":[]}'
        raw = (
            f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
            .encode("ascii")
            + body
        )
        # 第二次 recv 如果被调用会抛 SSLEOFError；按 Content-Length 提前退出应不触发
        sock = _FakeTLSSocket([raw, ssl.SSLEOFError("UNEXPECTED_EOF_WHILE_READING")])
        got = read_http_response(sock)
        self.assertEqual(got, raw)
        self.assertEqual(sock.recv_calls, 1)
        self.assertEqual(server._parse_http(got, "1.1.1.1"), body)

    def test_chunked_stops_early_and_parses_cleanly(self):
        raw = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
            b"5\r\nhello\r\n0\r\n\r\n"
        )
        sock = _FakeTLSSocket([raw[:30], raw[30:], ssl.SSLEOFError("UNEXPECTED_EOF_WHILE_READING")])
        got = read_http_response(sock)
        self.assertEqual(server._parse_http(got, "1.1.1.1"), b"hello")
        self.assertEqual(sock.recv_calls, 2)

    def test_ssleof_after_complete_body_without_content_length_still_parses(self):
        raw = b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{\"ok\":true}"
        sock = _FakeTLSSocket([raw, ssl.SSLEOFError("UNEXPECTED_EOF_WHILE_READING")])
        got = read_http_response(sock)
        self.assertEqual(server._parse_http(got, "1.1.1.1"), b'{"ok":true}')

    def test_ssleof_on_empty_buffer_raises(self):
        sock = _FakeTLSSocket([ssl.SSLEOFError("UNEXPECTED_EOF_WHILE_READING")])
        with self.assertRaises(ssl.SSLEOFError):
            read_http_response(sock)

    def test_ssleof_on_truncated_content_length_still_rejected_by_parser(self):
        raw = b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\npartial"
        sock = _FakeTLSSocket([raw, ssl.SSLEOFError("UNEXPECTED_EOF_WHILE_READING")])
        got = read_http_response(sock)
        with self.assertRaises(RuntimeError):
            server._parse_http(got, "1.1.1.1")

    def test_edge_ip_health_demotes_bad_ip(self):
        h = EdgeIPHealth(cooldown_sec=60.0)
        h.mark_bad("api.example.com", "1.1.1.1")
        ordered = h.sort_ips("api.example.com", ["1.1.1.1", "2.2.2.2", "3.3.3.3"])
        self.assertEqual(ordered, ["2.2.2.2", "3.3.3.3", "1.1.1.1"])
        h.mark_good("api.example.com", "1.1.1.1")
        self.assertEqual(h.sort_ips("api.example.com", ["1.1.1.1", "2.2.2.2"]), ["1.1.1.1", "2.2.2.2"])

    def test_tls_context_enables_ignore_unexpected_eof_if_supported(self):
        ctx = create_tls_context()
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        if flag:
            self.assertTrue(bool(ctx.options & flag))


class TestPTSiteRegistry(unittest.TestCase):
    def test_mteam_and_custom_nexusphp_registration(self):
        reg = PTSiteRegistry()
        called = []

        mt = MTeamAdapter(
            is_enabled_fn=lambda: True,
            search_fn=lambda q, **kw: called.append((q, kw)) or [{"title": "demo", "source": "馒头"}],
        )
        reg.register(mt)

        class DummyNexus(NexusPHPAdapter):
            site_id = "hdhome"
            display_name = "HDHome"
            default_base_url = "https://hdhome.org"

            def search(self, query, **kwargs):
                return [{"title": f"hdh:{query}", "source": self.display_name}]

        reg.register(DummyNexus(passkey="pk123"))

        srcs = reg.list_sources()
        ids = [s["id"] for s in srcs]
        self.assertEqual(ids, ["mteam", "mteam_adult", "hdhome"])

        adapter, entry = reg.resolve_source("mteam_adult")
        self.assertEqual(adapter.site_id, "mteam")
        self.assertTrue(entry.adult)
        res = adapter.search("test", source_id="mteam_adult")
        self.assertEqual(len(res), 1)
        self.assertEqual(called[0][1]["mode"], "adult")

        ad2, _ = reg.resolve_source("hdhome")
        self.assertEqual(ad2.search("dune")[0]["title"], "hdh:dune")


if __name__ == "__main__":
    unittest.main()
