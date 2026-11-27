#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「重下 / 换下载目录」回归 —— 常驻入口 + 挑种子 + 换落点。

起因（用户 m10952）：
  「我在刷流页面好像没有下面的这 2 个选择……重新校验并重下 —— 可以从种子里选择
   进行下载，并重新选择下载的目录，就和搜索 → 下载的路径一样」

两件事都要改成**常驻**，不能只挂在「qB 整包丢失」那一行上（那天没有整包丢失，
整块不渲染，用户就以为功能没做）。这份测试锁住：

  1. 种子下拉用的是**不筛**的全量清单 —— `/api/jobs` 会故意藏掉「已入库且在
     做种」的种子，而恰恰那些包才是用户最想换目录的；
  2. 换落点的顺序必须是 先 setCategory/setLocation、再 recheck —— recheck 会
     立刻按（新的）路径去找文件，反过来做等于白校验一遍；
  3. 不认识的分类要 400 且一次都不打 qB。

★ 2026-11-18 用户要求删掉卡片底部那行「随便挑一个种子重下」（清单已经是它想
  做的事，多一行反而乱），前端只剩 A 组行内的「重新校验重下」。接口与顺序
  照旧保留：`POST /api/task {action:"redownload", hash, cat_key?}` 仍然能换落点。

跑法：python tools/tests/test_torrent_picker.py
"""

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
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_tpick_"))
os.environ["QB_URL"] = "http://127.0.0.1:1"
os.environ["PROWLARR_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["TMDB_API_KEY"] = ""
os.environ["FINDER_WARM"] = "0"
os.environ["FINDER_USER"] = "admin"
os.environ["FINDER_PASS"] = "correct-horse-battery-9"

import organizer as o                                          # noqa: E402
import server                                                  # noqa: E402

FAILED = []
H = "5abffd7098f7585784a85fcdca3559c53d3c8c17"
H2 = "c" * 40


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


class Patch(object):
    def __init__(self, pairs):
        self.pairs = pairs
        self.old = []

    def __enter__(self):
        for mod, name, val in self.pairs:
            self.old.append((mod, name, getattr(mod, name, None)))
            setattr(mod, name, val)
        return self

    def __exit__(self, *a):
        for mod, name, val in reversed(self.old):
            setattr(mod, name, val)
        return False


class FakeQB(object):
    """只记录调用，不联网。"""

    def __init__(self, jobs=None):
        self.calls = []
        self.jobs_rows = list(jobs or [])
        self.jobs_calls = 0

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        if path.startswith("/api/v2/torrents/files?"):
            return "[]"
        if path.startswith("/api/v2/torrents/info"):
            return json.dumps(self.jobs_rows)
        return ""

    def jobs(self):
        self.jobs_calls += 1
        return list(self.jobs_rows)

    def resume(self, hashes):
        self.calls.append(("/api/v2/torrents/start", {"hashes": hashes}))
        return True

    def ensure_category(self, cat, disk_id=None):
        self.calls.append(("/ensure_category", {"cat": cat, "disk": disk_id}))
        return True

    def add(self, *a, **k):        # 不该被调到
        raise AssertionError("这条路径不该加新种子")


# ---------------------------------------------------------------- [1] 全量清单
def test_payload():
    print("[1] torrents_payload：不筛、按名字排序、3 秒缓存")
    rows = [
        {"hash": H2, "name": "zebra 包", "state": "做种中", "raw_state": "stalledUP",
         "progress": 1.0, "size": 100, "save_path": "/data/downloads/movies",
         "cat_key": "movies", "source": "finder"},
        {"hash": H, "name": "Alpha 包", "state": "下载中", "raw_state": "downloading",
         "progress": 0.4, "size": 200, "save_path": "/data/downloads/tv/日番",
         "cat_key": "tv/日番", "source": "external"},
    ]
    fake = FakeQB(rows)
    with Patch([(server, "QB_CLIENT", fake)]):
        server._TOR_LIST.update({"at": 0.0, "data": None})
        got = server.torrents_payload()
        check([x["name"] for x in got] == ["Alpha 包", "zebra 包"], "按名字升序")
        check(len(got) == 2, "两个种子都在（不筛任何状态）")
        first = got[0]
        check(set(first) >= {"hash", "name", "state", "raw_state", "progress",
                             "size", "save_path", "cat_key", "source"},
              "字段齐全（前端下拉要用）")
        # 缓存：3 秒内不再问 qB
        n1 = fake.jobs_calls
        server.torrents_payload()
        check(fake.jobs_calls == n1, "3 秒内复用缓存，不再打 qB")
        # 过期后重新取
        server._TOR_LIST["at"] = 0.0
        server.torrents_payload()
        check(fake.jobs_calls == n1 + 1, "缓存过期后重新取")
        server._TOR_LIST.update({"at": 0.0, "data": None})


# --------------------------------------------------------- [2] 换落点的顺序
class Srv(object):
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
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def login(srv):
    body = urllib.parse.urlencode(
        {"user": os.environ["FINDER_USER"],
         "pass": os.environ["FINDER_PASS"]}).encode()
    st, _, hdr = None, None, None
    r = urllib.request.Request(srv.url("/login"), data=body, method="POST",
                               headers={"Content-Type":
                                        "application/x-www-form-urlencoded"})
    op = urllib.request.build_opener(NoRedirect())
    try:
        with op.open(r, timeout=20) as resp:
            hdr = resp.headers
    except urllib.error.HTTPError as exc:
        hdr = exc.headers
    cookie = (hdr.get("Set-Cookie") or "").split(";")[0]
    return {"Cookie": cookie, "Content-Type": "application/json"}


def test_task():
    print("[2] /api/task redownload：换落点 → 再校验 → 再启动")
    fake = FakeQB([])
    srv = Srv()
    with Patch([(server, "QB_CLIENT", fake),
                (server, "cat_keys", lambda: ["movies", "tv", "tv/日番"]),
                (o, "pick_disk", lambda kind, *a: {"id": "d1"}),
                (o, "disk_dl_root", lambda disk_id: "/data/downloads")]):
        Hd = login(srv)
        st, body = req(srv.url("/api/task"), "POST",
                       json.dumps({"action": "redownload", "hash": H,
                                   "cat_key": "tv/日番"}).encode(), Hd)
        d = json.loads(body)
        check(st == 200 and d.get("ok") is True, "带落点：200 ok（%s）" % st)
        paths = [c[0] for c in fake.calls]
        want = ["/api/v2/torrents/setCategory", "/api/v2/torrents/setLocation",
                "/api/v2/torrents/recheck", "/api/v2/torrents/start"]
        check([p for p in paths if p in want] == want,
              "顺序固定：先改分类/位置，再 recheck，最后启动（实得 %r）"
              % [p for p in paths if p in want])
        loc = [c[1].get("location") for c in fake.calls
               if c[0].endswith("/setLocation")]
        check(loc == ["/data/downloads/tv/日番"],
              "落点 = 下载根 + 分类（实得 %r）" % (loc,))
        check(any(p == "/ensure_category" and f.get("cat") == "tv/日番"
                  for p, f in fake.calls), "落点分类先在 qB 里建好")
        check("落点改为" in (d.get("message") or ""), "回话里说清落到哪了")

        # 不认识的分类：400，且一次都不打 qB
        fake.calls.clear()
        st, body = req(srv.url("/api/task"), "POST",
                       json.dumps({"action": "redownload", "hash": H,
                                   "cat_key": "../etc"}).encode(), Hd)
        d = json.loads(body)
        check(st == 400 and "不认识的分类" in (d.get("error") or ""),
              "脏分类 400（%s %r）" % (st, d.get("error")))
        check(not fake.calls, "脏分类一次都没打 qB")

        # 不带落点：不碰分类/位置，仍然校验+启动
        fake.calls.clear()
        st, body = req(srv.url("/api/task"), "POST",
                       json.dumps({"action": "redownload", "hash": H}).encode(), Hd)
        paths = [c[0] for c in fake.calls]
        check(st == 200 and "/api/v2/torrents/setLocation" not in paths
              and "/api/v2/torrents/recheck" in paths, "不带落点：只校验+启动")

        # [3] GET /api/torrents 路由
        print("[3] GET /api/torrents：给下拉的清单")
        fake.jobs_rows = [{"hash": H, "name": "包A", "state": "做种中",
                           "raw_state": "stalledUP", "progress": 1.0, "size": 9,
                           "save_path": "/data/downloads/movies", "cat_key": "movies",
                           "source": "finder"}]
        server._TOR_LIST.update({"at": 0.0, "data": None})
        st, body = req(srv.url("/api/torrents"), "GET", None, Hd)
        d = json.loads(body)
        check(st == 200 and d.get("total") == 1 and d["items"][0]["name"] == "包A",
              "路由可用（%s total=%r）" % (st, d.get("total")))
        st, body = req(srv.url("/api/torrents"), "GET", None, {})   # 未登录
        check(st == 401, "未登录 401（实得 %s）" % st)
        server._TOR_LIST.update({"at": 0.0, "data": None})
    srv.srv.shutdown()


def main():
    test_payload()
    test_task()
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
