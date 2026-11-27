#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""加固回归：畸形输入 / 部署边界 / 错误语义。

这一批不是「功能」，都是**实测踩出来**的边角：

  1. `_atomic_json` 遇到孤立代理对（容器里非 UTF-8 文件名经 surrogateescape 还原）
     会抛 UnicodeEncodeError —— 一条烂文件名就能让整份状态落盘失败；
  2. `_safe_name` 不管 Windows 设备名（CON/NUL/COM1）、结尾的点、超长名字 ——
     媒体库在 Windows 盘上，片名撞上就永远建不出目录；
  3. `/api/adult/cover?rel=a%00b` 里 realpath 抛 ValueError，冲出 handler，
     客户端只看到「连接被重置」，日志一条不留；
  4. 客户端中途断开时 `_send()` 写 socket 抛异常，socketserver 打一整段堆栈；
  5. `Server:` 头和 501 兜底页都在泄露 Python 版本；HEAD 直接 501；
  6. `/jf` 拿请求头 Host 拼 302 Location（开放重定向）；
  7. `/api/search` 慢索引器能拖 30 秒以上、`/api/drama` 64 秒才回 500；
  8. streamer `/api/files?hash=../../.env` 回 500、畸形路径回首页 HTML。

跑法：python tools/tests/test_hardening.py
"""

import json
import io
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_hard_"))

import organizer as o                                          # noqa: E402
import server                                                  # noqa: E402

PASSED = []
FAILED = []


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


def req(url, method="GET", data=None, headers=None, timeout=10):
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    op = urllib.request.build_opener(NoRedirect())
    try:
        with op.open(r, timeout=timeout) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def main():
    # ---------------------------------------------------------------- organizer
    print("[1] _atomic_json 能写孤立代理对（容器里非 UTF-8 文件名）")
    tmp = os.path.join(tempfile.mkdtemp(prefix="mpj_json_"), "s.json")
    bad = {"k": "a\ud800b", "n": 1}
    ok = o._atomic_json(tmp, bad)
    check(ok is True, "写盘不抛异常、返回 True")
    with open(tmp, "r", encoding="utf-8") as fh:
        back = json.load(fh)
    check(back == bad, "读回来和原值一致", repr(back.get("k")))
    tmp2 = os.path.join(os.path.dirname(tmp), "s2.json")
    o._atomic_json(tmp2, {"t": "流浪地球", "n": 2})
    with open(tmp2, "rb") as fh:
        raw = fh.read()
    check(b"\xe6\xb5\x81" in raw, "正常中文仍按 UTF-8 原样写（不转义）")

    print("[2] _safe_name 在 Windows 上真的能建出来")
    check(o._safe_name("CON") == "CON_", "CON → CON_", o._safe_name("CON"))
    check(o._safe_name("nul.mkv").endswith("_"), "NUL.mkv 带扩展名也算设备名")
    check(o._safe_name("com1") == "com1_", "com1 不区分大小写")
    check(o._safe_name("Show.") == "Show", "结尾的点被去掉（否则与 Show 撞名）")
    check(o._safe_name("Show . ") == "Show", "结尾的空格+点一起去掉")
    check(o._safe_name("...") == "", "纯点串当空处理")
    check("\x00" not in o._safe_name("a\x00b"), "控制字符被清掉")
    check(o._safe_name("a:b*c?d") == "a b c d", "非法字符换成空格", o._safe_name("a:b*c?d"))
    long_name = "长" * 300
    check(len(o._safe_name(long_name).encode("utf-8")) <= 200, "超长名字按 UTF-8 字节截断")
    check(o._safe_name("流浪地球 2") == "流浪地球 2", "正常中文名不动")

    # ---------------------------------------------------------------- 服务端
    s = Srv()
    server.FINDER_USER = ""
    server.FINDER_PASS = ""
    try:
        print("[3] adult_cover_path 遇 NUL 不再冲出 handler")
        check(server.adult_cover_path("a\x00b") == "", "含 NUL 直接当没有封面")
        st, body, _ = req(s.url("/api/adult/cover?rel=a%00b"))
        check(st == 404, "接口回 404 而不是断连接", "HTTP %s" % st)

        print("[4] 不泄露解释器版本 / 非法方法")
        st, body, hdr = req(s.url("/api/ping"))
        check("Python" not in hdr.get("Server", ""), "Server 头不含 Python 版本",
              hdr.get("Server", ""))
        st, body, hdr = req(s.url("/api/ping"), method="PUT")
        check(st == 405, "PUT 回 405（不再是 501）", "HTTP %s" % st)
        check(b"Python" not in body and b"<html" not in body.lower(),
              "405 正文是纯文本、不含版本号")
        check("GET" in hdr.get("Allow", ""), "405 带 Allow 头", hdr.get("Allow", ""))
        st, body, hdr = req(s.url("/api/ping"), method="HEAD")
        check(st == 200 and body == b"", "HEAD 有响应且没有 body", "HTTP %s" % st)
        check(int(hdr.get("Content-Length") or 0) > 0, "HEAD 仍然给 Content-Length")

        print("[5] /jf 拼 Location 时不吃 Host 头里的脏字符")
        st, body, hdr = req(s.url("/jf"), headers={"Host": "evil.com"})
        loc = hdr.get("Location", "")
        check(st == 302, "回 302", "HTTP %s" % st)
        check(loc.startswith("http://evil.com:"), "普通主机名照旧（局域网要能用）", loc[:48])
        # ★ 真正要挡的是「能改写 URL 结构」的字符：@ 变 userinfo、/ 变路径、
        #   CRLF 变头注入。Host 头浏览器改不了，但反代/脚本会透传。
        for bad_host in ("evil.com@finder", "a/b", "a b", "-x", "a:1:2"):
            st, body, hdr = req(s.url("/jf"), headers={"Host": bad_host})
            loc = hdr.get("Location", "")
            check(loc.startswith("http://127.0.0.1:"),
                  "脏 Host %r 回落本机" % bad_host, loc[:48])
        st, body, hdr = req(s.url("/jf"), headers={"Host": "192.168.1.9:44881"})
        check(hdr.get("Location", "").startswith("http://192.168.1.9:"),
              "正常 Host 保留（局域网别被改坏）", hdr.get("Location", "")[:48])

        print("[6] /api/search 有硬预算，不会无限挂着")
        real_all = server.search_all
        real_dl = server.SEARCH_DEADLINE

        def slow_all(q):
            time.sleep(3)
            return [], [], None

        server.search_all = slow_all
        server.SEARCH_DEADLINE = 0.3
        t0 = time.time()
        st, body, _ = req(s.url("/api/search?q=test"))
        dt = time.time() - t0
        d = json.loads(body)
        check(st == 504, "超时回 504", "HTTP %s" % st)
        check(dt < 2.0, "0.3 秒预算内就回话", "%.2fs" % dt)
        check("流式" in (d.get("error") or "") or "stream" in json.dumps(d),
              "错误里指路到流式接口")
        server.search_all = real_all
        server.SEARCH_DEADLINE = real_dl

        print("[7] /api/drama 失败时给人话，不吐 urllib 原始错误")
        real_drama = server.search_dmhy_drama

        def boom(cat):
            raise urllib.error.URLError("[Errno 101] Network unreachable")

        server.search_dmhy_drama = boom
        st, body, _ = req(s.url("/api/drama?cat=6"))
        d = json.loads(body)
        check(st == 502, "上游失败回 502", "HTTP %s" % st)
        check("urlopen" not in body.decode("utf-8", "replace")
              and "Errno" not in body.decode("utf-8", "replace"),
              "不泄露 urllib 原始错误", d.get("error", "")[:40])
        server.search_dmhy_drama = real_drama

        print("[8] 客户端中途断开不留堆栈")
        st, body, _ = req(s.url("/api/ping"))
        # 裸 socket 发完请求立刻关连接：服务端写响应时应静默丢弃
        for _ in range(5):
            sk = socket.create_connection(("127.0.0.1", s.port), timeout=5)
            sk.sendall(b"GET /api/organized HTTP/1.1\r\nHost: x\r\n\r\n")
            sk.close()
        time.sleep(0.4)
        st, body, _ = req(s.url("/api/ping"))
        check(st == 200, "断开几条连接后服务照常", "HTTP %s" % st)

        print("[9] streamer 入口参数校验")
        try:
            import inspect
            import re as _re
            import streamer as st_mod
            pat = _re.compile(r"^[0-9a-fA-F]{40}$")
            check(not pat.match("../../.env"), "穿越串不算合法哈希")
            check(bool(pat.match("b" * 40)), "40 位十六进制通过")
            src = inspect.getsource(st_mod.H.file_list)
            check("LookupError" in src and "40" in src,
                  "file_list 先校验哈希、失败抛 LookupError（外层回 404，不是 500）")
        except Exception as exc:                                # noqa: BLE001
            check(False, "streamer 检查失败", repr(exc))

        print("[10] 状态文件读坏时从快照恢复（而不是安静地当空库）")
        import subprocess
        tmpd = tempfile.mkdtemp(prefix="mpj_restore_")
        with open(os.path.join(tmpd, "organized.json"), "w", encoding="utf-8") as fh:
            fh.write("{ 这不是 json，写盘时断电了")
        with open(os.path.join(tmpd, "organized.json.bak-20260101-000000"),
                  "w", encoding="utf-8") as fh:
            json.dump({"organized": {"abc123": {"target": "/media/a"}},
                       "jf_ts": 5, "ignored": []}, fh)
        env = dict(os.environ)
        env["STATE_DIR"] = tmpd
        code = ("import sys; sys.path.insert(0, %r); import organizer as o; "
                "o._load_state(); "
                "print('KEYS', sorted(o._state['organized']))" % TOOLS)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=env)
        out = (r.stdout or "") + (r.stderr or "")
        check("abc123" in out, "从最近快照读回了条目", out.strip().split("\n")[-1][:60])
        check("读不出来" in out, "日志里明确报主文件坏了")

        print("[11] HLS 分片请求不会因为名字猜错而挂 20 秒")
        import streamer as st2
        pl = ("#EXTM3U\n#EXTINF:6.0,\nseg00000.ts\n#EXTINF:6.0,\nseg00001.ts\n")
        check(st2.seg_verdict(pl, "seg00000.ts") == "ok", "playlist 里的段 → 等它落完")
        check(st2.seg_verdict(pl, "seg0.ts") == "gone", "少补零的段号 → 立刻 404")
        check(st2.seg_verdict(pl, "seg00005.ts") == "soon", "比最大段号大 → 等转码跟上")
        check(st2.seg_verdict(pl, "seg99999.ts") == "gone", "领先 50 段以上 → 404，不陪它等")
        check(st2.seg_verdict("", "seg00000.ts") == "soon", "还没吐 playlist → 等")
        check(st2.seg_verdict(pl, "segx.ts") == "gone", "非数字段名 → 404")

        print("[12] 状态文件「JSON 合法但形状不对」也能起来")
        tmpd2 = tempfile.mkdtemp(prefix="mpj_shape_")
        with open(os.path.join(tmpd2, "organized.json"), "w", encoding="utf-8") as fh:
            json.dump({"organized": [1, 2], "jf_ts": "abc", "ignored": "notalist"}, fh)
        env2 = dict(os.environ)
        env2["STATE_DIR"] = tmpd2
        code2 = ("import sys; sys.path.insert(0, %r); import organizer as o; "
                 "o._load_state(); "
                 "print('TYPES', type(o._state['organized']).__name__, "
                 "type(o._SNAP['organized']).__name__, o._state['jf_ts'])" % TOOLS)
        r2 = subprocess.run([sys.executable, "-c", code2], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", env=env2)
        out2 = (r2.stdout or "") + (r2.stderr or "")
        check(r2.returncode == 0, "进程正常结束", "rc=%s" % r2.returncode)
        check("TYPES dict dict 0" in out2, "非法字段被当成空处理", out2.strip().split("\n")[-1][:50])

        print("[13] 移动弹窗的子目录 / 文件名清洗（NTFS 约束）")
        root = os.path.abspath(os.path.join(os.getcwd(), "media_root_probe"))
        check(o._safe_subdir("Season 01", root)[0] == "Season 01", "正常子目录放行")
        check(o._safe_subdir("剧名/Season 01", root)[0] == "剧名/Season 01", "中文+嵌套放行")
        check(o._safe_subdir("", root) == ("", None), "空串 = 放库根")
        check(o._safe_subdir("a/./b", root)[0] == "a/b", "多余的 ./ 被吃掉")
        check(o._safe_subdir("../x", root)[0] == "", "../ 被挡")
        check(o._safe_subdir("a/../../b", root)[0] == "", "中段 ../ 被挡")
        check("冒号" in o._safe_subdir("a:b", root)[1], "冒号被挡（NTFS 数据流）")
        check("保留设备名" in o._safe_subdir("CON", root)[1], "CON 被挡")
        check("结尾" in o._safe_subdir("a. ", root)[1], "结尾空格被挡")
        check(o._safe_filename("剧名 S01E01", "x.mkv")[0] == "剧名 S01E01.mkv", "只给主体自动补扩展名")
        check(o._safe_filename("CON.mkv", "x.mkv")[0] == "", "CON.mkv 被挡")
        check(o._safe_filename("a\x00.mkv", "x.mkv")[0] == "", "NUL 字节被挡")
        check(o._safe_filename("a.mkv:ads", "x.mkv")[0] == "", "ADS 冒号被挡")
        check("扩展名不能改" in o._safe_filename("a.mp4", "x.mkv")[1], "换格式被挡")
        check(o._safe_filename("", "old/x.mkv")[0] == "x.mkv", "空名回落原文件名")

        print("[14] 散装文件只有「本身是媒体」才入库")
        check(o._media_file_name("飞驰人生2.2024.2160p.mkv") is True, "mkv 该入库")
        check(o._media_file_name("a.MP4") is True, "扩展名大小写不敏感")
        check(o._media_file_name("剧名.chs.srt") is False, "字幕不该单独成条")
        check(o._media_file_name("movie.nfo") is False, "nfo 不该单独成条")
        check(o._media_file_name("poster.jpg") is False, "海报不该单独成条")
        check(o._media_file_name("无扩展名") is False, "无扩展名不入库")

        print("[15] 500 兜底把连接类异常翻成人话 + 503")
        import urllib.error as _ue
        code1, msg1 = server._human_err(_ue.URLError("refused"))
        check(code1 == 503 and "连不上" in msg1, "URLError → 503 人话", msg1)
        code2, msg2 = server._human_err(ConnectionResetError("reset"))
        check(code2 == 503, "连接被重置 → 503")
        code3, msg3 = server._human_err(RuntimeError("未配置馒头 API 密钥"))
        check(code3 == 503 and "未配置馒头" in msg3, "未配置类 → 503 原话")
        code4, msg4 = server._human_err(KeyError("weird"))
        check(code4 == 500 and "KeyError" in msg4, "其它仍 500 + 类型")

        print("[16] 空闲连接会被自己断掉（slowloris）")
        check(server.Handler.timeout <= 30, "单连接超时 ≤ 30 秒", str(server.Handler.timeout))
        check(server.Handler.protocol_version == "HTTP/1.0", "明确 HTTP/1.0")
        # 真起一个 REQ_TIMEOUT=2 的实例，连上不发字节，看它会不会被踢
        code16 = r"""
