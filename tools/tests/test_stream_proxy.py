#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""边下边播反代（finder → streamer）：P0 的回归。

为什么要有这一层（设计背景，别删）：
  「边下边播」原本是独立容器 + 独立端口，页面里的播放链接是
  `http://<当前主机名>:<STREAMER_PORT>/play/<hash>/<idx>`。三个毛病：
    1) 对外开放要再发布一个端口、再配一条反代规则；
    2) streamer 自己**没有鉴权**，端口一通就是裸奔；
    3) 主机名靠前端拼，手机用局域网 IP、电脑用 localhost，换网络就点不开。
  现在浏览器侧统一走 finder 的同源路径（`/play/ /s/ /hls/ /b/ /sub/ /prio/`
  以及整站入口 `/stream/`），登录态、安全头、错误话术全复用 finder 那一套。

这里锁住的行为：
  [1] 白名单本身：只有播放相关路径被代理，finder 自己的 /api/* 一个都不许被吃掉
      （尤其 /api/files —— 两边都有这个名字）；
  [2] /stream/ 命名空间的剥前缀；
  [3] 真代理：200/206/416/HEAD 的状态码与头部逐字透传、字节完全一致；
  [4] 未登录 401（这才是并进 finder 的主要收益）；
  [5] 上游没起来 → 503 + 人话，不是 500 也不是空响应；
  [6] STREAM_VIA_FINDER=0 时彻底不代理（一行环境变量就能退回老行为）。

跑法：python tools/tests/test_stream_proxy.py
"""
import hashlib
import json
import os
import random
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_proxy_"))
os.environ.pop("FINDER_USER", None)
os.environ.pop("FINDER_PASS", None)

import server                                                  # noqa: E402

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(detail)) if detail else ""))
    (PASSED if cond else FAILED).append(msg)


# ---------------------------------------------------------------- 假 streamer
SIZE = 3 * 1024 * 1024
_rnd = random.Random(20261118)
BLOB = bytes(_rnd.getrandbits(8) for _ in range(4096)) * (SIZE // 4096)


class FakeStreamer(BaseHTTPRequestHandler):
    """按 streamer 的真实语义回：Range、206、416、HEAD、几条 API。"""
    protocol_version = "HTTP/1.0"
    hits = []

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/octet-stream", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        FakeStreamer.hits.append(self.path)
        p = urllib.parse.urlparse(self.path).path
        if p == "/":
            return self._send(200, b"<html>streamer home</html>", "text/html; charset=utf-8")
        if p.startswith("/play/"):
            html = ("<html><body>PLAY %s</body></html>" % p).encode()
            return self._send(200, html, "text/html; charset=utf-8")
        if p.startswith("/hls/"):
            return self._send(200, b"#EXTM3U\nseg00000.ts\n", "application/vnd.apple.mpegurl")
        if p == "/api/playable":
            return self._send(200, json.dumps({"ok": True, "items": [1, 2]}).encode(),
                              "application/json")
        if p.startswith("/s/"):
            rng = self.headers.get("Range")
            if not rng:
                return self._send(200, BLOB, "video/mp4",
                                  {"Cache-Control": "no-store"})
            spec = rng.split("=", 1)[1]
            try:
                a, b = spec.split("-", 1)
                if a == "":                      # 后缀范围：bytes=-512
                    n = int(b)
                    start, end = max(0, SIZE - n), SIZE - 1
                else:
                    start = int(a)
                    end = int(b) if b else SIZE - 1
            except (ValueError, IndexError):
                return self._send(416, b"", "text/plain",
                                  {"Content-Range": "bytes */%d" % SIZE})
            if start >= SIZE or start > end:
                return self._send(416, b"", "text/plain",
                                  {"Content-Range": "bytes */%d" % SIZE})
            end = min(end, SIZE - 1)
            part = BLOB[start:end + 1]
            return self._send(206, part, "video/mp4", {
                "Content-Range": "bytes %d-%d/%d" % (start, end, SIZE),
                "Cache-Control": "no-store"})
        return self._send(404, b"nope", "text/plain")


class Upstream:
    def __init__(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeStreamer)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


