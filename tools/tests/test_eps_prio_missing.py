# -*- coding: utf-8 -*-
"""选集下载（`/api/eps/prio`）不许静默跳过「找不到的集号」（长期测试第 50 轮）。

现场：前端拿着过期的集号（qB recheck 之后文件顺序会变、或页面开着没刷新）一次勾 3 集，
后端 `byidx.get(i)` 拿不到就 `continue` —— 实际只改了 1 个，`changed` 也只报 1，但界面
照样弹「已勾选这几集」。用户以为排上了，其实没有，而且没有任何地方提示。

修法：把不存在的集号收进 `missing`，响应里给出 `missing_msg`，前端 toast 说清
「有 N 集没找到，刷新后再选」。

跑法：python tools/tests/test_eps_prio_missing.py
"""

import json
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

STATE = tempfile.mkdtemp(prefix="ep50-state-")
D1 = tempfile.mkdtemp(prefix="ep50-d1-")
os.environ.update({
    "STATE_DIR": STATE, "D1_ROOT": D1, "D2_ROOT": "", "FINDER_DISKS": D1,
    "SETTLE_SECONDS": "0", "SCAN_INTERVAL": "3600", "STALE_GRACE": "0",
    "TMDB_API_KEY": "", "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "RECLAIM_ON_DELETE": "0",
    "RECON_WARM_SEC": "0", "FINDER_USER": "", "FINDER_PASS": "",
})
import server as S  # noqa: E402

ok = 0
bad = 0
H = "a" * 40


def check(cond, msg):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s" % msg)


FILES = [
    {"index": 0, "name": "Pack/E01.mkv", "size": 100, "priority": 1, "progress": 0.0},
    {"index": 1, "name": "Pack/E02.mkv", "size": 200, "priority": 0, "progress": 0.0},
]


class FakeQB:
    def __init__(self):
        self.calls = []

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        return ""

    def files(self, h):
        return [dict(f) for f in FILES]

    def resume(self, h):
        self.calls.append(("resume", {"hash": h}))
        return ""

    def prios(self):
        return [(p, f) for (p, f) in self.calls if p == "/api/v2/torrents/filePrio"]


def post(port, path, body):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    conn.request("POST", path, json.dumps(body),
                 {"Content-Type": "application/json"})
    r = conn.getresponse()
    data = r.read()
    conn.close()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, {"raw": data[:200]}


def main():
    fake = FakeQB()
    saved_qb = S.QB_CLIENT
    saved_get = S.organizer.get_entry
    saved_restore = S.organizer.ep_restore
    S.QB_CLIENT = fake
    S.organizer.get_entry = lambda src: {"hash": H, "src": src, "files": []}
    S.organizer.ep_restore = lambda src, names: {"ok": False, "error": "（测试替身）"}

    srv = ThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # ---- [1] 一个真集号 + 一个不存在的集号：改 1 个，且如实报 missing
        st, d = post(port, "/api/eps/prio", {"src": "某剧", "add": [1, 99]})
        check(st == 200, "[1] 200（实际 %s）" % st)
        check(d.get("changed") == 1, "[1] changed=1（实际 %r）" % d.get("changed"))
        check(d.get("missing") == [99], "[1] missing=[99]（实际 %r）" % (d.get("missing"),))
        check("99" in (d.get("missing_msg") or ""), "[1] missing_msg 点名了那个集号")
        check(len(fake.prios()) == 1, "[1] 只发了一次 filePrio（实际 %d）" % len(fake.prios()))

        # ---- [2] 全都不存在：一个 filePrio 都不发，也要报出来
        fake.calls.clear()
        st, d = post(port, "/api/eps/prio", {"src": "某剧", "add": [42, 43]})
        check(st == 200, "[2] 200（实际 %s）" % st)
        check(d.get("changed") == 0, "[2] changed=0")
        check(sorted(d.get("missing") or []) == [42, 43], "[2] missing 全列出")
        check(fake.prios() == [], "[2] 一个 filePrio 都没发")

        # ---- [3] drop 里混着不存在的集号：也要报（不能只查 add）
        fake.calls.clear()
        st, d = post(port, "/api/eps/prio", {"src": "某剧", "drop": [1, 77]})
        # 1 号文件本来就是 priority 0（不下载），drop 它是幂等：不发请求、changed=0
        check(d.get("changed") == 0, "[3] drop 已是 0 的文件幂等（changed=0）")
        check(fake.prios() == [], "[3] 幂等时一个 filePrio 都没发")
        check(d.get("missing") == [77], "[3] drop 的不存在集号也进 missing（实际 %r）" % (d.get("missing"),))

        # ---- [4] 全部都存在时 missing 为空、没有误导文案
        fake.calls.clear()
        st, d = post(port, "/api/eps/prio", {"src": "某剧", "add": [1]})
        check(d.get("missing") == [], "[4] 正常情况 missing 是空数组")
        check(not d.get("missing_msg"), "[4] 正常情况没有 missing_msg")

        # ---- [5] 前端真的把这句话显示出来了
        html = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
        check("r.missing && r.missing.length" in html, "[5] 前端检查了 missing")
        check("没找到（刷新后再选）" in html or "没找到" in html, "[5] 前端话术里有「没找到」")
    finally:
        S.QB_CLIENT = saved_qb
        S.organizer.get_entry = saved_get
        S.organizer.ep_restore = saved_restore
        srv.shutdown()
        srv.server_close()

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
