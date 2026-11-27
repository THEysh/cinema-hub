#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""访客身份回归：真实客户端 IP + 「内网 / 外网」判定。

用户需求：域名 `finder.example.com` 公网可达、内网 DNS 指回
192.168.1.100。他只想让程序**认得出这次是局域网还是外网**，然后各走各的。

这条链上最容易错的两件事，本文件全部钉住：

  1. **Docker 里对端永远是网关**（172.17.0.1），所以「内外网」只能靠反代塞进来的
     `X-Forwarded-For` 判 —— 而**转发头只有可信代理给的才作数**；
  2. 一旦谁都能伪造 `X-Forwarded-For: 192.168.1.9`，把「外网」伪装成「局域网」，
     后面所有按 scope 做的策略（限速、默认清晰度）就全都形同虚设。

跑法：python tools/tests/test_client_scope.py
"""

import os
import sys
import tempfile
import threading
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_scope_"))
os.environ["QB_URL"] = "http://127.0.0.1:1"
os.environ["PROWLARR_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["TMDB_API_KEY"] = ""
os.environ["FINDER_WARM"] = "0"

import server                                                  # noqa: E402

FAILED = []


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


class FakeH(object):
    """最小的 handler 桩：客户端身份层只用到 client_address 和 headers。"""

    def __init__(self, peer, xff=None, proto=None, host=None):
        self.client_address = (peer, 12345)
        self.headers = {}
        if xff is not None:
            self.headers["X-Forwarded-For"] = xff
        if proto is not None:
            self.headers["X-Forwarded-Proto"] = proto
        if host is not None:
            self.headers["Host"] = host


def with_gw(val):
    old = server._GW_CACHE.get("ip")
    server._GW_CACHE["ip"] = val
    return old


def test_ip():
    print("[1] 真实 IP：只有可信代理的转发头才作数")
    old = with_gw(None)
    try:
        h = FakeH("8.8.8.8", "192.168.1.9")
        check(server.client_ip(h) == "8.8.8.8",
              "不可信对端带 XFF → 仍按对端算（伪造无效）")
        check(server.client_ip(FakeH("127.0.0.1", "1.2.3.4")) == "1.2.3.4",
              "回环反代 → 采信 XFF")
        check(server.client_ip(FakeH("127.0.0.1", "192.168.1.5, 1.2.3.4")) == "1.2.3.4",
              "多跳取最右一个不可信地址（左边是客户端自己编的）")
        check(server.client_ip(FakeH("127.0.0.1", "")) == "127.0.0.1",
              "反代没给 XFF → 退回对端")
        check(server.client_ip(FakeH("127.0.0.1", "not-an-ip")) == "not-an-ip",
              "XFF 里是垃圾 → 原样带回（交给上层判 unknown，不抛异常）")

        old_tr = server.TRUST_PROXY
        server.TRUST_PROXY = False
        try:
            check(server.client_ip(FakeH("127.0.0.1", "1.2.3.4")) == "127.0.0.1",
                  "TRUST_PROXY=0 → 连回环反代也不看头")
        finally:
            server.TRUST_PROXY = old_tr
    finally:
        with_gw(old)


def test_trusted():
    print("[2] 可信代理名单：不能把路由器当代理（否则局域网内谁都能伪造）")
    old = with_gw("172.17.0.1")
    try:
        check(server._is_trusted_proxy("127.0.0.1"), "回环可信")
        check(server._is_trusted_proxy("::1"), "IPv6 回环可信")
        check(server._is_trusted_proxy("172.17.0.1"), "Docker 宿主（默认网关）可信")
        check(not server._is_trusted_proxy("192.168.1.1"),
              "★ 路由器 192.168.1.1 不可信（它后面就是全家设备）")
        check(not server._is_trusted_proxy("8.8.8.8"), "公网地址不可信")
        check(not server._is_trusted_proxy(""), "空地址不可信")
        old_tp = list(server._TRUSTED_PROXIES)
        server._TRUSTED_PROXIES.append("192.168.1.2")
        try:
            check(server._is_trusted_proxy("192.168.1.2"),
                  "写进 TRUSTED_PROXIES 的显式可信")
        finally:
            server._TRUSTED_PROXIES[:] = old_tp
    finally:
        with_gw(old)


def test_scope():
    print("[3] 内网 / 外网判定")
    old = with_gw("172.17.0.1")
    try:
        cases = [("192.168.1.9", "lan"), ("10.1.2.3", "lan"), ("172.16.0.9", "lan"),
                 ("172.31.255.1", "lan"), ("127.0.0.1", "lan"), ("::1", "lan"),
                 ("8.8.8.8", "wan"), ("114.114.114.114", "wan"),
                 ("garbage", "unknown"), ("", "unknown")]
        for ip, want in cases:
            got = server.client_scope(FakeH(ip))
            check(got == want, "%s → %s（得到 %s）" % (ip or "空", want, got))
        # 反代场景：对端是网关，真实 IP 在 XFF 里
        check(server.client_scope(FakeH("172.17.0.1", "192.168.1.9")) == "lan",
              "反代转进来的内网访客 → lan")
        check(server.client_scope(FakeH("172.17.0.1", "1.2.3.4")) == "wan",
              "反代转进来的公网访客 → wan")
        check(server._scope_tag(FakeH("172.17.0.1", "1.2.3.4")) == "[wan]",
              "日志标记 [wan]")
        # LAN_CIDRS 覆盖
        old_nets, old_cfg = server._LAN_NETS, list(server.LAN_CIDRS)
        server.LAN_CIDRS = ["100.64.0.0/10"]
        server._LAN_NETS = None
        try:
            check(server.client_scope(FakeH("100.64.1.1")) == "lan",
                  "LAN_CIDRS 覆盖生效（100.64/10 算内网）")
            check(server.client_scope(FakeH("192.168.1.9")) == "wan",
                  "覆盖后 192.168 不再算内网")
        finally:
            server.LAN_CIDRS = old_cfg
            server._LAN_NETS = old_nets
    finally:
        with_gw(old)


def test_cookie():
    print("[4] Cookie Secure：别被不可信的 X-Forwarded-Proto 骗到")
    old_env = os.environ.pop("FINDER_COOKIE_SECURE", None)
    try:
        check(server._cookie_secure(FakeH("8.8.8.8", proto="https")) is False,
              "不可信对端说 https → 不认（不加 Secure）")
        check(server._cookie_secure(FakeH("127.0.0.1", proto="https")) is True,
              "可信反代说 https → 加 Secure")
        check(server._cookie_secure(FakeH("127.0.0.1", proto="http")) is False,
              "可信反代说 http → 不加 Secure（纯 HTTP 加了会掉登录）")
        os.environ["FINDER_COOKIE_SECURE"] = "1"
        check(server._cookie_secure(FakeH("8.8.8.8")) is True,
              "FINDER_COOKIE_SECURE=1 强制打开")
    finally:
        os.environ.pop("FINDER_COOKIE_SECURE", None)
        if old_env is not None:
            os.environ["FINDER_COOKIE_SECURE"] = old_env


def test_api():
    print("[5] /api/ping 与 /api/portal 带出 scope / ip（真起一个服务）")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old = with_gw(None)
    try:
        def get(path, xff=None):
            # 起服务那一瞬间偶尔会被系统拒一次（0 号端口刚分配、accept 还没就绪），
            # 真起不来会连错三次并把原因打出来 —— 不能让它变成「偶发红灯」。
            import json
            import time as _t
            last = None
            for _ in range(3):
                req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path))
                if xff:
                    req.add_header("X-Forwarded-For", xff)
                try:
                    with urllib.request.urlopen(req, timeout=15) as r:
                        return json.loads(r.read().decode("utf-8"))
                except Exception as exc:                       # noqa: BLE001
                    last = exc
                    _t.sleep(0.2)
            print("      连不上：%s: %s" % (type(last).__name__, last))
            raise last

        p1 = get("/api/ping")
        check(p1.get("scope") == "lan" and p1.get("ip") == "127.0.0.1",
              "直连 → lan / 127.0.0.1（%s / %s）" % (p1.get("scope"), p1.get("ip")))
        p2 = get("/api/ping", xff="1.2.3.4")
        check(p2.get("scope") == "wan" and p2.get("ip") == "1.2.3.4",
              "经反代（回环）带公网 XFF → wan（%s / %s）" % (p2.get("scope"), p2.get("ip")))
        p3 = get("/api/ping", xff="192.168.1.42")
        check(p3.get("scope") == "lan" and p3.get("ip") == "192.168.1.42",
              "经反代带内网 XFF → lan（%s / %s）" % (p3.get("scope"), p3.get("ip")))
        port1 = get("/api/portal")
        check("scope" in port1 and "ip" in port1,
              "/api/portal 也有 scope / ip（%s）" % port1.get("scope"))
        check(port1.get("scope") == "lan", "portal 直连是 lan")
    finally:
        srv.shutdown()
        srv.server_close()
        with_gw(old)


def test_ui():
    print("[6] 前端：顶栏小标 + 判不出来就不显示")
    shell_tsx = open(os.path.join(os.path.dirname(TOOLS), "web", "src", "components", "layout", "AppShell.tsx"),
                     encoding="utf-8").read()
    check("const scope = pingQ.data?.scope" in shell_tsx, "AppShell 读取 ping.scope")
    check("scope === 'lan'" in shell_tsx or "scope === 'wan'" in shell_tsx or "scope &&" in shell_tsx,
          "顶栏按 scope 渲染内网/外网标签")


def test_portal_urls():
    print("[7] 顶栏外链：内网用主机名+端口，外网用公网地址，没配就藏起来")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old = with_gw(None)
    old_jf, old_qb = server.JELLYFIN_PUBLIC_URL, server.QB_PUBLIC_URL
    old_port = server.HOST_PORT_JELLYFIN
    try:
        server.HOST_PORT_JELLYFIN = 26296
        server.JELLYFIN_PUBLIC_URL = "https://jellyfin.example.com"
        server.QB_PUBLIC_URL = ""

        def portal(xff=None):
            req = urllib.request.Request("http://127.0.0.1:%d/api/portal" % port)
            if xff:
                req.add_header("X-Forwarded-For", xff)
            with urllib.request.urlopen(req, timeout=15) as r:
                import json
                return json.loads(r.read().decode("utf-8"))

        lan = portal()
        check(lan.get("jellyfin_url") == "http://127.0.0.1:26296",
              "内网 → 当前主机名 + 端口（%s）" % lan.get("jellyfin_url"))
        check(lan.get("qb_url") == "http://127.0.0.1:39990"
              or lan.get("qb_url", "").startswith("http://127.0.0.1:"),
              "内网 → qB 也是主机名 + 端口（%s）" % lan.get("qb_url"))

        wan = portal(xff="1.2.3.4")
        check(wan.get("scope") == "wan", "外网 scope=wan")
        check(wan.get("jellyfin_url") == "https://jellyfin.example.com",
              "外网 → JELLYFIN_PUBLIC_URL（%s）" % wan.get("jellyfin_url"))
        check(wan.get("qb_url") == "",
              "外网且没配 QB_PUBLIC_URL → 空（前端据此隐藏按钮）")

        server.QB_PUBLIC_URL = "https://qb.example.com"
        wan2 = portal(xff="1.2.3.4")
        check(wan2.get("qb_url") == "https://qb.example.com",
              "配了 QB_PUBLIC_URL → 外网就用它")

        server.JELLYFIN_PUBLIC_URL = ""
        wan3 = portal(xff="1.2.3.4")
        check(wan3.get("jellyfin_url") == "",
              "外网且没配 JELLYFIN_PUBLIC_URL → 空（藏按钮，不给死链）")
    finally:
        srv.shutdown()
        srv.server_close()
        with_gw(old)
        server.JELLYFIN_PUBLIC_URL, server.QB_PUBLIC_URL = old_jf, old_qb
        server.HOST_PORT_JELLYFIN = old_port


def test_ui_links():
    print("[8] 前端：按服务端给的地址渲染，空值隐藏")
    root = os.path.dirname(TOOLS)
    api_ts = open(os.path.join(root, "web", "src", "lib", "api.ts"), encoding="utf-8").read()
    shell_tsx = open(os.path.join(root, "web", "src", "components", "layout", "AppShell.tsx"), encoding="utf-8").read()
    check("export function resolvePortalUrls(" in api_ts, "有 resolvePortalUrls()")
    check("portal.jellyfin_url" in api_ts, "Jellyfin 用服务端给的 jellyfin_url")
    check("portal.qb_url" in api_ts, "qB 用服务端给的 qb_url")
    check("Object.prototype.hasOwnProperty.call(portal, 'qb_url')" in api_ts,
          "字段缺失（老服务端）才退回主机名+端口；明确给空则隐藏")
    check("{portalUrls.jellyfin && (" in shell_tsx and "{portalUrls.qb && (" in shell_tsx,
          "AppShell 按 portalUrls 条件渲染，空值隐藏")


def test_derive():
    print("[9] 外链域名按 Host 派生（换域名不用改 .env）")
    f = server.public_from_host
    check(f("finder.example.com", "https") == "https://jellyfin.example.com",
          "finder.example.com → jellyfin.example.com（%s）" % f("finder.example.com", "https"))
    check(f("finder.media.example.org", "https") == "https://jellyfin.media.example.org",
          "换一个域名照样推（%s）" % f("finder.media.example.org", "https"))
    check(f("finder.a.b.cn", "https") == "https://jellyfin.a.b.cn",
          "多级域名只换最左一段（%s）" % f("finder.a.b.cn", "https"))
    check(f("FINDER.Example.COM", "https") == "https://jellyfin.example.com",
          "大小写不敏感")
    check(f("finder.example.com.", "https") == "https://jellyfin.example.com",
          "结尾的点去掉（FQDN 写法）")
    check(f("finder.example.com:44881", "https") == "https://jellyfin.example.com",
          "https 落点不带端口（%s）" % f("finder.example.com:44881", "https"))
    check(f("finder.example.com:44881", "http") == "http://jellyfin.example.com:44881",
          "http 落点保留端口（%s）" % f("finder.example.com:44881", "http"))
    check(f("finder.example.com", "") == "https://jellyfin.example.com",
          "没说协议就按 https")

    for bad, why in (("192.168.1.100:44881", "IP"), ("[::1]:44881", "IPv6"),
                     ("localhost:44881", "localhost"), ("nas:44881", "单段主机名"),
                     ("other.example.com", "最左一段不是 finder"),
                     ("jellyfin.example.com", "已经是目标域名"),
                     ("find_er.example.com", "不合法主机名"),
                     ("", "空 Host")):
        check(f(bad, "https") == "", "派生不出来 → 空（%s）" % why)

    check(f("watch.x.cn", "https", "watch:stream") == "https://stream.x.cn",
          "前缀对可以换（watch:stream）")
    for badspec in ("", "finder:", ":jellyfin", "finder:jelly:fin", "fin der:jellyfin"):
        check(f("finder.example.com", "https", badspec) == "",
              "配置写坏就整条关掉（%r）" % badspec)

    # ---- 接口层：真实 Host 头 + 可信反代的协议头
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old = with_gw(None)
    old_jf, old_qb = server.JELLYFIN_PUBLIC_URL, server.QB_PUBLIC_URL
    old_swap, old_swapq = server.LINK_SWAP, server.LINK_SWAP_QB
    try:
        server.JELLYFIN_PUBLIC_URL = ""
        server.QB_PUBLIC_URL = ""
        server.LINK_SWAP = "finder:jellyfin"
        server.LINK_SWAP_QB = ""

        def portal(host, xff="1.2.3.4", proto=None):
            req = urllib.request.Request("http://127.0.0.1:%d/api/portal" % port)
            req.add_header("Host", host)
            req.add_header("X-Forwarded-For", xff)
            if proto:
                req.add_header("X-Forwarded-Proto", proto)
            with urllib.request.urlopen(req, timeout=15) as r:
                import json
                return json.loads(r.read().decode("utf-8"))

        w = portal("finder.example.com")
        check(w.get("scope") == "wan", "反代进来的算外网")
        check(w.get("jellyfin_url") == "https://jellyfin.example.com",
              "没配 .env 也能推出 Jellyfin 落点（%s）" % w.get("jellyfin_url"))
        check(w.get("qb_url") == "", "qB 默认不派生 → 仍然隐藏")

        w2 = portal("finder.media.example.org")
        check(w2.get("jellyfin_url") == "https://jellyfin.media.example.org",
              "换个域名不用改配置（%s）" % w2.get("jellyfin_url"))

        w3 = portal("finder.example.com:8080", proto="http")
        check(w3.get("jellyfin_url") == "http://jellyfin.example.com:8080",
              "http 直连时带上端口（%s）" % w3.get("jellyfin_url"))

        server.JELLYFIN_PUBLIC_URL = "https://jellyfin.manual.cn"
        w4 = portal("finder.example.com")
        check(w4.get("jellyfin_url") == "https://jellyfin.manual.cn",
              "显式配置优先于派生（%s）" % w4.get("jellyfin_url"))

        server.JELLYFIN_PUBLIC_URL = ""
        w5 = portal("127.0.0.1:44881", xff="1.2.3.4")
        check(w5.get("jellyfin_url") == "",
              "用 IP 进来派生不出域名 → 空（藏按钮，不给死链）")

        l = portal("finder.example.com", xff="192.168.1.42")
        check(l.get("scope") == "lan", "内网 DNS 解析回内网 IP 时仍算局域网")
        want = "http://finder.example.com:%d" % server.HOST_PORT_JELLYFIN
        check(l.get("jellyfin_url") == want,
              "局域网仍用「当前主机名 + 端口」（%s，期望 %s）"
              % (l.get("jellyfin_url"), want))
    finally:
        srv.shutdown()
        srv.server_close()
        with_gw(old)
        server.JELLYFIN_PUBLIC_URL, server.QB_PUBLIC_URL = old_jf, old_qb
        server.LINK_SWAP, server.LINK_SWAP_QB = old_swap, old_swapq



def main():
    for fn in (test_ip, test_trusted, test_scope, test_cookie, test_api,
               test_portal_urls, test_ui_links, test_ui, test_derive):
        fn()
    print("")
    print("[9] 反代/穿透进来时按 Host 判（frp 的 TCP 转发看不出访客 IP）")
    # 从 http://203.0.113.10:44881/ 进来，对端是本机反代 127.0.0.1，按 Host 判为外网。
    cases = [
        ("203.0.113.10:44881", "wan", "公网 IP 当 Host → 外网"),
        ("192.168.1.100:44881", "lan", "私网 IP 当 Host → 内网"),
        ("127.0.0.1:44881", "lan", "回环当 Host → 内网"),
        ("localhost:44881", "lan", "localhost → 内网"),
        ("finder.example.com", "wan", "域名 → 外网"),
        ("jellyfin.example.com:8443", "wan", "带端口的域名 → 外网"),
    ]
    for host, want, why in cases:
        got, src = server.client_scope_detail(FakeH("127.0.0.1", host=host))
        check(got == want and src == "host", "%s（%s/%s）" % (why, got, src))
    got, src = server.client_scope_detail(FakeH("127.0.0.1"))
    check(got == "lan" and src == "peer", "没有 Host 头 → 退回对端 IP（%s/%s）" % (got, src))
    # 直连局域网的老路径不受影响：对端不是可信反代，Host 再怎么写也按对端判
    got, src = server.client_scope_detail(FakeH("192.168.1.42", host="203.0.113.10:44881"))
    check(got == "lan" and src == "peer", "不可信对端仍然只按对端 IP 判（%s/%s）" % (got, src))
    # 有 XFF 时 XFF 优先：Host 写内网也不能把外网访客说成局域网
    got, src = server.client_scope_detail(
        FakeH("127.0.0.1", xff="1.2.3.4", host="192.168.1.100:44881"))
    check(got == "wan" and src == "xff", "XFF 优先于 Host（%s/%s）" % (got, src))
    # IPv6 字面量
    check(server.host_is_lan(FakeH("127.0.0.1", host="[::1]:44881")) is True,
          "IPv6 回环当 Host → 内网")
    check(server.host_is_lan(FakeH("127.0.0.1", host="[2001:db8::1]:44881")) is False,
          "IPv6 公网当 Host → 外网")

    print("")
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
