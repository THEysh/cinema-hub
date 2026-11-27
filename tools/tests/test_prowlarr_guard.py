# -*- coding: utf-8 -*-
"""Prowlarr 代理守卫（长期测试第 9 轮）。

它守着「代理在不在 → 23 个索引器开/关」这条线。判错的方向有两个，代价都很贵：
  · 该关没关：一次搜索 23 个站全失败，DisabledTill 被推到 4.5~22.5 小时；
  · 该开没开：finder 搜索只剩馒头一个源，用户看到的就是「Prowlarr 坏了」。

这个文件钉住：
  [1] probe_proxy：端口没监听 -> 立刻 DOWN（不浪费 8 秒超时）；
  [2] probe_proxy：端口开着但请求失败 -> DOWN（**不能**因为 TCP 通就判 UP）；
  [3] probe_proxy：拿到任何 HTTP 响应（含 4xx）-> UP（通道是通的，是站拒了）；
  [4] site_reachable：取不到站点地址 -> True（未知，别动它）；4xx -> False；
  [5] _load_state 形状坏掉时一律当空清单（这个函数以前能让整个助手起不来）；
  [6] _pause_sites 必须**合并**而不是覆盖暂停清单（2026-11-05 全站丢掉的原因）；
  [7] _resume_sites：400 摘掉、超时留着重试、站已删摘掉、已被用户启用的也摘掉；
  [8] _rescan_down：DOWN 期间复扫，只有 probe_proxy 说 OK 才翻 UP（只判 TCP 会误翻）。

跑法：python tools/tests/test_prowlarr_guard.py
"""

import http.server
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_plguard_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "PROWLARR_URL": "http://127.0.0.1:1",
    "PROWLARR_API_KEY": "test-key",
    "PROWLARR_GUARD_SEC": "15",
    "PROWLARR_PROBE_TIMEOUT": "2",
    "PROWLARR_SITE_TIMEOUT": "2",
    "PROWLARR_DEFS_DIR": os.path.join(BASE, "defs"),
})
os.makedirs(os.path.join(BASE, "state"), exist_ok=True)
os.makedirs(os.environ["PROWLARR_DEFS_DIR"], exist_ok=True)

import prowlarr_guard as g  # noqa: E402

OK, BAD = [], []


def check(cond, msg, extra=""):
    (OK if cond else BAD).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


class Fake(object):
    """临时改模块里的某个属性（monkeypatch）。"""

    def __init__(self, **kv):
        self.kv, self.old = kv, {}

    def __enter__(self):
        for k, v in self.kv.items():
            self.old[k] = getattr(g, k)
            setattr(g, k, v)
        return self

    def __exit__(self, *a):
        for k, v in self.old.items():
            setattr(g, k, v)
        return False


class Server(object):
    """一个假代理：mode=drop 直接断开，mode=403 回 403，mode=ok 回 200。"""

    def __init__(self, mode):
        self.mode, self.port, self.srv = mode, 0, None

    def __enter__(self):
        mode = self.mode

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                if mode == "drop":
                    try:
                        self.wfile.flush()
                    except OSError:
                        pass
                    self.close_connection = True
                    return
                code = 403 if mode == "403" else 200
                body = b"x"
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()
        return False


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def case_probe_closed():
    print("\n[1] 端口没监听 -> DOWN")
    with Fake(_proxy_target=lambda: ("127.0.0.1", free_port())):
        t0 = __import__("time").time()
        ok, detail = g.probe_proxy()
        dt = __import__("time").time() - t0
    check(ok is False, "判 DOWN", detail)
    check("端口未监听" in detail, "说明是端口没监听", detail)
    check(dt < 3.5, "没等到 HTTP 超时（实测 %.2fs，阈值 3.5）" % dt, dt)


def case_probe_tcp_only():
    print("\n[2] 端口开着、请求全失败 -> DOWN（不能因为 TCP 通就判 UP）")
    with Server("drop") as s, Fake(_proxy_target=lambda: ("127.0.0.1", s.port),
                                   PROBE_URL="http://example.invalid/"):
        ok, detail = g.probe_proxy()
    check(ok is False, "仍然判 DOWN", detail)
    check("请求失败" in detail or "节点" in detail, "说明是节点不通", detail)