class Srv:
    def __init__(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def req(url, method="GET", data=None, headers=None, timeout=20, raw=False):
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    op = urllib.request.build_opener(NoRedirect())
    try:
        with op.open(r, timeout=timeout) as resp:
            body = resp.read()
            return resp.status, body, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def main():
    up = Upstream()
    server.STREAM_INTERNAL = "http://127.0.0.1:%d" % up.port
    server.STREAM_VIA_FINDER = True
    server.STREAM_PROXY_TIMEOUT = 60.0

    # ---------------------------------------------------------------- 白名单
    print("[1] 白名单：只代理播放路径，finder 自己的接口一个都不许被吃掉")
    for p in ("/play/abc/0", "/s/abc/1", "/hls/abc/0/index.m3u8", "/hls/abc/0/seg00001.ts",
              "/b/abc/2", "/sub/abc/0/a1", "/prio/abc/0", "/stream/", "/stream/play/a/0",
              "/stream", "/api/playable", "/api/list", "/api/head", "/api/ver",
              "/api/probe", "/api/sessions", "/api/caps", "/healthz"):
        check(server.is_stream_path(p), "代理 %s" % p)
    for p in ("/api/ping", "/api/files", "/api/reclaim", "/api/add", "/", "/index.html",
              "/login", "/jf", "/streamer", "/svx/api/sessions", "/api/portal", "",
              # ★ finder 自己也有 /api/meta（按片名查 tracker 元数据），绝不能转给 streamer
              "/api/meta"):
        check(not server.is_stream_path(p), "不代理 %s" % (p or "（空）"))
    server.STREAM_VIA_FINDER = False
    check(not server.is_stream_path("/play/abc/0"), "STREAM_VIA_FINDER=0 时彻底不代理")
    server.STREAM_VIA_FINDER = True

    print("[2] /stream/ 命名空间剥前缀（其它路径一字不改）")
    check(server.stream_upstream("/stream/") == "/", "/stream/ → /")
    check(server.stream_upstream("/stream") == "/", "/stream → /")
    check(server.stream_upstream("/stream/play/a/1") == "/play/a/1", "剥掉 /stream")
    check(server.stream_upstream("/stream/hls/a/0/seg1.ts?x=1") == "/hls/a/0/seg1.ts?x=1",
          "查询参数原样带过去")
    check(server.stream_upstream("/s/a/0?range=x") == "/s/a/0?range=x", "非 /stream 路径不动")
    check(server.stream_target()[1] == up.port, "stream_target 解出上游端口",
          server.stream_target())

    # ---------------------------------------------------------------- 未登录
    server.FINDER_USER = "u"
    server.FINDER_PASS = "p"
    s = Srv()
    try:
        print("[3] 未登录：播放路径一律 401（streamer 自己是裸的，这是并进 finder 的收益）")
        FakeStreamer.hits.clear()
        st, body, _ = req(s.url("/s/abc/0"))
        check(st == 401, "GET /s/… 未登录 401", "HTTP %s" % st)
        st, body, _ = req(s.url("/play/abc/0"))
        check(st == 401, "GET /play/… 未登录 401", "HTTP %s" % st)
        check(not FakeStreamer.hits, "未登录时一次都没打到 streamer", FakeStreamer.hits)

        # 登录（/login 只吃 form；成功 302 + Set-Cookie）
        data = urllib.parse.urlencode({"user": "u", "pass": "p"}).encode()
        st, _, hdr = req(s.url("/login"), method="POST", data=data,
                         headers={"Content-Type": "application/x-www-form-urlencoded"})
        cookie = ""
        for k, v in hdr.items():
            if k.lower() == "set-cookie":
                cookie = v.split(";")[0]
        check(st == 302 and cookie.startswith("mpj_token="), "登录拿到 Cookie", "%s %s" % (st, cookie[:20]))
        ck = {"Cookie": cookie}

        print("[4] 直链全量：字节必须完全一致（不能有任何字符层面的处理）")
        st, body, hdr = req(s.url("/s/abc/0"), headers=ck)
        check(st == 200, "GET /s/… 200", "HTTP %s" % st)
        check(len(body) == SIZE, "长度与上游一致", "%d vs %d" % (len(body), SIZE))
        check(hashlib.sha256(body).digest() == hashlib.sha256(BLOB).digest(),
              "3MB 二进制逐字节一致（没被当文本转码）")
        check(hdr.get("Content-Type") == "video/mp4", "Content-Type 透传", hdr.get("Content-Type"))
        check(hdr.get("Accept-Ranges") == "bytes", "Accept-Ranges 透传")

        print("[5] Range：播放器拖进度条全靠这三个响应")
        st, body, hdr = req(s.url("/s/abc/0"), headers=dict(ck, Range="bytes=0-1023"))
        check(st == 206, "Range 请求回 206", "HTTP %s" % st)
        check(len(body) == 1024 and body == BLOB[:1024], "只回这 1024 字节且内容对")
        check(hdr.get("Content-Range") == "bytes 0-1023/%d" % SIZE,
              "Content-Range 原样透传", hdr.get("Content-Range"))
        st, body, hdr = req(s.url("/s/abc/0"), headers=dict(ck, Range="bytes=-512"))
        check(st == 206 and body == BLOB[-512:], "后缀范围 bytes=-512 正确")
        st, body, hdr = req(s.url("/s/abc/0"), headers=dict(ck, Range="bytes=%d-" % (SIZE + 10)))
        check(st == 416, "越界回 416（播放器据此停止重试）", "HTTP %s" % st)
        check("*/%d" % SIZE in (hdr.get("Content-Range") or ""), "416 带 Content-Range: bytes */size",
              hdr.get("Content-Range"))

        print("[6] HEAD：头齐、body 为空（播放器与 VLC 都先探一次）")
        st, body, hdr = req(s.url("/s/abc/0"), method="HEAD", headers=ck)
        check(st == 200 and body == b"", "HEAD 200 且无 body", "HTTP %s len=%d" % (st, len(body)))
        check(hdr.get("Content-Length") == str(SIZE), "HEAD 带 Content-Length",
              hdr.get("Content-Length"))

        print("[7] 播放页 / 播放列表 / 播放器 API 都跟着走")
        st, body, _ = req(s.url("/play/abc/0"), headers=ck)
        check(st == 200 and b"PLAY /play/abc/0" in body, "播放页透传")
        st, body, hdr = req(s.url("/hls/abc/0/index.m3u8"), headers=ck)
        check(st == 200 and body.startswith(b"#EXTM3U"), "HLS 播放列表透传")
        check(hdr.get("Content-Type") == "application/vnd.apple.mpegurl", "m3u8 的 MIME 透传")
        st, body, _ = req(s.url("/api/playable"), headers=ck)
        check(st == 200 and json.loads(body.decode())["ok"] is True, "播放器 API 透传")

        print("[8] /stream/ 整站入口：顶栏那颗按钮不再需要知道端口")
        st, body, _ = req(s.url("/stream/"), headers=ck)
        check(st == 200 and b"streamer home" in body, "/stream/ → 上游 /")
        st, body, _ = req(s.url("/stream/play/abc/0"), headers=ck)
        check(st == 200 and b"PLAY /play/abc/0" in body, "/stream/play/… → 上游 /play/…")

        print("[9] finder 自己的同名接口不受影响")
        st, body, _ = req(s.url("/api/ping"), headers=ck)
        check(st == 200 and json.loads(body.decode()).get("ok") is True, "/api/ping 仍归 finder")
        st, body, _ = req(s.url("/api/files?url=not-a-torrent"), headers=ck)
        check(st in (400, 404, 200) and b"streamer" not in body,
              "/api/files 仍归 finder（两边同名，绝不能被通配吃掉）", "HTTP %s" % st)

        print("[10] 上游没起来：503 + 人话，不是 500、不是空响应")
        server.STREAM_INTERNAL = "http://127.0.0.1:1"
        st, body, _ = req(s.url("/s/abc/0"), headers=ck)
        check(st == 503, "连接失败回 503", "HTTP %s" % st)
        txt = body.decode("utf-8", "replace")
        check("streamer" in txt and "up -d" in txt, "文案说清是哪个容器、怎么办", txt.strip()[:80])
        server.STREAM_INTERNAL = "http://127.0.0.1:%d" % up.port

        print("[11] 客户端中途断开不留下堆栈（播放器 seek 的日常）")
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", s.port, timeout=10)
        c.request("GET", "/s/abc/0", headers=dict(ck, Range="bytes=0-%d" % (SIZE - 1)))
        resp = c.getresponse()
        resp.read(1024)          # 只读一点就断开
        c.close()
        st, body, _ = req(s.url("/api/ping"), headers=ck)
        check(st == 200, "断开之后服务仍正常", "HTTP %s" % st)
    finally:
        server.FINDER_USER = ""
        server.FINDER_PASS = ""
        s.srv.shutdown()
        s.srv.server_close()
        up.stop()

    print("")
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        return 1
    print("全部通过（%d 项）" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
