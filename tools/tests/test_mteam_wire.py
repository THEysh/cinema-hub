#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""馒头传输层：**一次逻辑调用只能发一个 HTTP 请求**（纯离线，假 DNS + 假连接）。

背景（2026-11-10 现场）：
    刷流页长期显示「馒头限流，暂时取不到新种；成人区：馒头限流…」，日志里
    「限流第 N 次命中」间隔**精确 180 秒**，持续一小时。查下来不是轮询太密，
    而是每次逻辑请求被放大 4 倍：

      api2.m-team.cc 解析出 4 个边缘 IP，旧代码对这 4 个 IP **并发跑完整 POST**
      （含 body），谁先回用谁 —— 另外 3 份同样的请求也已经打到站方了。
      馒头按请求数限速（第三方站点定义：1 req/s、突发 3）。刷流一轮查两个分区
      = 8 个请求，落在 1 秒内，必然触发。

修法：并发**只到握手为止**，请求只发一次；失败才换下一条已握手的连接（最多 2 条）。

本测试锁住：
  1. 一次逻辑调用 → 恰好 1 个 HTTP 请求（这是核心）；
  2. 第一条连接发请求失败时，换第二条重发，最多 2 次；
  3. 没用上的握手连接全部关闭（不泄漏 fd）；
  4. 慢 IP 不会拖慢总时长（并发握手的收益必须保留）；
  5. 全部握手失败时报错，而不是静默返回。

