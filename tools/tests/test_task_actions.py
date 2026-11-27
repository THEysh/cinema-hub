#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载任务操作回归：优先 / 重下 / 暂停恢复，以及面板截断时的提示。

背景（2026-11-17 用户问）：「为什么 0077 这么慢？我怎么选择指定的种子开始下载？」
慢是内容原因（那个包全网只剩 3 个做种，我们只连上 1 个，25~37 KB/s）。但
「选哪个先下」是产品问题，当时的界面只有「暂停 / 继续」，做不到：

  1. **插队**：qB 队列按加入时间排，手动挑的片子常排在几十个后面等；
  2. **重下**：整盘丢过之后 qB 全是 missingFiles，点「继续」不会重下
     （它以为文件在、只是没连上），必须先 recheck 让进度归零；
  3. **看不见的部分**：面板只列前 30 条，用户以为「qB 里就这些」。

本文件锁住这三条：`top` = topPrio + setForceStart + start，`redownload` =
recheck + start，`/api/jobs` 回 `total` 让面板能说「还有 N 个没列出来」。

跑法：python tools/tests/test_task_actions.py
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
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_task_"))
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
H1, H2 = "a" * 40, "b" * 40


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


class FakeQB:
    """记录调用；jobs() 用来验 /api/jobs 的 total。"""

    def __init__(self, jobs=None):
        self.calls = []
        self._jobs = jobs if jobs is not None else []

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        return ""

    def resume(self, hashes):
        self.calls.append(("resume", {"hashes": hashes}))
        return True

    def pause(self, hashes):
        self.calls.append(("pause", {"hashes": hashes}))
        return True

    def jobs(self):
        return self._jobs

    def torrent_index(self):
        return {}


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


def login(srv):
    st, _, hd = req(srv.url("/login"), "POST",
                    urllib.parse.urlencode({"user": "admin",
                                            "pass": "correct-horse-battery-9"}).encode(),
                    {"Content-Type": "application/x-www-form-urlencoded"})
    ck = ""
    for k, v in hd.items():
        if k.lower() == "set-cookie" and v.startswith("mpj_token="):
            ck = v.split(";")[0]
    return st, ck


def post_task(srv, ck, payload):
    st, body, _ = req(srv.url("/api/task"), "POST", json.dumps(payload).encode(),
                      {"Content-Type": "application/json", "Cookie": ck})
    try:
        return st, json.loads(body)
    except ValueError:
        return st, {}


def test_top():
    print("[1] action=top：插队 + 强制开始")
    srv, fake = Srv(), FakeQB()
    real = server.QB_CLIENT
    server.QB_CLIENT = fake
    try:
        st, ck = login(srv)
        check(st == 302 and ck, "登录")
        st, d = post_task(srv, ck, {"action": "top", "hash": H1})
        paths = [c[0] for c in fake.calls]
        check(st == 200 and d.get("ok") is True, "200 且 ok=True")
        check("/api/v2/torrents/topPrio" in paths, "调了 topPrio（排到队首）")
        fs = [c for c in fake.calls if c[0].endswith("setForceStart")]
        check(bool(fs) and fs[0][1].get("value") == "true",
              "调了 setForceStart=true（不受同时下载 N 个限制）")
        check("resume" in paths or (("resume", H1) in fake.calls),
              "顺手 start（暂停中的也能点）")

        fake.calls.clear()
        st, d = post_task(srv, ck, {"action": "top", "hash": H1 + "|" + H2})
        joint = [c[1].get("hashes") for c in fake.calls if c[0].endswith("topPrio")]
        check(st == 200 and joint and joint[0] == H1 + "|" + H2,
              "多个 hash 用竖线拼（qB 只认这种格式）")

        fake.calls.clear()
        st, d = post_task(srv, ck, {"action": "top", "hash": "  "})
        check(st == 400 and not fake.calls, "空 hash → 400 且不碰 qB")
    finally:
        server.QB_CLIENT = real
        srv.srv.shutdown()


def test_redownload():
    print("[2] action=redownload：先校验再下")
    srv, fake = Srv(), FakeQB()
    real = server.QB_CLIENT
    server.QB_CLIENT = fake
    try:
        _, ck = login(srv)
        st, d = post_task(srv, ck, {"action": "redownload", "hash": H1})
        paths = [c[0] for c in fake.calls]
        check(st == 200 and d.get("ok") is True, "200 且 ok=True")
        check("/api/v2/torrents/recheck" in paths,
              "调了 recheck（进度归零，missingFiles 才会真重下）")
        check(any(c[0] == "resume" for c in fake.calls), "校验后 start")
        check("校验" in (d.get("message") or ""), "回一句人话（%r）" % d.get("message"))
        # 顺序：recheck 必须在 start 之前，否则 qB 先按旧进度判定「已完成」
        order = [i for i, c in enumerate(fake.calls)
                 if c[0] == "/api/v2/torrents/recheck" or c[0] == "resume"]
        check(order == sorted(order) and len(order) == 2, "recheck 在 start 之前")
    finally:
        server.QB_CLIENT = real
        srv.srv.shutdown()


def test_jobs_total():
    print("[3] /api/jobs 带 total（面板才知道被截断了）")
    many = [{"hash": "%040x" % i, "name": "pack %d" % i, "state": "downloading",
             "progress": 0.1, "size": 1024, "save_path": "/data/downloads/other",
             "content_path": "/data/downloads/other/pack"} for i in range(40)]
    srv, fake = Srv(), FakeQB(many)
    real = server.QB_CLIENT
    server.QB_CLIENT = fake
    server._JOBS_CACHE["data"] = None
    try:
        _, ck = login(srv)
        st, body, _ = req(srv.url("/api/jobs"), headers={"Cookie": ck})
        d = json.loads(body)
        check(st == 200 and d.get("total") == 40, "total=40（实得 %r）" % d.get("total"))
        check(len(d.get("jobs") or []) == 30, "jobs 只回 30 条（截断仍在）")
    finally:
        server.QB_CLIENT = real
        server._JOBS_CACHE["data"] = None
        srv.srv.shutdown()


def test_html():
    print("[4] 前端按钮与提示")
    check('data-act="top"' in HTML, "任务行有「⤒ 优先」")
    check('data-act="redownload"' in HTML, "任务行有「↻ 重下」")
    check("/missingfiles|error|missing/i.test(j.raw_state" in HTML,
          "「重下」只在 qB 说文件没了时才出现（别把正常任务点成全量校验）")
    check("act === 'top'" in HTML and "已插到队首并强制开始" in HTML,
          "操作后有明确提示")
    check('class="jfoot"' in HTML and "d.total > d.jobs.length" in HTML,
          "面板被截断时说明「还有多少个没列」")
    check(".tbtn.warn" in HTML, "「重下」用琥珀色区分于删除")


def main():
    test_top()
    test_redownload()
    test_jobs_total()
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
