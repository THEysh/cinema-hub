#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地 .torrent 上传回归测试 —— 手里有种子文件也能走 finder 下载。

用户需求（m05407）：「如果我有一个种子文件，能不能通过 finder 下载，我指的是
一个种子文件 .torrent」。

设计取舍（都在 server.py 注释里）：
  · 前端把 .torrent 字节 base64 编进 JSON（`torrent_b64`），后端解出来**原样
    上传**给 qB —— 不让 qB 按 URL 去抓，因为本机文件根本没有 URL；
  · 必须先验像不像种子（bencode 字典 + 有 info 段），否则一个随手选错的 jpg
    会被 qB 静默吞掉，用户只看到「点了没反应」；
  · 顺手把 info 段算成 info_hash 传给 qB，入队确认从「数量比对」升级成精确
    匹配（同名种子重复添加才判得准）；
  · 分类（cat_key）仍然决定落哪个下载目录 —— 入库器只按目录入库，省掉这步
    文件会落在 other 里，Jellyfin 里看起来「下好了却没入库」。

跑法：python tools/tests/test_torrent_upload.py
"""

import base64
import hashlib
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
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_torup_"))
os.environ["QB_URL"] = "http://127.0.0.1:1"
os.environ["PROWLARR_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["TMDB_API_KEY"] = ""
os.environ["FINDER_WARM"] = "0"
os.environ["FINDER_USER"] = "admin"
os.environ["FINDER_PASS"] = "correct-horse-battery-9"

import server                                                  # noqa: E402

FAILED = []
HTML = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


# ------------------------------------------------------------------ 造一个种子
def benc(v):
    if isinstance(v, int):
        return b"i%de" % v
    if isinstance(v, str):
        v = v.encode()
    if isinstance(v, bytes):
        return b"%d:%s" % (len(v), v)
    if isinstance(v, list):
        return b"l" + b"".join(benc(x) for x in v) + b"e"
    if isinstance(v, dict):
        out = b"d"
        for k in sorted(v):
            out += benc(k) + benc(v[k])
        return out + b"e"
    raise TypeError(type(v))


INFO = {
    "name": "Some.Show.S01E01.1080p.mkv",
    "piece length": 262144,
    "pieces": b"\x00" * 20,
    "length": 1234567,
}
TOR = benc({
    "announce": "https://tracker.example.org/announce",
    "comment": "test",
    "created by": "finder-tests",
    "info": INFO,
    "url-list": ["https://example.org/a.jpg"],
})
TOR_INFO_HASH = hashlib.sha1(benc(INFO)).hexdigest()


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
        with op.open(r, timeout=15) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


class FakeQB:
    """只记调用，不碰真 qB。"""

    def __init__(self):
        self.calls = []

    def add_file(self, raw, filename, cat_key="other", paused=False,
                 info_hash="", disk_id=None):
        self.calls.append({"kind": "file", "raw": raw, "filename": filename,
                           "cat_key": cat_key, "info_hash": info_hash})
        return True

    def add(self, url, cat_key="other", paused=False, disk_id=None):
        self.calls.append({"kind": "url", "url": url, "cat_key": cat_key})
        return True


def test_bencode_helpers():
    print("[1] bencode 定位与 info_hash")
    s = server
    check(s._bencode_skip(b"i42e", 0) == 4, "整数 i42e 跳过 4 字节")
    check(s._bencode_skip(b"4:spam", 0) == 6, "字符串 4:spam 跳过 6 字节")
    check(s._bencode_skip(b"l4:spami1ee", 0) == 11, "列表嵌套跳过 11 字节")
    check(s._bencode_skip(b"d3:fooi1e3:bari2ee", 0) == 18, "字典跳过 18 字节")
    badd = [b"", b"i", b"i42", b"4", b"4:", b"5:ab", b"x", b"d3:foo", b"d"]
    check(all(s._bencode_skip(v, 0) == -1 for v in badd),
          "九种残缺输入一律返回 -1（不抛异常）")
    check(s._bencode_skip(b"le", 0) == 2, "空列表 le 是合法 bencode（跳过 2 字节）")
    check(s.torrent_info_hash(TOR) == TOR_INFO_HASH,
          "info_hash = sha1(bencoded info)，与独立计算一致")
    check(s.torrent_info_hash(b"d4:name3:abce") == "", "没有 info 段 → 空串")
    check(s.torrent_name(TOR) == "Some.Show.S01E01.1080p.mkv", "读出 info.name")
    check(s.torrent_name(b"d4:info" + benc({"length": 1}) + b"e") == "",
          "info 里没 name → 空串（不崩）")


def test_check():
    print("[2] 像不像种子")
    ok, info = server.torrent_check(TOR)
    check(ok and info == TOR_INFO_HASH, "正常种子 → (True, info_hash)")
    cases = [
        (b"", "文件是空的"),
        (b"\xff\xd8\xff\xe0" + b"x" * 100, "这不是种子文件（.torrent 必须以 d 开头）"),
        (b"d4:name3:abce", "这不是种子文件（找不到 info 段）"),
        (b"d" + b"x" * (server.TOR_MAX + 10), "种子文件太大（上限 4 MB）"),
    ]
    for raw, want in cases:
        ok2, msg = server.torrent_check(raw)
        check((not ok2) and msg == want, "拒收：%s" % want)
    big = benc({"info": {"name": "x" * 64, "pieces": b"\x00" * 20,
                         "piece length": 262144, "length": 1}})
    check(server.torrent_check(big * 100000)[0] is False,
          "超过 4 MB 的组合也被拦（不是靠长度猜）")


def test_add_http():
    print("[3] POST /api/add 带 torrent_b64")
    srv = Srv()
    fake = FakeQB()
    real = server.QB_CLIENT
    server.QB_CLIENT = fake
    try:
        st, body, _ = req(srv.url("/login"), "POST",
                          urllib.parse.urlencode({"user": "admin",
                                                  "pass": "correct-horse-battery-9"}).encode(),
                          {"Content-Type": "application/x-www-form-urlencoded"})
        cookie = ""
        for k, v in _.items():
            if k.lower() == "set-cookie" and v.startswith("mpj_token="):
                cookie = v.split(";")[0]
        check(st == 302 and cookie, "登录拿到 Cookie")
        H = {"Content-Type": "application/json", "Cookie": cookie}

        payload = {"torrent_b64": base64.b64encode(TOR).decode(),
                   "filename": "my-movie.torrent", "cat_key": "movies"}
        st, body, _ = req(srv.url("/api/add"), "POST",
                          json.dumps(payload).encode(), H)
        d = json.loads(body)
        check(st == 200 and d.get("ok") is True, "200 且 ok=True（%s）" % st)
        call = fake.calls[-1] if fake.calls else {}
        check(call.get("kind") == "file", "走的是 add_file（字节直传 qB）")
        check(call.get("raw") == TOR, "上传的字节与文件逐字节一致")
        check(call.get("info_hash") == TOR_INFO_HASH,
              "info_hash 一起传给 qB（精确确认入队）")
        check(str(call.get("filename", "")).endswith(".torrent"),
              "文件名带 .torrent（qB 按后缀认类型）")
        check(str(call.get("cat_key", "")).startswith("movie"),
              "分类被翻译成下载目录（%r）" % call.get("cat_key"))

        # 没给 filename 时用种子里的名字，且不会丢 .torrent 后缀
        fake.calls.clear()
        st, body, _ = req(srv.url("/api/add"), "POST",
                          json.dumps({"torrent_b64": base64.b64encode(TOR).decode(),
                                      "cat_key": "movies"}).encode(), H)
        call = fake.calls[-1] if fake.calls else {}
        check(st == 200 and call.get("filename") == "Some.Show.S01E01.1080p.mkv.torrent",
              "缺 filename → 用 info.name + .torrent（%r）" % call.get("filename"))

        # 真·坏输入
        fake.calls.clear()
        bad = [
            ({"torrent_b64": "@@not-base64@@"}, "种子内容不是合法的 base64"),
            ({"torrent_b64": base64.b64encode(b"hello").decode()},
             "这不是种子文件（.torrent 必须以 d 开头）"),
            ({}, "缺少链接"),
        ]
        for p, want in bad:
            st, body, _ = req(srv.url("/api/add"), "POST",
                              json.dumps(p).encode(), H)
            d = json.loads(body)
            check(st == 400 and d.get("error") == want,
                  "400 %s（实得 %s %r）" % (want, st, d.get("error")))
        check(not fake.calls, "坏输入一个都没送到 qB")

        # 老路（磁力 / 直链）不受影响
        fake.calls.clear()
        st, body, _ = req(srv.url("/api/add"), "POST",
                          json.dumps({"url": "magnet:?xt=urn:btih:" + "a" * 40,
                                      "cat_key": "movies"}).encode(), H)
        d = json.loads(body)
        check(st == 200 and d.get("ok") is True and fake.calls
              and fake.calls[-1].get("kind") == "url",
              "磁力链接仍走 QB_CLIENT.add（没被上传分支吃掉）")
    finally:
        server.QB_CLIENT = real
        srv.srv.shutdown()


def test_html():
    print("[4] 前端入口")
    head = HTML.split('id="searchHead"', 1)
    searchbar = head[1].split('id="chips"', 1)[0] if len(head) > 1 else ""
    check("uptor" not in searchbar, "搜索栏里不再放「种子文件」按钮（挪到手动下载卡）")
    manual = HTML.split("<h2>手动下载</h2>", 1)
    card = manual[1].split("</section>", 1)[0] if len(manual) > 1 else ""
    check(bool(card), "有「手动下载」卡片")
    check('id="uptor"' in card, "卡片里有「选种子文件」按钮")
    check('id="upfile"' in card and 'accept=".torrent' in card,
          "隐藏的 file input 只收 .torrent，且与按钮在一起")
    check('id="mag"' in card and 'id="addmag"' in card and 'id="magcat"' in card,
          "磁力输入、下载按钮、落点分类同在一张卡（两路共用）")
    check("torrent_b64" in HTML, "前端把字节以 torrent_b64 提交")
    check("b64Of(" in HTML and "0x8000" in HTML,
          "base64 分块编码（长种子不会把 apply 撑爆）")
    check("UP_MAX = 4 << 20" in HTML, "前端也拦 4 MB（与后端 TOR_MAX 对齐）")
    check("cat_key: catKey" in HTML and "$('#magcat').value" in HTML,
          "上传那一路用的是卡片里的落点分类（不再弹第二个弹窗）")
    check("或者粘贴上面的磁力链接" in HTML, "没选文件时给一行提示（不占空白）")
    check("e.target.value = ''" in HTML, "选完清空，同一个文件能再选一次")
    check("$('#mag').addEventListener('input'" in HTML and "#upclear" in HTML,
          "磁力/种子两条入口互斥，暂存的文件可以点 ✕ 取消")


def main():
    test_bencode_helpers()
    test_check()
    test_add_http()
    test_html()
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