跑法：python tools/tests/test_mteam_wire.py
"""

import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ["STATE_DIR"] = tempfile.mkdtemp(prefix="mpj_wire_")

import server                                                  # noqa: E402

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


class FakeTLS:
    """假连接：只记录「有没有被发过请求 / 有没有被关」。"""

    def __init__(self, ip):
        self.ip = ip
        self.closed = False
        self.lock = threading.Lock()

    def close(self):
        with self.lock:
            self.closed = True


def scenario(ips, connect_delay=None, exchange_fail_first=0):
    """跑一次 _mteam_post_one，返回 (结果, 统计)。

    connect_delay: {ip: 秒} 个别 IP 握手慢
    exchange_fail_first: 前 N 次 exchange 抛异常（模拟响应被掐断）
    """
    stats = {"opened": [], "exchanges": [], "closed": 0, "error": None,
             "sockets": []}
    state = {"fail_left": exchange_fail_first}

    def fake_resolve(host):
        return list(ips)

    def fake_connect(ip, host, ctx, per):
        if connect_delay and ip in connect_delay:
            time.sleep(connect_delay[ip])
        stats["opened"].append(ip)
        tls = FakeTLS(ip)
        stats["sockets"].append(tls)
        return tls

    def fake_exchange(tls, host, path, body, headers, ip=""):
        stats["exchanges"].append(ip)
        # 和真实 _mteam_exchange 一样记一笔（真实实现里这行就在收发之后）
        server._mt_note(path, 1, True)
        if state["fail_left"] > 0:
            state["fail_left"] -= 1
            raise RuntimeError("响应被截断")
        return {"status": 200, "body": b'{"code":0}', "ip": ip}

    old = (server._mteam_resolve, server._mteam_connect, server._mteam_exchange)
    server._mteam_resolve = fake_resolve
    server._mteam_connect = fake_connect
    server._mteam_exchange = fake_exchange
    t0 = time.time()
    try:
        out = server._mteam_post_one("api2.example", "/api/x", b"{}",
                                     {"x-api-key": "k"}, 20.0)
        err = None
    except Exception as exc:            # noqa: BLE001
        out, err = None, exc
    finally:
        server._mteam_resolve, server._mteam_connect, server._mteam_exchange = old
    elapsed = time.time() - t0
    stats["closed"] = 0
    stats["elapsed"] = elapsed
    stats["error"] = err
    return out, stats


def main():
    ips = ["10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4"]

    print("[1] 一次逻辑调用只能发一个 HTTP 请求（本次修复的核心）")
    out, st = scenario(ips)
    check(st["error"] is None, "正常返回", repr(st["error"]))
    check(len(st["exchanges"]) == 1, "只发了 1 个请求",
          "实际 %d 个：%s" % (len(st["exchanges"]), st["exchanges"]))
    check(len(st["opened"]) >= 1, "握手并发过（至少开了一条）", "%d 条" % len(st["opened"]))
    check(out and out.get("status") == 200, "拿到响应")

    print("\n[2] 第一条连接发请求失败 → 换第二条重发，最多 2 次")
    out, st = scenario(ips, exchange_fail_first=1)
    check(st["error"] is None, "最终成功", repr(st["error"]))
    check(len(st["exchanges"]) == 2, "恰好重发 1 次",
          "实际 %d 个" % len(st["exchanges"]))
    out, st = scenario(ips, exchange_fail_first=5)
    check(st["error"] is not None, "两次都失败就报错（不无限重试）")
    check(len(st["exchanges"]) <= 2, "最多 2 次请求",
          "实际 %d 个" % len(st["exchanges"]))

    print("\n[3] 没用上的握手连接必须全部关闭（含我们返回之后才握完的）")
    out, st = scenario(ips, connect_delay={ip: 0.15 for ip in ips})
    time.sleep(0.6)
    check(len(st["exchanges"]) == 1, "仍然只发 1 个请求")
    check(st["error"] is None, "正常返回")
    check(st["sockets"] and all(s.closed for s in st["sockets"]),
          "所有握手连接都已关闭（不泄漏 fd）",
          "开 %d 条，未关 %d 条" % (len(st["sockets"]),
                                    sum(1 for s in st["sockets"] if not s.closed)))

    print("\n[4] 慢 IP 不能拖慢总时长（并发握手的收益要保住）")
    out, st = scenario(ips, connect_delay={"10.0.0.1": 0.6, "10.0.0.2": 0.6,
                                           "10.0.0.3": 0.6, "10.0.0.4": 0.6})
    # 串行要 4×0.6 = 2.4 秒；并发握手应该只等最快的那一条
    check(st["elapsed"] < 1.0, "4 个 IP 都慢 0.6s，并发下只等 1 个（串行要 2.4s）",
          "%.2fs" % st["elapsed"])
    check(len(st["exchanges"]) == 1, "仍然只发 1 个请求")

    out, st = scenario(ips, connect_delay={"10.0.0.1": 0.0, "10.0.0.2": 0.3,
                                           "10.0.0.3": 0.3, "10.0.0.4": 0.3})
    check(st["elapsed"] < 0.2, "快的 IP 一握上就走，不等慢的", "%.2fs" % st["elapsed"])

    print("\n[5] 全部握手失败 → 明确报错")
    def no_connect(ip, host, ctx, per):
        raise OSError("handshake timeout")

    old = (server._mteam_resolve, server._mteam_connect)
    server._mteam_resolve = lambda host: list(ips)
    server._mteam_connect = no_connect
    try:
        server._mteam_post_one("api2.example", "/api/x", b"{}", {}, 5.0)
        raised = ""
    except Exception as exc:            # noqa: BLE001
        raised = str(exc)
    finally:
        server._mteam_resolve, server._mteam_connect = old
    check(bool(raised), "抛错", raised[:60])
    check("handshake" in raised or "馒头" in raised, "错误里带原因", raised[:60])

    print("\n[6] DNS 去重与兜底")
    old = server.socket.getaddrinfo
    try:
        server.socket.getaddrinfo = lambda *a, **k: [
            (2, 1, 6, "", ("1.1.1.1", 443)), (2, 1, 6, "", ("1.1.1.1", 443)),
            (2, 1, 6, "", ("2.2.2.2", 443))]
        got = server._mteam_resolve("x")
    finally:
        server.socket.getaddrinfo = old
    check(got == ["1.1.1.1", "2.2.2.2"], "同一 IP 只留一次", str(got))

    print("\n[7] 请求计数：排查限流时说数，不靠猜")
    # 先确认真实实现里确实接了计数器（否则计数永远是 0，测试也会假绿）
    import inspect
    src_ex = inspect.getsource(server._mteam_exchange)
    check("_mt_note(" in src_ex, "真实 _mteam_exchange 里接了 _mt_note")
    server._MT_REQ.clear()
    out, st = scenario(ips)
    n0 = server.mteam_req_stats(600)["n"]
    check(n0 == 1, "一次逻辑调用 → 计数只 +1（不是 +4）", "n=%d" % n0)
    out, st = scenario(ips, exchange_fail_first=1)
    n1 = server.mteam_req_stats(600)["n"]
    check(n1 == n0 + 2, "重发一次 → 计数 +2", "n=%d（期望 %d）" % (n1, n0 + 2))
    stats = server.mteam_req_stats(600)
    check(len(stats["last"]) <= 8, "只回最近 8 条明细", str(len(stats["last"])))
    check(all("path" in x and "ago" in x for x in stats["last"]), "明细字段齐全")
    check(server.mteam_req_stats(0.0)["n"] == 0, "窗口外的旧记录不算进去")

    print("\n[8] 入口级故障：地区拦截要说人话，并记住能用的入口（2026-11-17）")
    def resp(status, body):
        return (b"HTTP/1.1 " + status + b"\r\nContent-Type: text/html\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)

    region = resp(b"403 Forbidden",
                  b"<h1>403 Forbidden</h1><p>The region has been denied.</p>")
    try:
        server._parse_http(region, "1.2.3.4")
        msg = ""
    except Exception as exc:            # noqa: BLE001
        msg = str(exc)
    check("403" in msg and "地区" in msg, "403 地区拦截 → 文案带「地区被拒」", msg[:60])
    plain = resp(b"403 Forbidden", b"<h1>403 Forbidden</h1><p>denied by rule</p>")
    try:
        server._parse_http(plain, "1.2.3.4")
        msg2 = ""
    except Exception as exc:            # noqa: BLE001
        msg2 = str(exc)
    check(msg2 == "HTTP 403", "普通 403 不加地区结论", msg2[:60])
    ok = resp(b"200 OK", b"{}")
    check(server._parse_http(ok, "1.2.3.4") == b"{}", "200 正常返回 body")

    # 域名级失败 → 换下一个；成功一次就记住，下次只打它
    tried = []
    good = {"host": ""}

    def fake_one(host, path, body, headers, budget):
        tried.append(host)
        if host == "api2.example":
            raise RuntimeError("HTTP 403 地区被拒（1.2.3.4 这个出口被馒头 CDN 拦了）")
        good["host"] = host
        return b'{"code":0}'

    old_one = server._mteam_post_one
    old_good = server._MT_GOOD[0]
    server._mteam_post_one = fake_one
    server._MT_GOOD[0] = ""
    try:
        out = server._mteam_post(["api2.example", "api.example"],
                                 "/api/x", b"{}", {}, 20.0)
        check(out == b'{"code":0}', "第一个入口被拒 → 自动换下一个并成功")
        check(tried == ["api2.example", "api.example"],
              "域名之间串行试探，只多打一个", str(tried))
        check(server._MT_GOOD[0] == "api.example", "记住能用的入口",
              server._MT_GOOD[0])
        tried[:] = []
        server._mteam_post(["api2.example", "api.example"], "/api/x", b"{}", {}, 20.0)
        check(tried == ["api.example"], "记住之后不再先撞坏的那个", str(tried))
        tried[:] = []
        try:
            server._MT_GOOD[0] = ""
            server._mteam_post(["api2.example"], "/api/x", b"{}", {}, 20.0)
            allfail = ""
        except Exception as exc:        # noqa: BLE001
            allfail = str(exc)
        check("地区" in allfail, "全部不可用时错误里保留原因", allfail[:60])
    finally:
        server._mteam_post_one = old_one
        server._MT_GOOD[0] = old_good

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
