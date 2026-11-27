# -*- coding: utf-8 -*-
"""集管理（`/api/eps`）与选集下载（`/api/eps/prio`）的契约（长期测试第 55 轮）。

## 现场（F-113）
`eps_payload()` 里 `"torrent": QB_CLIENT.one(hash_)` 是**第二次**问 qB —— 文件列表
已经拿到手了，这一趟要是失败（qB 在两次调用之间被重启、种子刚被删、连接被掐），
异常直接穿出 `/api/eps` → 整个集管理面板 500，用户连「已入库哪几集」都看不到。
已经把最贵的那个请求（文件列表，几十上百条）拿回来了，却因为一次可选查询丢掉全部。

修法：`one()` 包 try，降级成空 `torrent` + `torrent_error`，并打一行日志。

## 另外钉住的几条（都是「界面说成功了，实际没有」的形状）
- `prio add` 一个已经 `priority=1` 且下完的集：`changed=0`，但**仍然 resume**
  （用户点「勾选」就是要它下，包括把它从暂停里拉起来）。
- `prio drop` 一个已下完（progress ≥ 99.9%）的集：只进 `skipped_done`，绝不置 0
  （置 0 等于把这集从任务里摘掉，做种立刻停、下次校验还会触发重下）。
- `filePrio` 失败：`ok=False` + 列出失败项，且**不 resume**（否则整包灌满盘）。
- `files()` 失败（qB 不可达）：仍是 200，按记录列出已入库的部分 + `qb_ok=false`。

跑法：python tools/tests/test_eps_contract.py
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

STATE = tempfile.mkdtemp(prefix="ep55-state-")
D1 = tempfile.mkdtemp(prefix="ep55-d1-")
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


REC = {
    "ok": True, "src": "某剧", "hash": H, "kind": "tv",
    "target": "/nonexistent/tv/某剧/Season 01/某剧 S01E01.mkv",
    "dest": "/nonexistent/tv",
    "files": [
        {"from": "某剧.S01E01.mkv", "to": "/nonexistent/tv/某剧/Season 01/某剧 S01E01.mkv"},
        {"from": "某剧.S01E02.mkv", "to": "/nonexistent/tv/某剧/Season 01/某剧 S01E02.mkv"},
    ],
}


class FakeQB:
    def __init__(self):
        self.calls = []
        self.files_state = {
            1: {"index": 1, "name": "某剧.S01E01.mkv", "size": 10, "progress": 1.0, "priority": 1},
            2: {"index": 2, "name": "某剧.S01E02.mkv", "size": 10, "progress": 0.4, "priority": 1},
        }
        self.fail_files = False
        self.fail_one = False
        self.fail_prio = False

    def files(self, h):
        if self.fail_files:
            raise OSError("qB down")
        return [dict(v) for v in self.files_state.values()]

    def one(self, h):
        if self.fail_one:
            raise OSError("qB one down")
        return {"name": "某剧 S01 合集", "size": 20, "progress": 0.7, "hash": h}

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        if path == "/api/v2/torrents/filePrio" and self.fail_prio:
            raise OSError("boom")
        return ""

    def resume(self, h):
        self.calls.append(("resume", {"hash": h}))
        return ""

    def prios(self):
        return [(p, f) for (p, f) in self.calls if p == "/api/v2/torrents/filePrio"]

    def resumed(self):
        return [p for (p, _f) in self.calls if p == "resume"]


def post(port, path, body):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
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
    S.organizer.get_entry = lambda src: dict(REC)
    S.organizer.ep_restore = lambda src, names: {"ok": True, "freed": 1, "relinked": True}

    # ---- [1] 文件列表拿到了、one() 取不到：不许 500，信息一个字都不能丢
    fake.fail_one = True
    d = S.eps_payload("某剧")
    check(d.get("ok") is True, "[1] ok=True（不许因为附加查询失败把整条记录判失败）")
    check(len(d.get("files") or []) == 2, "[1] 文件列表照常给（2 条，实际 %d）"
          % len(d.get("files") or []))
    check(d.get("torrent") == {}, "[1] torrent 降级成空对象")
    check("one down" in (d.get("torrent_error") or ""), "[1] torrent_error 带原因（%r）"
          % (d.get("torrent_error"),))
    check(d.get("qb_ok") is True, "[1] qb_ok 仍然是 true（文件列表真拿到了）")

    # ---- [2] one() 正常：torrent 有内容且不报错
    fake.fail_one = False
    d = S.eps_payload("某剧")
    check((d.get("torrent") or {}).get("name") == "某剧 S01 合集", "[2] torrent 正常带回")
    check(d.get("torrent_error") == "", "[2] 正常时 torrent_error 是空串")

    # ---- [3] files() 失败：200 语义，按记录列出已入库的部分
    fake.fail_files = True
    d = S.eps_payload("某剧")
    check(d.get("ok") is True and d.get("qb_ok") is False,
          "[3] ok=True 且 qb_ok=false（qB 挂了不是记录的错）")
    check(len(d.get("files") or []) == 2, "[3] 按记录列出 2 集（实际 %d）"
          % len(d.get("files") or []))
    check("down" in (d.get("qb_error") or ""), "[3] qb_error 带原因")
    check(d.get("torrent") == {}, "[3] 没拿到文件列表就不要再去问种子")
    fake.fail_files = False

    # ---- [4] 记录不存在：not_found（HTTP 层据此回 404）
    S.organizer.get_entry = lambda src: {}
    d = S.eps_payload("没有这条")
    check(d.get("not_found") is True, "[4] not_found=True")
    S.organizer.get_entry = lambda src: dict(REC)

    # ---- [5] 真起服务：prio 的四条次序契约
    srv = ThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # [5a] add 一个已下完且 priority=1 的集：changed=0 但仍然 resume
        fake.calls.clear()
        st, d = post(port, "/api/eps/prio", {"src": "某剧", "add": [1]})
        check(st == 200 and d.get("changed") == 0, "[5a] add 已就绪的集 changed=0")
        check(fake.prios() == [], "[5a] 一个 filePrio 都没发")
        check(fake.resumed() == ["resume"], "[5a] 仍然 resume（点「勾选」就是让它下）")

        # [5b] drop 一个已下完的集：只进 skipped_done，绝不置 0
        fake.calls.clear()
        st, d = post(port, "/api/eps/prio", {"src": "某剧", "drop": [1]})
        check(d.get("skipped_done") == ["某剧.S01E01.mkv"], "[5b] skipped_done 点名这一集")
        check(fake.prios() == [], "[5b] 绝不把已下完的文件置 0（否则做种立刻停）")
        check(d.get("note"), "[5b] 顺带给一句「已完成的不取消」的解释")

        # [5c] filePrio 失败：ok=False + 不 resume
        fake.calls.clear()
        fake.files_state[2]["priority"] = 0      # 让它真的需要改成 1，才会走到 filePrio
        fake.fail_prio = True
        st, d = post(port, "/api/eps/prio", {"src": "某剧", "add": [2]})
        fake.fail_prio = False
        check(d.get("ok") is False and d.get("failed"), "[5c] ok=False 且列出失败项（%r）"
              % (d.get("failed"),))
        check(fake.resumed() == [], "[5c] 失败时绝不 resume（否则整包灌满盘）")

        # [5d] qB 不可达：503 + 未做任何改动
        fake.calls.clear()
        fake.fail_files = True
        st, d = post(port, "/api/eps/prio", {"src": "某剧", "add": [2]})
        fake.fail_files = False
        check(st == 503, "[5d] 503（实际 %s）" % st)
        check("未做任何改动" in (d.get("error") or ""), "[5d] 话术说清没动过东西")

        # [5e] 同一集同时 add 和 drop：结果确定（后写的赢），changed 不超过 2
        fake.calls.clear()
        st, d = post(port, "/api/eps/prio", {"src": "某剧", "add": [2], "drop": [2]})
        check(st == 200 and d.get("changed") in (0, 1, 2), "[5e] 自相矛盾的输入也有确定答复")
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
