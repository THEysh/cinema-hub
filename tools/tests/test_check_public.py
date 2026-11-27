# -*- coding: utf-8 -*-
"""换域名验收脚本（tools/check_public.py）—— 2026-11-25 的两个真缺陷。

背景一：这个脚本唯一的用途就是「刚换完域名/刚接完反代，先验一遍」。而那个时刻
最可能的结果是**连不上**（域名没解析、证书不对、端口被挡、反代没起）。以前 req()
是裸的 OPENER.open，第一个请求就抛 URLError，用户拿到的是一段 traceback，
一条结论都没有 —— 脚本在最该给答案的时候反过来崩了。

背景二：文档写着会验 8 项，其中有一项是播放页（/play/<hash>/<idx>），代码里
根本没有这个请求。而「反代只转发了页面、没放行 /play/ /s/ /b/ /hls/」正是换域名
之后最常见的半通状态：页面能开、点播放没反应，验不出来就等于没验。
"""
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
PROJECT = Path(TOOLS).parent
sys.path.insert(0, TOOLS)

import check_public as cp                                             # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


class Router:
    """把 cp.req 换成按 URL 查表：测试里不发一个真请求。"""

    def __init__(self, table, default=(404, {}, b"")):
        self.table = dict(table)
        self.default = default
        self.calls = []

    def __call__(self, url, data=None, headers=None, timeout=60):
        self.calls.append(url)
        if url in self.table:
            return self.table[url]
        return self.default

    def called(self, path):
        return any(u.endswith(path) for u in self.calls)


BIG = ("找片助手 " + "x" * 100001).encode("utf-8")


def happy_table(base):
    h = "a" * 40
    return {
        base + "/": (200, {"Content-Encoding": "gzip"}, BIG),
        base + "/api/ping": (401, {}, b'{"ok":false}'),
        base + "/login": (302, {"Set-Cookie": "mpj_token=tok; Path=/; HttpOnly"}, b""),
        base + "/api/brush/config": (200, {}, b'{"ok":true}'),
        base + "/api/portal": (200, {}, json.dumps(
            {"scope": "lan", "ip": "192.168.1.9",
             "jellyfin_url": "https://jellyfin.example.com"}).encode()),
        base + "/api/list": (200, {}, json.dumps([{"hash": h}]).encode()),
        base + "/play/" + h + "/0": (200, {"Content-Type": "text/html; charset=utf-8"},
                                     b"<!doctype html><video src='/b/" + h.encode() + b"/0'>"),
    }


def run_main(argv, router, sse=(3, 0.2, ""), env=None):
    old = (cp.req, cp.sse_probe, cp.env_file, sys.argv)
    cp.req = router
    cp.sse_probe = lambda url, headers, want=3, limit=25.0: sse
    cp.env_file = lambda: dict(env if env is not None
                              else {"FINDER_USER": "u", "FINDER_PASS": "p"})
    cp.ROWS[:] = []
    cp.LAST_ERR[0] = ""
    buf = io.StringIO()
    try:
        sys.argv = ["check_public.py"] + list(argv)
        with contextlib.redirect_stdout(buf):
            rc = cp.main()
    finally:
        cp.req, cp.sse_probe, cp.env_file, sys.argv = old
    return rc, buf.getvalue(), list(cp.ROWS)


def rows_by_name(rows, needle):
    return [r for r in rows if needle in r[1]]


