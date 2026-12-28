# -*- coding: utf-8 -*-
"""TMDB DNS 绕过层（`tools/tmdb_net.py`）—— 565 行、此前只有 1 次测试引用。

它给 `socket.getaddrinfo` 打补丁，是整个识别链的地基。出错的方式很隐蔽：
不报错，只是「每次都慢一点」或「海报整页转圈」，看起来永远是别的原因。

第 46 轮实测到的问题：`_parse_hosts()` 只校验「是不是合法 IP」，于是
`0.0.0.0 / 127.0.0.1 / 10.x / 192.168.x / 169.254.x / 224.0.0.1 / ::1 / fe80::`
全都照收，而 `image.tmdb.org` 在「可用 IP 不足两个」时会拿这些去补位 ——
`169.254.1.1` 让每张海报先吃满一次超时，`127.0.0.1` 等于把 TMDB 请求发给本机。

这里钉住的契约：
  · 只认**公有**地址；只认白名单域名（别把别人文件里的解析结果搬进我们的表）；
  · 白名单域名一个可用 IP 都没有时 `_pick()` 回 `None`（让上层回系统解析，模块头红线）；
  · 三个来源全挂时**不许**把好缓存冲掉；
  · 非白名单域名照旧走系统解析；拿 IP 失败时也要回落，不能吞掉真实错误；
  · `install()` 幂等，`TMDB_DIRECT=0` 时一个字节都不动。
"""
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
BASE = tempfile.mkdtemp(prefix="mpj_tn_")
os.environ.update({"STATE_DIR": BASE, "TMDB_IP_REFRESH": "21600"})
sys.path.insert(0, TOOLS)

