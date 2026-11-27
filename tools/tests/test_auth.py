#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""登录鉴权回归测试 —— 真起一个本地 HTTP 服务，不碰生产。

背景（2026-11-11）：这个服务原来**零鉴权**，局域网里谁都能删片、改配置、加种。
准备把端口放到 0.0.0.0/公网时，这是必须先补的 P0（HANDOVER §10）。

设计取舍（都在 server.py 注释里）：
  · **只有账户密码一种**（FINDER_USER/FINDER_PASS）：43 位的「访问令牌」人能忘，
    给脚本用的 Bearer 又把密码带进 header —— 整套令牌兼容代码已经删掉；
  · 两个都空 = 不鉴权（局域网用法完全不变）；**只填一个 = 拒绝服务（503）**——
    对外时「配错了却照常开放」比打不开危险得多；
  · 凭据只认 **Cookie**，不认查询参数（URL 会进历史/日志/Referer）；
  · EventSource（SSE）不能带自定义 header，但同源会自动带 Cookie —— 所以用 Cookie；
  · Cookie 里存的是**凭据指纹**（不是密码）：改密即失效，重启不用重登；
  · 表单 POST → HttpOnly + SameSite=Lax；反代给了 https 才加 Secure；
  · 连错 5 次开始退避锁（反代后面所有请求都是同一个 127.0.0.1，按 IP 限流没意义）；
  · 图标 / manifest / sw.js 放行（PWA 安装时由系统直接取，带不上 Cookie）。