def main():
    base = "http://finder.lan:44881"

    print("[1] 全部正常时：一条不红，退出码 0")
    R = Router(happy_table(base))
    rc, out, rows = run_main([base], R)
    check(rc == 0, "退出码 0", rc)
    check(bool(rows) and all(r[0] for r in rows), "所有行都是 ✓",
          [r[1] for r in rows if not r[0]])
    check("全部通过" in out, "末行是「全部通过」")
    check(not [r for r in rows if not r[0]], "没有红行",
          [r[1] for r in rows if not r[0]])

    print("[1b] https 访问却给了没有 Secure 的 Cookie → 必须红")
    hb = "https://finder.example.com"
    rc1b, out1b, rows1b = run_main([hb], Router(happy_table(hb)))
    n1b = rows_by_name(rows1b, "Secure 与访问协议一致")
    check(bool(n1b) and n1b[0][0] is False, "这一项判红", n1b)
    check(rc1b == 1, "退出码 1", rc1b)

    print("[2] 真缺陷一：连不上时不许抛 traceback，要逐条给结论")
    class Down(Router):
        def __call__(self, url, data=None, headers=None, timeout=60):
            self.calls.append(url)
            cp.LAST_ERR[0] = ("URLError: <urlopen error [Errno 111] "
                              "Connection refused>")
            return 0, {}, b""
    rc2, out2, rows2 = run_main([base], Down({}))
    check(rc2 == 1, "退出码 1（不是崩）", rc2)
    check(len(rows2) == 1, "只报一条结论就停（后面的项没意义）", len(rows2))
    check(rows2 and "连得上" in rows2[0][1] and not rows2[0][0],
          "这一条就是「连得上 …」并且是红的", rows2 and rows2[0][1])
    check("Connection refused" in (rows2[0][2] if rows2 else ""),
          "把真实原因带出来了", rows2 and rows2[0][2])
    check("nslookup" in out2 and "curl -v" in out2,
          "给了「先查什么」四行提示")

    print("[3] 真缺陷一（单测）：req() 自己不抛异常，状态码 0 + 记原因")
    cp.LAST_ERR[0] = ""
    st, hd2, bd = cp.req("http://127.0.0.1:1/", timeout=5)
    check(st == 0 and hd2 == {} and bd == b"", "连不上返回 (0, {}, b'')", (st,))
    check("URLError" in cp.LAST_ERR[0] or "OSError" in cp.LAST_ERR[0],
          "原因记在 LAST_ERR 里", cp.LAST_ERR[0])

    print("[4] 真缺陷二：播放页必须真的去请求一次")
    R4 = Router(happy_table(base))
    run_main([base], R4)
    check(R4.called("/api/list"), "先拿一个 hash（/api/list）")
    check(R4.called("/play/" + "a" * 40 + "/0"), "真的请求了 /play/<hash>/0")

    print("[5] 播放页半通：页面能开但流地址写死本机端口 → 必须红")
    t5 = happy_table(base)
    t5[base + "/play/" + "a" * 40 + "/0"] = (
        200, {"Content-Type": "text/html; charset=utf-8"},
        b"<video src='http://127.0.0.1:8900/s/a/0'>")
    rc5, out5, rows5 = run_main([base], Router(t5))
    n5 = rows_by_name(rows5, "流地址没写死本机端口")
    check(bool(n5) and n5[0][0] is False, "这一项判红", n5)
    check(":8900" in (n5[0][2] if n5 else ""), "指出是哪个端口写死了",
          n5 and n5[0][2])
    check(rc5 == 1, "退出码 1", rc5)

    print("[6] 播放页打不开：/play/ 没被反代放行 → 必须红")
    t6 = happy_table(base)
    t6[base + "/play/" + "a" * 40 + "/0"] = (404, {}, b"not found")
    rc6, out6, rows6 = run_main([base], Router(t6))
    n6 = rows_by_name(rows6, "播放页能打开")
    check(bool(n6) and n6[0][0] is False, "「播放页能打开」判红", n6)

    print("[7] 库里一个 hash 都没有 → 跳过，不判红（空库不是反代的问题）")
    t7 = happy_table(base)
    t7[base + "/api/list"] = (200, {}, b"[]")
    t7[base + "/api/library"] = (200, {}, b'{"groups":[]}')
    rc7, out7, rows7 = run_main([base], Router(t7))
    check("跳过" in out7 and "播放页无从验" in out7, "打印了跳过原因")
    check(not rows_by_name(rows7, "播放页能打开"), "没有为它加一行红/绿",
          rows_by_name(rows7, "播放页能打开"))
    check(rc7 == 0, "整体仍然通过", rc7)

    print("[8] /api/library 回的是怪东西也不许崩")
    t8 = happy_table(base)
    t8[base + "/api/list"] = (200, {}, b"not json")
    t8[base + "/api/library"] = (200, {}, b'{"groups":[{"items":[{"hash":42}]}]}')
    rc8, out8, _rows8 = run_main([base], Router(t8))
    check(rc8 in (0, 1), "没抛异常（拿到退出码）", rc8)

    print("[9] SSE 一行都没有 → 判红并说明")
    rc9, out9, rows9 = run_main([base], Router(happy_table(base)),
                               sse=(0, 25.0, ""))
    n9 = rows_by_name(rows9, "SSE 有事件流出来")
    check(bool(n9) and n9[0][0] is False, "SSE 判红", n9)
    rc9b, out9b, rows9b = run_main([base], Router(happy_table(base)),
                                  sse=(0, 0.1, "TimeoutError: timed out"))
    n9b = rows_by_name(rows9b, "SSE 读取失败")
    check(bool(n9b) and "timed out" in n9b[0][2], "读失败单独报原因", n9b)

    print("[10] .env 的行尾注释：和 compose 同一条规则")
    check(cp._uncomment("FINDER_PASS=abc#def") == "FINDER_PASS=abc#def",
          "# 前面没有空格 → 是值的一部分")
    check(cp._uncomment("FINDER_PASS=abc  # 备注") == "FINDER_PASS=abc",
          "# 前面有空格 → 是注释")
    check(cp._uncomment("K='a # b'") == "K=a # b", "引号里的整段算值")
    check(cp._uncomment("没等号的一行") == "没等号的一行", "没有等号原样返回")

    print("[11] env_file 读真 .env：注释行/export/行尾注释")
    tmp = tempfile.mkdtemp(prefix="cp_env_")
    try:
        with open(os.path.join(tmp, ".env"), "w", encoding="utf-8") as fh:
            fh.write("# 注释行\n"
                     "FINDER_USER=admin\n"
                     "export FINDER_PASS=pa#ss\n"
                     "JELLYFIN_URL=https://jellyfin.example.com   # 公网地址\n")
        old_root = cp.ROOT
        cp.ROOT = tmp
        try:
            env = cp.env_file()
        finally:
            cp.ROOT = old_root
        check(env.get("FINDER_USER") == "admin", "普通行", env.get("FINDER_USER"))
        check(env.get("FINDER_PASS") == "pa#ss", "剥掉 export、保住密码里的 #",
              env.get("FINDER_PASS"))
        check(env.get("JELLYFIN_URL") == "https://jellyfin.example.com",
              "行尾注释没进值", env.get("JELLYFIN_URL"))
    finally:
        for n in os.listdir(tmp):
            os.remove(os.path.join(tmp, n))
        os.rmdir(tmp)

    print("[12] 静态：不许再出现裸的 OPENER.open、播放页检查必须在源码里")
    src = open(os.path.join(TOOLS, "check_public.py"), encoding="utf-8").read()
    check("except (urllib.error.URLError, OSError, http.client.HTTPException)" in src,
          "req() 兜住了连不上")
    check('/play/" + ph + "/0' in src, "播放页检查在源码里")
    check("if st == 0:" in src, "连不上短路在 main 里")


main()

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