import tmdb_net as T                                          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def main():
    print("[1] `_usable_ip`：只认公有地址")
    reserved = ["0.0.0.0", "127.0.0.1", "127.1.2.3", "10.0.0.5", "172.16.3.4",
                "192.168.1.9", "169.254.1.1", "224.0.0.1", "239.1.2.3",
                "255.255.255.255", "::1", "fe80::1", "fc00::1", "2001:db8::5",
                "::ffff:127.0.0.1", "", "not-an-ip", "1.1.1", "999.1.1.1"]
    bad = [ip for ip in reserved if T._usable_ip(ip)]
    check(bad == [], "19 种保留/非法地址全被拒", bad)
    good = ["1.1.1.1", "3.170.103.4", "13.32.205.113", "2606:4700::1111"]
    miss = [ip for ip in good if not T._usable_ip(ip)]
    check(miss == [], "4 个公有地址都放行", miss)

    print()
    print("[2] `_parse_hosts`：只留白名单域名 + 只留公有 IP")
    d = T._parse_hosts("""# 注释行
1.1.1.1 api.themoviedb.org
0.0.0.0 api.themoviedb.org
127.0.0.1 api.themoviedb.org
10.0.0.5 api.themoviedb.org
192.168.1.9 image.tmdb.org
169.254.1.1 image.tmdb.org
224.0.0.1 image.tmdb.org
::1 api.themoviedb.org
fe80::1 api.themoviedb.org
2001:db8::5 api.themoviedb.org
8.8.8.8 evil.example.com
2.2.2.2 api.themoviedb.org
not-an-ip api.themoviedb.org
2.2.2.2
""")
    check(sorted(d) == ["api.themoviedb.org"], "非白名单域名与全保留地址的域名都不出现", sorted(d))
    check(sorted(d.get("api.themoviedb.org", ())) == ["1.1.1.1", "2.2.2.2"], "api 只留两个公有 IP",
          sorted(d.get("api.themoviedb.org", ())))
    check("image.tmdb.org" not in d, "image 全是保留地址 → 整个域名不出现", d.get("image.tmdb.org"))
    check(d.get("evil.example.com") is None, "别人文件里的 8.8.8.8 不许进来")

    print()
    print("[3] `_pick`：没有可用 IP 时回 None（红线：让上层走系统解析）")
    T._ips.clear()
    T._rr.clear()
    T._ips["api.themoviedb.org"] = [{"ip": "3.170.103.4", "ok": False}]
    check(T._pick("api.themoviedb.org") is None, "api 全军覆没 → None")
    T._ips["image.tmdb.org"] = [{"ip": "169.254.1.1", "ok": False},
                                 {"ip": "127.0.0.1", "ok": False}]
    check(T._pick("image.tmdb.org") is None, "image 只剩保留地址 → None（不许拿本机地址顶）")
    T._ips["image.tmdb.org"] = [{"ip": "169.150.236.99", "ok": True},
                                 {"ip": "169.254.1.1", "ok": False}]
    got = {T._pick("image.tmdb.org") for _ in range(6)}
    check(got == {"169.150.236.99"}, "有可用 IP 时只用可用的（坏的不补位）", got)
    T._ips["image.tmdb.org"] = [{"ip": "1.2.3.4", "ok": False},
                                 {"ip": "5.6.7.8", "ok": False},
                                 {"ip": "127.0.0.1", "ok": False}]
    got2 = {T._pick("image.tmdb.org") for _ in range(6)}
    check(got2 == {"1.2.3.4", "5.6.7.8"}, "都不好时在「公有但探测失败」之间轮换", got2)

    print()
    print("[4] `refresh`：三个来源全挂 → 好缓存一个都不许丢")
    T._ips.clear()
    T._ips["api.themoviedb.org"] = [{"ip": "3.170.103.4", "ok": True}]
    real = (T._fetch_first, T._cloudfront_sample, T._probe_round)
    T._fetch_first = lambda urls, timeout=12: None
    T._cloudfront_sample = lambda segments=24, per_seg=2: []
    try:
        r = T.refresh(force=True)
        # 返回值语义是「这一轮真的跑了」，不是「拉到了新 IP」——种子 IP 探完照样算跑了
        check(r is True, "这一轮确实执行了", r)
        check(T._ips.get("api.themoviedb.org"), "内存里的好 IP 还在")
        disk = json.load(io.open(T.CACHE_FILE, encoding="utf-8")).get("hosts") or {}
        check(disk.get("api.themoviedb.org"), "磁盘缓存也没被冲掉", disk)
    finally:
        T._fetch_first, T._cloudfront_sample, T._probe_round = real

    print()
    print("[5] `refresh` 拿到一堆保留地址 → 不许污染缓存")
    T._ips.clear()
    T._fetch_first = lambda urls, timeout=12: (
        "0.0.0.0 api.themoviedb.org\n127.0.0.1 image.tmdb.org\n10.1.2.3 api.tmdb.org\n")
    T._probe_round = lambda cand: ({}, 0)
    try:
        T.refresh(force=True)
        leaked = [(h, x["ip"]) for h, v in T._ips.items() for x in v if not T._usable_ip(x["ip"])]
        check(leaked == [], "表里没有保留地址", leaked)
        check(T._pick("api.themoviedb.org") is None, "api 仍然回 None")
    finally:
        T._fetch_first, T._probe_round = real[0], real[2]

    print()
    print("[6] `_patched_gai`：只拦白名单，其它照旧；拿 IP 失败要回落")
    seen = []
    real_gai = T._ORIG_GAI

    def fake_gai(host, port, family=0, type=0, proto=0, flags=0):
        seen.append((host, port))
        return [("ok", host, port)]
    T._ORIG_GAI = fake_gai
    try:
        T._ips.clear()
        T._rr.clear()
        T._ips["api.themoviedb.org"] = [{"ip": "3.170.103.4", "ok": True}]
        seen.clear()
        T._patched_gai("api.themoviedb.org", 443)
        check(seen == [("3.170.103.4", 443)], "白名单域名换成 IP", seen)
        seen.clear()
        T._patched_gai("api.m-team.cc", 443)
        check(seen == [("api.m-team.cc", 443)], "馒头域名一个字节不改", seen)
        seen.clear()
        T._patched_gai(b"api.themoviedb.org", 443)
        check(seen == [("3.170.103.4", 443)], "bytes 形式的域名也认", seen)
        seen.clear()
        T._ips["image.tmdb.org"] = [{"ip": "127.0.0.1", "ok": False}]
        T._patched_gai("image.tmdb.org", 443)
        check(seen == [("image.tmdb.org", 443)], "没有可用 IP → 回落系统解析", seen)

        def boom(host, port, family=0, type=0, proto=0, flags=0):
            seen.append((host, port))
            if host == "3.170.103.4":
                raise OSError("no route")
            return [("ok", host, port)]
        T._ORIG_GAI = boom
        seen.clear()
        out = T._patched_gai("api.themoviedb.org", 443)
        check(seen == [("3.170.103.4", 443), ("api.themoviedb.org", 443)],
              "IP 连不上时回落原解析（不吞错误）", seen)
        check(out == [("ok", "api.themoviedb.org", 443)], "返回的是原解析结果", out)
    finally:
        T._ORIG_GAI = real_gai

    print()
    print("[7] `install()` 幂等；`TMDB_DIRECT=0` 时不动 socket")
    check(T.install() in (True, False), "install 可调用")
    check(T.install() is False, "第二次 install 返回 False（幂等）")

    real_enabled = T.ENABLED
    try:
        T.ENABLED = False
        T._installed = False
        sock_before = T.socket.getaddrinfo
        check(T.install() is False, "关掉时 install 什么都不做")
        check(T.socket.getaddrinfo is sock_before, "socket.getaddrinfo 没被替换")
    finally:
        T.ENABLED = real_enabled
        T._installed = False

    print()
    print("[8] `status()`：形状稳定、不抛")
    s = T.status()
    check(isinstance(s, dict), "返回 dict", type(s).__name__)
    check("enabled" in s, "带 enabled")
    check(T._usable_ip("1.1.1.1") and not T._usable_ip("0.0.0.0"), "过滤函数还在生效")

    print()
    print("[9] 缓存里的脏 ms 不许炸（install 是裸调用，炸了整个进程起不来）")
    dirty = {"updated": 0, "hosts": {
        "api.themoviedb.org": [
            {"ip": "1.1.1.1", "ok": True, "ms": "1.2s"},        # 字符串
            {"ip": "3.170.103.4", "ok": True, "ms": 120.5},     # 正常
            {"ip": "13.32.205.113", "ok": True, "ms": None},    # 缺失
            {"ip": "108.159.227.27", "ok": True, "ms": -5},     # 负数
            {"ip": "9.9.9.9", "ok": True, "ms": True},          # 布尔（不是数字）
            "垃圾条目",
        ],
        "image.tmdb.org": [{"ip": "169.150.236.99", "ok": True}],
        "not-in-whitelist.example": [{"ip": "1.1.1.1", "ok": True}],
    }}
    with open(T.CACHE_FILE, "w", encoding="utf-8") as fh:
        json.dump(dirty, fh)
    try:
        c = T._load_cache()
        err = ""
    except Exception as exc:                      # noqa: BLE001
        c, err = {}, "%s: %s" % (type(exc).__name__, exc)
    check(err == "", "读脏缓存不抛异常", err)
    api = c.get("api.themoviedb.org") or []
    check(len(api) == 5, "5 个合法 IP 都留着（垃圾条目被丢）", len(api))
    check(api and api[0]["ip"] == "3.170.103.4", "延迟最正常的排第一", api[:1])
    check(all(x["ms"] is None or isinstance(x["ms"], float) for x in api),
          "ms 一律是 float 或 None", [x["ms"] for x in api])
    check("not-in-whitelist.example" not in c, "非白名单域名不进表")

    import socket as _socket
    real_gai = _socket.getaddrinfo
    keep = (T.ENABLED, T._installed, T._loop, T._THREAD, T._ORIG_GAI)
    T.ENABLED, T._installed = True, False
    T._loop = lambda: None                        # 别真去探网
    try:
        T.install()
        T.install()
        check(True, "脏缓存下 install() 不抛，且可重复调用")
    except Exception as exc:                      # noqa: BLE001
        check(False, "脏缓存下 install() 不抛", "%s: %s" % (type(exc).__name__, exc))
    finally:
        _socket.getaddrinfo = real_gai
        T.ENABLED, T._installed, T._loop, T._THREAD, T._ORIG_GAI = keep

    print()
    print("[10] hosts 一行多个域名（合法写法，镜像确实这么写）")
    d = T._parse_hosts("1.1.1.1 api.themoviedb.org www.themoviedb.org example.com\n"
                       "3.170.103.4  api.themoviedb.org\n")
    check(d.get("api.themoviedb.org") == {"1.1.1.1", "3.170.103.4"},
          "同一行的第一个域名拿到 IP", d.get("api.themoviedb.org"))
    check(d.get("www.themoviedb.org") == {"1.1.1.1"}, "同一行后续的白名单域名也拿到",
          d.get("www.themoviedb.org"))
    check("example.com" not in d, "非白名单域名不进来")


if __name__ == "__main__":
    try:
        main()
    finally:
        T._STOP.set()
        shutil.rmtree(BASE, ignore_errors=True)

    print()
    if FAILED:
        print("ok=0 fail=%d" % len(FAILED))
        print("失败项：%r" % (FAILED,))
        sys.exit(1)
    print("ok=%d fail=0" % len(PASSED))
else:
    import unittest

    class TestTmdbNetScript(unittest.TestCase):
        def test_tmdb_net_suite(self):
            try:
                main()
            finally:
                T._STOP.set()
                shutil.rmtree(BASE, ignore_errors=True)
            self.assertEqual(FAILED, [], f"tmdb_net assertions failed: {FAILED}")