def case_probe_http_error():
    print("\n[3] 拿到 HTTP 响应（403）-> UP")
    with Server("403") as s, Fake(_proxy_target=lambda: ("127.0.0.1", s.port),
                                  PROBE_URL="http://example.invalid/"):
        ok, detail = g.probe_proxy()
    check(ok is True, "有 HTTP 响应就说明通道通", detail)


def case_site_reachable():
    print("\n[4] site_reachable 的判据")
    check(g.site_reachable("") is True, "取不到地址 -> True（未知，别动它）")

    class R(object):
        def __init__(self, exc):
            self.exc = exc

        def open(self, *a, **kw):
            raise self.exc

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    with Fake(_PLAIN_NR=R(urllib.error.HTTPError("u", 451, "x", None, None))):
        check(g.site_reachable("http://x/") is False, "451（地区限制）-> False")
    with Fake(_PLAIN_NR=R(urllib.error.HTTPError("u", 200, "x", None, None))):
        check(g.site_reachable("http://x/") is True, "2xx -> True")
    with Fake(_PLAIN_NR=R(urllib.error.URLError("boom"))):
        check(g.site_reachable("http://x/") is False, "连不上 -> False")


def case_load_state():
    print("\n[5] _load_state 形状校验")
    path = g.STATE_FILE

    def write(txt):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(txt)

    write("[1,2,3]")
    check(g._load_state() == [], "整体是数组 -> 空清单")
    write('"str"')
    check(g._load_state() == [], "整体是字符串 -> 空清单")
    write('{"paused": "oops"}')
    check(g._load_state() == [], "paused 不是数组 -> 空清单")
    write('{"paused": [{}, {"id": "abc"}, {"id": 7, "name": "站7"}, {"id": null}]}')
    got = g._load_state()
    check(got == [{"id": 7, "name": "站7"}], "只留 id 是整数的条目", got)
    write("{not json")
    check(g._load_state() == [], "坏 JSON -> 空清单")
    os.remove(path)


def case_pause_merge():
    print("\n[6] _pause_sites 合并而不是覆盖")
    saved = g._state["paused"]
    try:
        with g._lock:
            g._state["paused"] = [{"id": 1, "name": "早先关的"}]
        indexers = [
            {"id": 1, "name": "早先关的", "enable": True},
            {"id": 2, "name": "这轮不通A", "enable": True},
            {"id": 3, "name": "这轮不通B", "enable": True},
            {"id": 9, "name": "本来就关着", "enable": False},
        ]
        def reach(url):
            return not (url.endswith("/2/") or url.endswith("/3/"))

        with Fake(site_reachable=reach,
                  _api=lambda *a, **kw: None,
                  _site_url=lambda it: "http://site/%d/" % it["id"]):
            n = g._pause_sites(indexers)
        ids = sorted(x["id"] for x in g._state["paused"])
        check(n == 2, "这轮停用 2 个", n)
        check(ids == [1, 2, 3], "早先的记录没被覆盖（1 还在）", ids)
        check(9 not in ids, "本来关着的不记进清单（不由我们负责）", ids)
    finally:
        with g._lock:
            g._state["paused"] = saved


def case_resume():
    print("\n[7] _resume_sites 的去留")
    saved = g._state["paused"]
    try:
        with g._lock:
            g._state["paused"] = [{"id": i, "name": "站%d" % i} for i in (1, 2, 3, 4, 5)]
        indexers = [
            {"id": 1, "name": "站1", "enable": False},   # PUT 成功
            {"id": 2, "name": "站2", "enable": False},   # 400 -> 摘掉
            {"id": 3, "name": "站3", "enable": False},   # 超时 -> 留着
            {"id": 4, "name": "站4", "enable": True},    # 已是启用 -> 摘掉
            # id=5 已被删除 -> 摘掉
        ]

        def fake_api(path, method="GET", body=None, timeout=20):
            if method == "PUT":
                iid = int(path.rstrip("/").split("/")[-1])
                if iid == 2:
                    raise urllib.error.HTTPError(path, 400, "bad", None, None)
                if iid == 3:
                    raise TimeoutError("timed out")
            return None

        with Fake(_api=fake_api):
            n = g._resume_sites(indexers)
        left = sorted(x["id"] for x in g._state["paused"])
        check(n >= 1, "至少恢复 1 个", n)
        check(left == [3], "只有超时那个留在清单里等下一轮", left)
    finally:
        with g._lock:
            g._state["paused"] = saved