跑法：python tools/tests/test_auth.py
"""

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
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_auth_"))

import server                                                  # noqa: E402

PASSED = []
FAILED = []

USER = "admin"
PASS = "correct-horse-battery-9"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


class Srv:
    def __init__(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def req(url, method="GET", data=None, headers=None, follow=False):
    """返回 (status, body_bytes, headers)。不自动跟随重定向。"""
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    op = urllib.request.build_opener(
        urllib.request.HTTPRedirectHandler() if follow else NoRedirect())
    try:
        with op.open(r, timeout=10) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def form(user, pw):
    return urllib.parse.urlencode({"user": user, "pass": pw}).encode()


def main():
    s = Srv()
    try:
        # ---------- 1. 什么都没配：一切照旧 ----------
        print("[1] 什么都没配时完全开放（局域网用法不变）")
        server.FINDER_USER = ""
        server.FINDER_PASS = ""
        st, body, _ = req(s.url("/api/ping"))
        check(st == 200, "接口直接可用", "HTTP %d" % st)
        st, body, _ = req(s.url("/"))
        check(st == 200 and b"<html" in body.lower(), "首页直接可用")
        st, body, _ = req(s.url("/api/portal"))
        check(st == 200 and b'"auth": ""' in body, "portal 报告「没开登录」",
              body[:60].decode())

        # ---------- 2. 开了账户密码 ----------
        server.FINDER_USER = USER
        server.FINDER_PASS = PASS
        server._login_ok()
        print("\n[2] 开了登录之后：不带 Cookie 一律挡住")
        st, body, _ = req(s.url("/api/ping"))
        check(st == 401, "接口 401", "HTTP %d" % st)
        check(b"need_login" in body, "响应里带 need_login 标记，前端能识别",
              body[:80].decode("utf-8", "ignore"))
        st, body, _ = req(s.url("/api/organized"))
        check(st == 401, "其它接口同样 401")
        st, body, _ = req(s.url("/"), headers={"Accept": "text/html,application/xhtml+xml"})
        check(st == 200 and "FINDER_USER".encode() in body, "浏览器请求首页 → 给登录页",
              "HTTP %d" % st)
        check(b"<form" in body and b"action=/login" in body, "登录页有表单")
        check(b'name=user' in body and b'name=pass' in body, "账户 + 密码两个框")
        check(b'name=token' not in body and "访问令牌".encode() not in body,
              "令牌那套已经彻底没了")

        print("\n[3] 凭据不对就回登录页，并说明原因")
        st, body, _ = req(s.url("/login"), method="POST", data=form(USER, "wrong"),
                          headers=FORM)
        check(st == 401, "密码错 → 401", "HTTP %d" % st)
        check("账户或密码不对".encode() in body, "页面上说明原因")
        st, _, _ = req(s.url("/login"), method="POST", data=form("someone", PASS),
                       headers=FORM)
        check(st == 401, "账户错 → 401", "HTTP %d" % st)
        st, _, _ = req(s.url("/login"), method="POST", data=b"user=&pass=", headers=FORM)
        check(st == 401, "空表单 → 401", "HTTP %d" % st)

        print("\n[4] 对了就换 Cookie（值是指纹，不是密码）")
        st, _, hdrs = req(s.url("/login"), method="POST",
                          data=form(USER, PASS), headers=FORM)
        check(st == 302, "登录成功 302 跳回首页", "HTTP %d" % st)
        sc = hdrs.get("Set-Cookie", "")
        sig = server._session_sig()
        check("mpj_token=" + sig in sc, "写了 mpj_token Cookie（凭据指纹）", sc[:80])
        check(PASS not in sc and USER + ":" not in sc, "Cookie 里没有密码/账户原文")
        check("HttpOnly" in sc, "Cookie 是 HttpOnly（JS 读不到）")
        check("SameSite=Lax" in sc, "Cookie 是 SameSite=Lax（挡住跨站 POST）")
        check("Secure" not in sc, "纯 HTTP 时不加 Secure（否则浏览器丢掉 Cookie）")

        cookie = "mpj_token=" + sig
        st, _, _ = req(s.url("/api/ping"), headers={"Cookie": cookie})
        check(st == 200, "带 Cookie → 200", "HTTP %d" % st)
        st, _, _ = req(s.url("/api/jobs"), headers={"Cookie": cookie})
        check(st == 200, "另一条接口也行")
        # SSE：EventSource 带不了 header，靠 Cookie
        st, _body, _ = req(s.url("/api/uiver"), headers={"Cookie": cookie,
                                                         "Accept": "text/event-stream"})
        check(st == 200, "SSE 那种请求靠 Cookie 同样通过")
        st, body, _ = req(s.url("/api/portal"), headers={"Cookie": cookie})
        check(b'"auth": "account"' in body, "portal 报告当前是账户模式",
              body[:70].decode())

        print("\n[5] 令牌那几条路都不认了（代码已删，不留兼容）")
        st, _, _ = req(s.url("/api/ping"), headers={"Authorization": "Bearer " + PASS})
        check(st == 401, "Bearer <密码> 不放行", "HTTP %d" % st)
        st, _, _ = req(s.url("/api/ping?token=x&user=%s&pass=%s" % (USER, PASS)))
        check(st == 401, "查询参数不算凭据", "HTTP %d" % st)
        st, _, _ = req(s.url("/api/ping"), headers={"Cookie": "mpj_token=" + PASS})
        check(st == 401, "把密码当 Cookie 值也不行", "HTTP %d" % st)

        print("\n[6] 只填一个 → 拒绝服务（而不是悄悄放开）")
        server.FINDER_USER = USER
        server.FINDER_PASS = ""
        st, body, _ = req(s.url("/"), headers={"Accept": "text/html,application/xhtml+xml"})
        check(st == 503, "首页 503", "HTTP %d" % st)
        check("鉴权配置不完整".encode() in body, "页面上写清楚发生了什么事")
        check(b"FINDER_PASS" in body, "点了名：缺的是 FINDER_PASS")
        st, body, _ = req(s.url("/api/ping"))
        check(st == 503, "接口也 503（不返回任何数据）", "HTTP %d" % st)
        server.FINDER_USER = ""
        server.FINDER_PASS = PASS
        st, _, _ = req(s.url("/api/ping"))
        check(st == 503, "反过来的半套（只填密码）同样 503", "HTTP %d" % st)
        server.FINDER_USER = USER
        server.FINDER_PASS = PASS
        st, _, _ = req(s.url("/api/ping"), headers={"Cookie": cookie})
        check(st == 200, "补齐后立刻恢复（不用重启）", "HTTP %d" % st)

        print("\n[7] 连错就锁（反代后面只有一个 IP，按 IP 限流没意义）")
        server._login_ok()
        for _i in range(server.AUTH_MAX_FAIL):
            req(s.url("/login"), method="POST", data=form(USER, "x"), headers=FORM)
        st, body, hdrs = req(s.url("/login"), method="POST", data=form(USER, PASS),
                             headers=FORM)
        check(st == 429, "锁上之后连正确密码也 429", "HTTP %d" % st)
        check(hdrs.get("Retry-After", "").isdigit(), "带 Retry-After 秒数",
              str(hdrs.get("Retry-After")))
        check("尝试太频繁".encode() in body, "页面上说明被暂时锁了")
        server._login_ok()                # 等价于等到锁过期
        st, _, _ = req(s.url("/login"), method="POST", data=form(USER, PASS), headers=FORM)
        check(st == 302, "解锁后能正常登录", "HTTP %d" % st)

        print("\n[8] 跨站 POST 被挡（CSRF 第二道闸）")
        st, _, _ = req(s.url("/api/delete"), method="POST", data=b'{"src":"x"}',
                       headers={"Cookie": cookie, "Content-Type": "application/json",
                                "Origin": "http://evil.example",
                                "Host": "127.0.0.1:%d" % s.port})
        check(st == 403, "Origin 不匹配 → 403", "HTTP %d" % st)
        st, _, _ = req(s.url("/api/delete"), method="POST", data=b'{"src":"x"}',
                       headers={"Cookie": cookie, "Content-Type": "application/json",
                                "Origin": s.url("").rstrip("/")})
        check(st != 403, "同源 Origin 放行（不是 403）", "HTTP %d" % st)

        print("\n[9] PWA 资源免登录（装到桌面时系统取图带不上 Cookie）")
        for p in ("/manifest.webmanifest", "/favicon.ico", "/icon-192.png"):
            st, _, _ = req(s.url(p))
            check(st == 200, "%s 免登录" % p, "HTTP %d" % st)
        st, _, _ = req(s.url("/sw.js"))
        check(st == 200, "sw.js 免登录")

        print("\n[10] 安全响应头")
        st, _, hdrs = req(s.url("/api/ping"), headers={"Cookie": cookie})
        for k, v in (("X-Content-Type-Options", "nosniff"),
                     ("Referrer-Policy", "no-referrer"),
                     ("X-Frame-Options", "SAMEORIGIN")):
            check(hdrs.get(k) == v, "%s: %s" % (k, v), str(hdrs.get(k)))

        print("\n[11] 退出登录会清 Cookie")
        st, _, hdrs = req(s.url("/logout"), method="POST", data=b"", headers=FORM)
        sc = hdrs.get("Set-Cookie", "")
        check(st == 302, "退出 302 回登录页", "HTTP %d" % st)
        check("Max-Age=0" in sc, "Cookie 被清空", sc[:80])

        print("\n[12] 改密码 → 旧 Cookie 立刻失效")
        old = "mpj_token=" + server._session_sig()
        server.FINDER_PASS = PASS + "-rotated"
        st, _, _ = req(s.url("/api/ping"), headers={"Cookie": old})
        check(st == 401, "旧 Cookie 失效（凭据指纹变了）", "HTTP %d" % st)
        server.FINDER_PASS = PASS

        print("\n[13] 反代给了 HTTPS：Cookie 自动加 Secure")
        st, _, hdrs = req(s.url("/login"), method="POST", data=form(USER, PASS),
                          headers=dict(FORM, **{"X-Forwarded-Proto": "https"}))
        sc = hdrs.get("Set-Cookie", "")
        check(st == 302 and "Secure" in sc, "X-Forwarded-Proto: https → Secure", sc[:80])
    finally:
        s.srv.shutdown()

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