import os, socket, sys, threading, time
os.environ["REQ_TIMEOUT"] = "2"
sys.path.insert(0, %r)
import server
from http.server import ThreadingHTTPServer
srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
srv.daemon_threads = True
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
s = socket.create_connection(("127.0.0.1", port), timeout=10)
t0 = time.time()
try:
    data = s.recv(1)
    print("KICKED", round(time.time() - t0, 1), data == b"")
except Exception as e:
    print("KICKED", round(time.time() - t0, 1), type(e).__name__)
""" % (TOOLS,)
        env16 = dict(os.environ)
        env16["STATE_DIR"] = tempfile.mkdtemp(prefix="mpj_idle_")
        r16 = subprocess.run([sys.executable, "-c", code16], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", env=env16,
                             timeout=40)
        out16 = (r16.stdout or "").strip()
        check("KICKED" in out16 and "False" not in out16, "空连接被服务端关闭", out16[:60])
    finally:
        s.srv.shutdown()

    print("[17] 前端不为「非 JSON 响应」送命（点了没反应那一类）")
    web_api = io.open(os.path.join(os.path.dirname(TOOLS), "web", "src", "lib", "api.ts"),
                      encoding="utf-8").read()
    check("res.headers.get('content-type')" in web_api and "application/json" in web_api,
          "apiFetch 按 Content-Type 安全解析 JSON/文本，不会因 HTML 502 炸掉")
    check("res.status === 401" in web_api and "/login" in web_api,
          "401 统一跳登录页")
    # 「补齐」不是整包重下（那会一口气拉一百多 GB），而是只把当初被「跳过未下载」
    # (priority=0) 的文件改回可下载再走低负载校验队列 —— 这句话现在写在
    # tools/resource_sync.py 的 `if op == "fill":` 分支里（2026-11-26 资源账本重构）。
    rsync = io.open(os.path.join(TOOLS, "resource_sync.py"), encoding="utf-8").read()
    check("补齐不是整包重下" in rsync and "跳过未下载" in rsync,
          "「补齐」的说明写清它只补跳过的文件、不是整包重下")

    print("[18] TMDB id 不是数字时回 400，而不是白跑一次外呼再报「TMDB 挂了」")
    import organizer
    _oldkey = organizer.TMDB_API_KEY
    organizer.TMDB_API_KEY = "dummy-for-test"
    try:
        r1 = organizer.tmdb_detail("abc")
        check(r1.get("bad") is True and "数字" in r1.get("error", ""),
              "detail 直接判客户端错误", str(r1)[:60])
        r2 = organizer.tmdb_season("abc", 1)
        check(r2.get("bad") is True and "数字" in r2.get("error", ""),
              "season 直接判客户端错误", str(r2)[:60])
        # 正常 id 不能被误拦：把外呼换掉，这条断言必须离线
        _oldget = organizer._tmdb_get_json
        organizer._tmdb_get_json = lambda *a, **k: (
            {"id": 119569, "title": "测试片", "original_title": "T",
             "release_date": "2012-01-01"}, None)
        try:
            organizer._tmdb_detail_cache.clear()
            r3 = organizer.tmdb_detail("119569", "movie")
            check(not r3.get("bad") and r3.get("detail", {}).get("title") == "测试片",
                  "正常数字 id 不会被误拦", str(r3)[:60])
        finally:
            organizer._tmdb_get_json = _oldget
            organizer._tmdb_detail_cache.clear()
    finally:
        organizer.TMDB_API_KEY = _oldkey
    check('if data.get("bad"):' in io.open(os.path.join(TOOLS, "server.py"),
                                            encoding="utf-8").read(),
          "server 把 bad 映射成 400")

    print("[19] 文本响应会 gzip（整页 450 KB 是「登录等一分钟」的主因）")
    s2 = Srv()
    try:
        st1, plain, h1 = req(s2.url("/"), headers={"Cookie": ""})
        st2, gz, h2 = req(s2.url("/"), headers={"Accept-Encoding": "gzip"})
        check("Content-Encoding" not in h1, "不声明 gzip 时发原文")
        check(h2.get("Content-Encoding") == "gzip", "声明 gzip 时压缩",
              h2.get("Content-Encoding", ""))
        check("Accept-Encoding" in (h2.get("Vary") or ""), "带 Vary: Accept-Encoding")
        check(len(gz) < len(plain) // 2, "整页至少压掉一半",
              "%d → %d" % (len(plain), len(gz)))
        import gzip as _gz
        check(_gz.decompress(gz) == plain, "解压后与原文逐字节一致")
        st3, small, h3 = req(s2.url("/api/ping"), headers={"Accept-Encoding": "gzip"})
        check(st3 == 200 and "Content-Encoding" not in h3,
              "小响应不值得压（< GZIP_MIN 就不压）")
        check(server.GZIP_MIN >= 512, "阈值可配、默认不压小包")
        src = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
        check("[auth] 登录" in src, "登录会记一条耗时日志（下次排查不用猜）")

        print("[20] 每条响应都明写 Connection: close（别让代理去猜 EOF）")
        st, body, h = req(s2.url("/api/ping"), headers={"Cookie": ""})
        check((h.get("Connection") or "").lower() == "close",
              "_send 的响应带 Connection: close", h.get("Connection"))
        st2, body2, h2b = req(s2.url("/"), headers={"Accept-Encoding": "gzip"})
        check((h2b.get("Connection") or "").lower() == "close",
              "压缩过的响应同样明写", h2b.get("Connection"))
        check(src.count('self.send_header("Connection", "close")') >= 3,
              "错误页与反代路径也一并明写（共 %d 处）"
              % src.count('self.send_header("Connection", "close")'))
    finally:
        s2.srv.shutdown()

    print("\n通过 %d / 共 %d" % (len(PASSED), len(PASSED) + len(FAILED)))
    if FAILED:
        print("失败：")
        for m in FAILED:
            print("  ✗ " + m)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
