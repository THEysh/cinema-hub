# -*- coding: utf-8 -*-
"""streamer 的空闲 keep-alive 连接必须有人收（长期测试第 45 轮）。

2026-11-21 实测：`tools/streamerlib/http.py::H` 声明了 `protocol_version = "HTTP/1.1"`
（默认长连接），却没有 `timeout`。于是每条空闲连接永久占一个线程 + 一个 fd——
40 条空闲连接把线程从 5 顶到 45，25 秒后**仍是 45**，只有客户端自己关才归零。
浏览器/手机各留 6 条连接，Wi-Fi 切流量、手机睡下去时不会发 FIN，这些线程就一直挂着。
finder 那边有 `REQ_TIMEOUT=20`，早就回落了，两边行为不一致。

修法：`H.timeout = int(os.environ.get("STREAM_REQ_TIMEOUT") or "20")`。
`StreamRequestHandler.setup()` 会把它设到 socket 上，读超时后 `handle_one_request`
直接 `close_connection`。

跑法：python tools/tests/test_stream_idle.py
"""

import os
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

os.environ.setdefault("QB_URL", "http://127.0.0.1:1")
os.environ.setdefault("STATE_DIR", os.path.join(HERE, ".tmp_stream_idle"))

import streamerlib.http as SH          # noqa: E402

ok = 0
bad = 0


def check(cond, msg):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s" % msg)


def serve(timeout):
    """起一个真服务，返回 (srv, port)。"""
    SH.H.timeout = timeout
    srv = ThreadingHTTPServer(("127.0.0.1", 0), SH.H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                     daemon=True).start()
    return srv, srv.server_address[1]


def read_response(s, timeout=5.0):
    """读一个完整响应（头 + body）。只读到头会把 body 留成「下一个响应」的垃圾。"""
    s.settimeout(timeout)
    buf = b""
    while b"\r\n\r\n" not in buf:
        d = s.recv(65536)
        if not d:
            return buf
        buf += d
    head, _, rest = buf.partition(b"\r\n\r\n")
    n = 0
    for line in head.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            try:
                n = int(line.split(b":", 1)[1].strip())
            except ValueError:
                n = 0
    while len(rest) < n:
        d = s.recv(65536)
        if not d:
            break
        rest += d
    return head + b"\r\n\r\n" + rest


def main():
    # 1. 静态：timeout 有值且可配
    check(isinstance(SH.H.timeout, int) and SH.H.timeout > 0,
          "H.timeout 是正整数（实际 %r）" % (SH.H.timeout,))
    check(SH.H.timeout == int(os.environ.get("STREAM_REQ_TIMEOUT") or "20"),
          "H.timeout 跟随 STREAM_REQ_TIMEOUT（默认 20）")

    # 2. 活跃连接仍能复用（别把长连接一起关了）
    srv, port = serve(3)
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        b1 = read_response(s)
        check(b1.startswith(b"HTTP/1.1 200"), "第一条请求 200")
        s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        b2 = read_response(s)
        check(b2.startswith(b"HTTP/1.1 200"), "同一连接第二条仍 200（长连接没被误关）")
        s.close()
    finally:
        srv.shutdown()
        srv.server_close()

    # 3. 空闲连接会被服务端收掉
    srv, port = serve(1)
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        read_response(s)
        time.sleep(2.2)                     # 超过 timeout=1
        closed = False
        try:
            s.settimeout(3.0)
            d = s.recv(65536)
            closed = (d == b"")
        except socket.timeout:
            closed = False
        except OSError:
            closed = True
        check(closed, "空闲超过 timeout 后服务端主动断开（客户端读到 EOF）")
        try:
            s.close()
        except OSError:
            pass
    finally:
        srv.shutdown()
        srv.server_close()

    # 4. 线程数回到基线（不会攒住）
    base = threading.active_count()
    srv, port = serve(1)
    try:
        socks = []
        for _ in range(6):
            s = socket.create_connection(("127.0.0.1", port), timeout=5)
            s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
            read_response(s)
            socks.append(s)
        peak = threading.active_count()
        check(peak > base, "6 条空闲连接时线程数上升（%d → %d）" % (base, peak))
        time.sleep(2.2)
        for s in socks:
            try:
                s.settimeout(2.0)
                s.recv(65536)              # 读到 EOF 后线程才会退出
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass
        time.sleep(0.6)
        after = threading.active_count()
        check(after <= base + 1, "收摊后线程回落到基线附近（%d → %d）" % (peak, after))
    finally:
        srv.shutdown()
        srv.server_close()

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
