# -*- coding: utf-8 -*-
"""没有字幕轨的文件不许一直回 202（长期测试第 49 轮）。

`subtitle()` 只看 `PROBES.peek`：对「这个文件根本没有字幕轨」（种子里的 jpg、纯视频、
还没探过的文件）一律回 `202 Retry-After: 1` 表示「正在解」，而 worker 抽完发现没有
轨就 return（既不写缓存也不记失败）—— 于是播放器每秒重试、永无结论，单线程 worker
还被这些空活儿反复点名。

修法：`subs` 为空时先真探一次（结果缓存），确认空就回 200 + 空 VTT + `X-Sub-Full:1`
（前端看到 Full 就不再分段要）。`png=` 请求仍走 404（位图帧确实没有）。

跑法：python tools/tests/test_sub_nosubs.py
"""

import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

if not hasattr(os, "pread"):
    _PLOCK = threading.Lock()

    def _pread(fd, n, off):
        with _PLOCK:
            os.lseek(fd, off, 0)
            return os.read(fd, n)
    os.pread = _pread

import streamerlib.sources as S          # noqa: E402
import streamerlib.http as SH            # noqa: E402

ok = 0
bad = 0


def check(cond, msg):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s" % msg)


TMP = tempfile.mkdtemp(prefix="mpj_nosubs_")
H = "e" * 40
SIZE = 4096
MEDIA = os.path.join(TMP, "ep.mkv")
with open(MEDIA, "wb") as fh:
    fh.write(b"\x1a\x45\xdf\xa3" + b"z" * (SIZE - 4))   # 大小必须与 qB 报的一致
os.utime(MEDIA, (time.time() - 600, time.time() - 600))


class FakeQB:
    def torrent(self, h):
        return {"hash": h, "name": "ep.mkv", "content_path": MEDIA,
                "save_path": TMP, "download_path": TMP}

    def files(self, h):
        return [{"name": "ep.mkv", "size": SIZE, "progress": 1.0, "priority": 1}]

    def japi(self, path):
        return {"piece_size": 1024}


class FakeProbes:
    """默认「有字幕轨但没缓存」；改成空列表就代表这个文件没有字幕。"""

    subs = [{"i": 0, "ext": ".srt", "codec": "subrip"}]

    def peek(self, h, idx):
        return {}

    def get(self, h, idx):
        return {"subs": list(self.subs), "dur": 600.0, "w": 1920, "h": 1080,
                "files": [{"name": "ep.mkv", "ext": ".mkv"}]}


def request(port, path, timeout=10):
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    s.sendall(("GET %s HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n" % path).encode())
    buf = b""
    while True:
        try:
            d = s.recv(65536)
        except OSError:
            break
        if not d:
            break
        buf += d
    s.close()
    head, _, body = buf.partition(b"\r\n\r\n")
    lines = head.decode("utf-8", "replace").split("\r\n")
    status = int(lines[0].split()[1]) if len(lines[0].split()) > 1 else 0
    hdrs = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    return status, hdrs, body


def main():
    S.QB = FakeQB()
    probes = FakeProbes()
    SH.PROBES = probes
    orig_pi = SH.H.probe_info
    SH.H.probe_info = lambda self, h, idx: {"subs": list(probes.subs), "dur": 600.0}
    SH.SUBDIR = os.path.join(TMP, "subs")
    os.makedirs(SH.SUBDIR, exist_ok=True)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), SH.H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                     daemon=True).start()
    port = srv.server_address[1]
    try:
        # ---- [1] 没有字幕轨：200 + 空 VTT + Full，而不是 202
        probes.subs = []
        st, hd, body = request(port, "/sub/%s/0/s0?seg=0" % H)
        check(st == 200, "[1] 没有字幕轨时回 200（实际 %s）" % st)
        check(b"WEBVTT" in body, "[1] 正文是空 VTT")
        check(hd.get("x-sub-full") == "1", "[1] X-Sub-Full:1（前端不再分段要）")
        check(hd.get("x-sub-done") == "1", "[1] X-Sub-Done:1")

        # ---- [2] 真的没有字幕时，png= 仍然 404（位图帧不存在）
        st, hd, body = request(port, "/sub/%s/0/s0?seg=0&png=p00001.png" % H)
        check(st == 404, "[2] png= 请求仍 404（实际 %s）" % st)

        # ---- [3] 有字幕轨但这一段没缓存：仍是 202（短路不许把正常路径也拦了）
        probes.subs = [{"i": 0, "ext": ".srt", "codec": "subrip"}]
        st, hd, body = request(port, "/sub/%s/0/s0?seg=3" % H)
        check(st in (200, 202), "[3] 有轨时走原路径（200 有内容 / 202 排队），实际 %s" % st)
        if st == 202:
            check(hd.get("retry-after") is not None, "[3] 202 带 Retry-After")

        # ---- [4] 超出片长的段：有轨也直接回空（不当排队）
        probes.subs = [{"i": 0, "ext": ".srt", "codec": "subrip"}]
        st, hd, body = request(port, "/sub/%s/0/s0?seg=999" % H)
        check(st == 200 and b"WEBVTT" in body, "[4] 超出片长的段回 200 空 VTT（实际 %s）" % st)
    finally:
        SH.H.probe_info = orig_pi
        srv.shutdown()
        srv.server_close()

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
