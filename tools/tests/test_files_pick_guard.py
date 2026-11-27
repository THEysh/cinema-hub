# -*- coding: utf-8 -*-
"""勾选部分文件下载（`/api/files` 的 mode=pick）的三条硬约束（长测第 39 轮）。

这个入口干的事很危险：它会把**没勾的文件设成「不下载」**。所以一旦顺序或校验
出错，后果不是「少下几集」，而是「整包停在那里，用户还以为勾上了」。

钉住的行为：
  1. 只认这个种子里真实存在的文件序号 —— 负数 / 别的任务的序号一律 400，
     而且**一次 `filePrio` 都不发**（不能顺手把其余文件停掉）；
  2. 顺序必须是「先把勾选的设正常 → 再把没勾的设不下载」，勾选那步失败就
     不许继续（502 + 「没有任何改动」）；
  3. qB 读不到文件列表（404 / 回的不是数组）时什么都不做。
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

STATE = tempfile.mkdtemp(prefix="fp-state-")
D1 = tempfile.mkdtemp(prefix="fp-d1-")
os.environ.update({
    "STATE_DIR": STATE, "D1_ROOT": D1, "D2_ROOT": "", "FINDER_DISKS": D1,
    "SETTLE_SECONDS": "0", "SCAN_INTERVAL": "3600", "STALE_GRACE": "0",
    "TMDB_API_KEY": "", "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
})
import server as S  # noqa: E402

FAILED = []
H = "a" * 40
FILES = [
    {"index": 0, "name": "Pack/E01.mkv", "size": 100, "priority": 1, "progress": 0},
    {"index": 1, "name": "Pack/E02.mkv", "size": 200, "priority": 0, "progress": 0},
    {"index": 2, "name": "Pack/E03.mkv", "size": 300, "priority": 0, "progress": 0},
]


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


class FakeQB:
    def __init__(self, files_body=None, fail_prio1=False):
        self.calls = []
        self.files_body = files_body if files_body is not None else json.dumps(FILES)
        self.fail_prio1 = fail_prio1

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        if path.startswith("/api/v2/torrents/files"):
            return self.files_body
        if path == "/api/v2/torrents/filePrio":
            if self.fail_prio1 and (form or {}).get("priority") == "1":
                raise RuntimeError("qBittorrent 拒绝了这批文件 ID")
            return ""
        return ""

    def resume(self, h):
        self.calls.append(("resume", {"hash": h}))
        return ""

    def prios(self):
        return [f for (p, f) in self.calls if p == "/api/v2/torrents/filePrio"]


def run(idxs, files_body=None, fail_prio1=False):
    fake = FakeQB(files_body=files_body, fail_prio1=fail_prio1)
    saved = S.QB_CLIENT
    S.QB_CLIENT = fake
    try:
        try:
            code, body = S.qb_files_pick(H, idxs)
        except Exception as exc:  # noqa: BLE001
            return ("EXC", "%s: %s" % (type(exc).__name__, exc)), fake
        return ((code, body), fake)
    finally:
        S.QB_CLIENT = saved


class FakeAddQB:
    """`mode=pick` 的「边下边选」那条路：先 add，再等 hash / 等文件列表。"""

    def __init__(self, resolve_hash=None, files=None):
        self.calls = []
        self.resolve_hash = resolve_hash
        self._files = files or []

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        return ""

    def add(self, url, target, paused=False, **kw):
        self.calls.append(("add", {"url": url, "paused": paused}))
        return ""

    def all_hashes(self):
        return set()

    def has_torrent(self, h):
        return False

    def find_torrent_by_url(self, url):
        return (self.resolve_hash, "") if self.resolve_hash else (None, "")

    def files(self, h):
        return list(self._files)

    def pause(self, h):
        self.calls.append(("pause", {"hash": h}))
        return True

    def resume(self, h):
        self.calls.append(("resume", {"hash": h}))
        return True

    def set_file_prio(self, h, indices):
        self.calls.append(("set_file_prio", {"indices": list(indices)}))
        return True

    def acted(self, name):
        return [c for (n, c) in self.calls if n == name]


def http_pick(url, indices):
    """真起一个 finder，登录后 POST /api/files {mode:pick}。"""
    import http.client
    import threading
    from http.server import ThreadingHTTPServer

    srv = ThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        body = "user=%s&pass=%s" % (os.environ["FINDER_USER"], os.environ["FINDER_PASS"])
        c.request("POST", "/login", body,
                  {"Content-Type": "application/x-www-form-urlencoded"})
        r = c.getresponse()
        r.read()
        ck = r.getheader("Set-Cookie") or ""
        cookie = ck.split(";")[0] if ck else ""
        payload = json.dumps({"mode": "pick", "url": url, "indices": indices,
                              "cat_key": "other"})
        c.request("POST", "/api/files", payload,
                  {"Content-Type": "application/json", "Cookie": cookie})
        r2 = c.getresponse()
        raw = r2.read().decode("utf-8") or "{}"
        try:
            data = json.loads(raw)
        except ValueError:
            data = {"raw": raw}
        return r2.status, data
    finally:
        srv.shutdown()
        srv.server_close()

def main():
    print("[1] 正常路径：先开勾选的，再关其余的")
    (code, body), fake = run([1])
    check(code == 200, "200（%r）" % (body.get("error"),))
    p = fake.prios()
    check(len(p) == 2, "两次 filePrio（现在是 %d 次）" % len(p))
    check(p and p[0]["id"] == "1" and p[0]["priority"] == "1",
          "第一次：勾选的 1 设正常（%r）" % (p[0] if p else None))
    check(len(p) > 1 and p[1]["id"] == "0|2" and p[1]["priority"] == "0",
          "第二次：没勾的 0|2 设不下载（%r）" % (p[1] if len(p) > 1 else None))
    check("已勾选 1 个文件" in str(body.get("message") or ""), "话术对得上（%r）"
          % (body.get("message"),))

    print("\n[2] 负数序号：400，且一次 filePrio 都不发")
    (code, body), fake = run([-3])
    check(code == 400, "400（code=%r）" % (code,))
    check(not fake.prios(), "没有动任何优先级（%d 次）" % len(fake.prios()))

    print("\n[3] 不属于这个种子的序号：400，一次 filePrio 都不发")
    (code, body), fake = run([99999])
    check(code == 400, "400（code=%r）" % (code,))
    check("不属于这个种子" in str(body.get("error") or ""), "说清原因（%r）"
          % (body.get("error"),))
    check(not fake.prios(), "其余文件不会被顺手停掉")

    print("\n[4] 混着有效和无效序号：只按有效的来，不影响其余")
    (code, body), fake = run([1, 99999, -2])
    check(code == 200, "200（无效的忽略）（code=%r）" % (code,))
    p = fake.prios()
    check(p and p[0]["id"] == "1", "只把 1 设成正常（%r）" % (p[0] if p else None))
    check(all("99999" not in str(x.get("id")) for x in p), "99999 没发给 qB")

    print("\n[5] qB 回的不是数组：502，什么都不动")
    (code, body), fake = run([1], files_body=json.dumps({"items": []}))
    check(code == 502, "502（code=%r）" % (code,))
    check(not fake.prios(), "没有乱改优先级")

    print("\n[6] 种子不在 qB（文件列表为空）：404，什么都不动")
    (code, body), fake = run([1], files_body="")
    check(code == 404, "404（code=%r）" % (code,))
    check(not fake.prios(), "没有把整个种子设成不下载")

    print("\n[7] 勾选那一步失败：502 且不许继续去关别的")
    (code, body), fake = run([1], fail_prio1=True)
    check(not (isinstance(code, str) and code == "EXC"), "没有抛异常（%r）" % (body,))
    check(code == 502, "502（code=%r）" % (code,))
    check(not [x for x in fake.prios() if x.get("priority") == "0"],
          "置 0 的次数为 0（没勾成就不许关别的）")
    check("没有任何改动" in str(body.get("error") or ""), "话术说明「没有任何改动」（%r）"
          % (body.get("error"),))

    print("\n[8] 坏 hash：400（先校验，不打 qB）")
    saved = S.QB_CLIENT
    S.QB_CLIENT = FakeQB()
    try:
        code, body = S.qb_files_pick("zz", [1])
    finally:
        S.QB_CLIENT = saved
    check(code == 400, "400（code=%r）" % (code,))


    print("\n[9] 加进 qB 但拿不到 hash：409（不是 500），且不恢复下载")
    os.environ.setdefault("FINDER_USER", "u")
    os.environ.setdefault("FINDER_PASS", "p")
    saved_sleep = S.time.sleep
    S.time.sleep = lambda _s: None
    fake = FakeAddQB(resolve_hash=None)
    saved_qb = S.QB_CLIENT
    S.QB_CLIENT = fake
    try:
        code, body = http_pick("magnet:?xt=urn:btih:" + "b" * 40, [0])
    finally:
        S.QB_CLIENT = saved_qb
    check(code == 409, "409（code=%r body=%r）" % (code, body))
    check("任务行" in str(body.get("error") or ""), "说清「可以在任务行删掉」（%r）"
          % (body.get("error"),))
    check(not fake.acted("resume"), "没有 resume（那会把整包拉起来）")

    print("\n[10] 拿到 hash 但文件列表一直空：409 + 暂停，绝不降级成「全下」")
    fake2 = FakeAddQB(resolve_hash="c" * 40, files=[])
    saved_qb = S.QB_CLIENT
    S.QB_CLIENT = fake2
    try:
        code, body = http_pick("magnet:?xt=urn:btih:" + "c" * 40, [0])
    finally:
        S.QB_CLIENT = saved_qb
        S.time.sleep = saved_sleep
    check(code == 409, "409（code=%r body=%r）" % (code, body))
    check(body.get("ok") is not True, "没有假装成功（ok=%r）" % (body.get("ok"),))
    check(bool(fake2.acted("pause")), "把任务暂停了（不让它自己全量下）")
    check(not fake2.acted("resume"), "没有 resume")
    check("没有开始下载" in str(body.get("error") or ""), "话术说明没开始（%r）"
          % (body.get("error"),))

    print("\n[11] 从搜索结果打开时，用 qB 的文件状态补上 progress（否则图片预览永远灰）")
    # fetch_metadata / .torrent 解析出来的只有 index/name/size，没有 progress；
    # 前端判断「能不能预览」靠 progress>=0.999，所以必须从 qB 补。
    parsed = [{"index": 0, "name": "Pack/E01.jpg", "size": 100},
              {"index": 1, "name": "Pack/E02.jpg", "size": 200},
              {"index": 2, "name": "Pack/E03.jpg", "size": 300}]
    qbf = [{"index": 0, "name": "Pack/E01.jpg", "size": 100, "priority": 1, "progress": 1.0},
           {"index": 1, "name": "Pack\\E02.jpg", "size": 200, "priority": 0, "progress": 0.0}]
    old_qb = S.QB_CLIENT
    S.QB_CLIENT = FakeQB(json.dumps(qbf))
    merged = S._merge_qb_state([dict(x) for x in parsed], H)
    check(merged[0].get("progress") == 1.0, "已下完的那张补上 progress=1.0")
    check(merged[0].get("prio") == 1, "顺带补上 priority")
    check(merged[1].get("progress") == 0.0,
          "反斜杠风格的名字也能匹配（qB 有时给 Pack\\E02.jpg）")
    check("progress" not in merged[2], "qB 里没有的文件保持原样，不瞎猜")

    class BoomQB:
        def call(self, *a, **k):
            raise RuntimeError("qB 挂了")
    S.QB_CLIENT = BoomQB()
    same = S._merge_qb_state([dict(x) for x in parsed], H)
    check(all("progress" not in x for x in same), "qB 取不到时原样返回（宁可少按钮也不瞎猜）")

    S.QB_CLIENT = FakeQB("{}")
    same2 = S._merge_qb_state([dict(x) for x in parsed], H)
    check(all("progress" not in x for x in same2), "qB 回的不是数组时同样原样返回")
    S.QB_CLIENT = old_qb

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        sys.stdout.flush()
        return 1
    print("✓ 全部通过")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
