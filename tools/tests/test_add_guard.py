#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`/api/add` 入口校验回归 —— 别把解析不了的东西报成「已加入下载队列」。

起因（2026-11-18 实测）：前端「手动下载」框里粘一段 `hello world`、`ftp://…`、
`magnet:?xt=urn:btih:zz`、`javascript:alert(1)`，接口全都回
`200 {"ok": true, "message": "已加入下载队列 → other/"}`，而 qB 队列里
**一个都没多**。两条原因叠在一起：

  1. 入口没校验协议：什么字符串都往后传给 qB；
  2. `QB.add()` 把 HTTP 409 一律当成「已经在队列里」→ 直接 `return True`。
     实测 qB 5.3 对**解析不了的输入也回 409**，于是垃圾成了「成功」。

所以这里锁住两件事：入口话术（`link_problem`）与 409 的判定口径。

跑法：python tools/tests/test_add_guard.py
"""

import io
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_addguard_"))
os.environ["QB_URL"] = "http://127.0.0.1:1"
os.environ["PROWLARR_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["TMDB_API_KEY"] = ""
os.environ["FINDER_WARM"] = "0"
os.environ["FINDER_USER"] = "admin"
os.environ["FINDER_PASS"] = "correct-horse-battery-9"

import server                                                  # noqa: E402

FAILED = []
H40 = "5abffd7098f7585784a85fcdca3559c53d3c8c17"


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


# ------------------------------------------------------------ [1] 入口话术
def test_link_problem():
    print("[1] link_problem：什么能用、什么不能用")
    ok = [
        ("完整磁力", "magnet:?xt=urn:btih:" + H40),
        ("磁力带参数", "magnet:?xt=urn:btih:" + H40 + "&dn=a&tr=udp://x:80"),
        ("大写 hex", "magnet:?xt=urn:btih:" + H40.upper()),
        # 32 位 base32（0077 的 hash 转过来的，纯字母数字）
        ("base32", "magnet:?xt=urn:btih:lk7724ey65mfpbfil7g4unkzyu6tzdax"),
        ("http", "http://example.org/a.torrent"),
        ("https", "https://example.org/a.torrent"),
        ("馒头号", "mteam:123456"),
        ("内部 torrent:", "torrent:" + H40),
    ]
    for name, url in ok:
        got = server.link_problem(url)
        check(got == "", "%s 通过（%r）" % (name, got or ""))

    bad = [
        ("空", "", "缺少链接"),
        ("纯文本", "hello world", "只认 magnet"),
        ("ftp", "ftp://example.org/a.torrent", "只认 magnet"),
        ("file", "file:///etc/passwd", "只认 magnet"),
        ("javascript", "javascript:alert(1)", "只认 magnet"),
        ("data", "data:text/plain,hi", "只认 magnet"),
        ("磁力无 hash", "magnet:?dn=hello", "没有 info hash"),
        ("磁力空", "magnet:?", "没有 info hash"),
        ("hash 2 位", "magnet:?xt=urn:btih:zz", "不合法"),
        ("hash 39 位", "magnet:?xt=urn:btih:" + "a" * 39, "不合法"),
        ("hash 41 位", "magnet:?xt=urn:btih:" + "a" * 41, "不合法"),
        ("hash 40 位非 hex", "magnet:?xt=urn:btih:" + "z" * 40, "不合法"),
        ("馒头非数字", "mteam:abc", "馒头种子号格式不对"),
        ("馒头空", "mteam:", "馒头种子号格式不对"),
        ("内部 hash 非法", "torrent:zzz", "种子文件解析失败"),
    ]
    for name, url, want in bad:
        got = server.link_problem(url)
        check(want in got, "%s 被拦（%r）" % (name, got))


# ------------------------------------------------------- [2] 409 的判定口径
class FakeQB(server.QB):
    """只替换网络层：`call` 按预置剧本返回/抛错。"""

    def __init__(self, script=None):
        self.script = list(script or [])
        self.calls = []

    def call(self, path, form=None, retry=True):
        self.calls.append((path, form))
        if not self.script:
            return "Ok."
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step):
            return step(path)
        return step

    def all_hashes(self):
        return set()

    def ensure_category(self, *a, **k):
        return True


def conflict():
    return urllib.error.HTTPError("http://x", 409, "Conflict", {}, io.BytesIO(b""))


def test_409():
    print("[2] QB.add 的 409：只有确认真的在队列里才算成功")
    real = server.QB_CLIENT
    try:
        # 有 infoHash + 队列里真有 → 成功（重复添加不该报错）
        q = FakeQB([conflict()])
        q.has_torrent = lambda h: True
        server.QB_CLIENT = q
        check(server.QB_CLIENT.add("magnet:?xt=urn:btih:" + H40, "other") is True,
              "409 + infoHash 在队列里 → True")

        # 有 infoHash + 队列里没有 → 失败（这就是垃圾磁力的样子）
        q = FakeQB([conflict()])
        q.has_torrent = lambda h: False
        server.QB_CLIENT = q
        check(server.QB_CLIENT.add("magnet:?xt=urn:btih:" + H40, "other") is False,
              "409 + infoHash 不在队列里 → False（以前误报成功）")

        # 查不动（qB 抖动）也不能当成功
        def boom(h):
            raise RuntimeError("qB 抽风")
        q = FakeQB([conflict()])
        q.has_torrent = boom
        server.QB_CLIENT = q
        check(server.QB_CLIENT.add("magnet:?xt=urn:btih:" + H40, "other") is False,
              "409 + 查不动 → False")

        # 没有 infoHash 的 http 直链：409 = 重复添加，认
        q = FakeQB([conflict()])
        server.QB_CLIENT = q
        check(server.QB_CLIENT.add("https://example.org/a.torrent", "other") is True,
              "409 + http 直链 → True（重复添加）")
    finally:
        server.QB_CLIENT = real


# --------------------------------------------------------------- [3] 接口层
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


def req(url, method="GET", data=None, headers=None):
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    op = urllib.request.build_opener(NoRedirect())
    try:
        with op.open(r, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "replace"), resp.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace"), exc.headers


def login(srv):
    body = urllib.parse.urlencode(
        {"user": os.environ["FINDER_USER"], "pass": os.environ["FINDER_PASS"]}).encode()
    st, _, hdr = req(srv.url("/login"), "POST", body,
                     {"Content-Type": "application/x-www-form-urlencoded"})
    cookie = (hdr.get("Set-Cookie") or "").split(";")[0]
    return {"Cookie": cookie, "Content-Type": "application/json"}


def test_api():
    print("[3] POST /api/add：垃圾链接 400 且一次都不打 qB")
    real = server.QB_CLIENT
    srv = Srv()
    fake = FakeQB(["Ok."])
    fake.add = lambda url, cat="other", **k: (fake.calls.append((url, cat)) or True)
    server.QB_CLIENT = fake
    try:
        H = login(srv)
        junk = [
            ("hello world", "只认 magnet"),
            ("ftp://example.org/a.torrent", "只认 magnet"),
            ("javascript:alert(1)", "只认 magnet"),
            ("magnet:?xt=urn:btih:zz", "不合法"),
            ("magnet:?dn=hello", "没有 info hash"),
            ("mteam:abc", "馒头种子号格式不对"),
        ]
        for url, want in junk:
            st, body, _ = req(srv.url("/api/add"), "POST",
                              json.dumps({"url": url, "cat_key": "other"}).encode(), H)
            d = json.loads(body)
            check(st == 400 and want in (d.get("error") or ""),
                  "%r → 400（实得 %s %r）" % (url[:28], st, d.get("error")))
        check(not fake.calls, "垃圾链接一个都没送到 qB")

        # 合法磁力照常往下走
        fake.calls.clear()
        st, body, _ = req(srv.url("/api/add"), "POST",
                          json.dumps({"url": "magnet:?xt=urn:btih:" + H40,
                                      "cat_key": "other"}).encode(), H)
        d = json.loads(body)
        check(st == 200 and d.get("ok") is True and fake.calls,
              "合法磁力仍交给 QB.add（%s %r）" % (st, d.get("message")))
    finally:
        server.QB_CLIENT = real
        srv.srv.shutdown()


def main():
    test_link_problem()
    test_409()
    test_api()
    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