def case_revive_and_heal():
    print("\n[10] _revive_all_if_empty 只在「一个都没启用」时动手")
    puts = []

    def fake_api(path, method="GET", body=None, timeout=20):
        if method == "PUT":
            puts.append(path)
        return [{"id": 1, "name": "站1", "enable": False},
                {"id": 2, "name": "站2", "enable": False}]

    with Fake(_api=fake_api):
        n = g._revive_all_if_empty()
    check(n == 2 and len(puts) == 2, "全关时整批拉起", (n, puts))

    puts2 = []

    def fake_api2(path, method="GET", body=None, timeout=20):
        if method == "PUT":
            puts2.append(path)
        return [{"id": 1, "name": "站1", "enable": True},
                {"id": 2, "name": "站2", "enable": False}]

    with Fake(_api=fake_api2):
        n2 = g._revive_all_if_empty()
    check(n2 == 0 and puts2 == [], "有站启用时什么都不做（不替用户做决定）", (n2, puts2))

    print("\n[11] _heal_disabled 只碰真的被禁用的站")
    tested = []

    def fake_api3(path, method="GET", body=None, timeout=20):
        if method == "POST":
            tested.append((body or {}).get("name"))
            return None
        return [{"id": 1, "name": "健康的", "enable": True, "status": {}},
                {"id": 2, "name": "被禁的", "enable": True,
                 "status": {"disabledTill": "2026-11-25T20:00:00Z"}}]

    with Fake(_api=fake_api3):
        n3 = g._heal_disabled()
    check(tested == ["被禁的"], "只对被禁用 till 的站跑 test", tested)
    check(n3 == 1, "恢复 1 个", n3)


def case_rescan():
    print("\n[8] _rescan_down 不能只凭 TCP 就翻 UP")
    applied, paused = [], []
    with Fake(probe_proxy=lambda: (False, "端口在但请求失败（节点不通）"),
              _tcp_ok=lambda *a, **kw: True,
              _api=lambda *a, **kw: [{"id": 1, "name": "站1", "enable": True}],
              _pause_sites=lambda items: paused.append(len(items)),
              _apply=lambda ok, detail: applied.append((ok, detail))):
        got = g._rescan_down()
    check(got is False, "端口开着但探针失败 -> 不翻 UP", got)
    check(applied == [], "一次都不许调用 _apply(True)", applied)
    check(paused == [1], "而是去复扫站点（停用直连不通的）", paused)

    applied2 = []
    with Fake(probe_proxy=lambda: (True, "ok"), _apply=lambda ok, d: applied2.append((ok, d))):
        got2 = g._rescan_down()
    check(got2 is True and applied2 == [(True, "ok")], "探针 OK 才翻 UP", applied2)

    print("\n[9] 静态断言")
    src = open(os.path.join(TOOLS, "prowlarr_guard.py"), encoding="utf-8").read()
    check("_apply(True, \"端口已监听\")" not in src,
          "旧写法（只凭 TCP 判 UP）已经不存在")
    check("def _rescan_down():" in src and "probe_proxy()" in src.split("def _rescan_down():")[1][:600],
          "_rescan_down 用的是 probe_proxy")


def main():
    for fn in (case_probe_closed, case_probe_tcp_only, case_probe_http_error,
               case_site_reachable, case_load_state, case_pause_merge,
               case_resume, case_revive_and_heal, case_rescan):
        try:
            fn()
        except Exception as exc:
            check(False, fn.__name__ + " 抛异常", "%s: %s" % (type(exc).__name__, exc))
    print("\n通过 %d 项，失败 %d 项" % (len(OK), len(BAD)))
    for m in BAD:
        print("  \u2717 " + m)
    return 0 if not BAD else 1


if __name__ == "__main__":
    code = main()
    shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(code)
