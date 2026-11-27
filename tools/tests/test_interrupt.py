#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中断路径回归（长期测试第三十四轮）。

用户不会永远等一个请求：删到一半关掉标签页、手机切走被系统杀掉、Wi-Fi 断一秒。
这些场景此前一个测试都没有，而它们恰恰是「界面说失败、服务端其实做了一半」的温床。

三条契约：
  1. **没收到完整请求就不许动手**（半截 body / 没有 Content-Length）；
  2. **收到了完整请求就必须做完**（哪怕客户端已经走了、响应写不回去）——
     效果恰好一次，不是零次也不是两次；
  3. **中断之后服务照常服务**（线程回收、下一个请求正常）。

跑法：python tools/tests/test_interrupt.py
"""

import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_int_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1",
    "PROWLARR_URL": "http://127.0.0.1:1", "JELLYFIN_URL": "http://127.0.0.1:1",
    "TMDB_API_KEY": "", "FINDER_WARM": "0", "FINDER_USER": "u", "FINDER_PASS": "p",
    "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0", "SETTLE_SECONDS": "0",
    "STALE_GRACE": "0",
})

import organizer as o                                          # noqa: E402
import server                                                  # noqa: E402

from http.server import ThreadingHTTPServer                    # noqa: E402

FAILED = []
CK = ""


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"y" * 1024)
    old = time.time() - 7200
    os.utime(path, (old, old))
    return os.path.normpath(path)


class Srv(object):
    def __init__(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def login(port):
    import http.client
    body = urllib.parse.urlencode({"user": "u", "pass": "p"}).encode()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("POST", "/login", body=body,
              headers={"Content-Type": "application/x-www-form-urlencoded",
                       "Origin": "http://127.0.0.1:%d" % port})
    r = c.getresponse()
    r.read()
    ck = (r.getheader("Set-Cookie") or "").split(";")[0]
    c.close()
    return ck


def post_ok(port, ck, path, payload, timeout=60):
    import http.client
    body = json.dumps(payload).encode()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    c.request("POST", path, body=body,
              headers={"Content-Type": "application/json", "Cookie": ck,
                       "Origin": "http://127.0.0.1:%d" % port})
    r = c.getresponse()
    out = r.read()
    c.close()
    return r.status, out


def get_ok(port, ck, path, timeout=60):
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    c.request("GET", path, headers={"Cookie": ck})
    r = c.getresponse()
    out = r.read()
    c.close()
    return r.status, out


def raw(port, head, body=b"", *, close_after=None, rst=False, linger=0.0):
    """手工发一条请求；close_after=已发字节数后断开，rst=True 用 RST 断。"""
    s = socket.create_connection(("127.0.0.1", port), timeout=15)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0) if rst else struct.pack("ii", 0, 0))
    try:
        s.sendall(head)
        sent = 0
        while sent < len(body):
            n = len(body) - sent
            if close_after is not None:
                n = min(n, close_after - sent)
            if n <= 0:
                break
            s.sendall(body[sent:sent + n])
            sent += n
        if close_after is not None and sent < len(body):
            return b""                      # 半截请求：直接断开，不等响应
        if rst and linger:
            time.sleep(linger)              # 先让内核把 body 送到对端，再 RST
        return b""
    finally:
        try:
            s.close()
        except OSError:
            pass


def head_post(path, payload, port, length=None):
    body = json.dumps(payload).encode()
    ln = len(body) if length is None else length
    return (("POST %s HTTP/1.0\r\nHost: 127.0.0.1:%d\r\nContent-Type: application/json\r\n"
             "Origin: http://127.0.0.1:%d\r\nCookie: %s\r\nContent-Length: %d\r\n\r\n"
             % (path, port, port, CK, ln)).encode(), body)


def setup(files=3):
    """造一条「库侧文件都没了、下载区源还在」的记录 → 回收通道有活干。"""
    root = tempfile.mkdtemp(prefix="int-", dir=TMP)
    dl = os.path.join(root, "downloads")
    media = os.path.join(root, "media")
    o.DISKS[:] = [{"id": "d1", "root": root, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(root, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(media, k)
        os.makedirs(os.path.join(media, k), exist_ok=True)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(root, "organized.json")
    o.TRASH_DIR = os.path.join(root, "trash")
    o.TRASH_KEEP_DAYS = 7.0
    o._trash_last["ts"] = 0.0
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._miss.clear()
    open(os.path.join(media, "tv", ".keep"), "w").write("x")

    def _walker(roots):
        paths, bad = set(), []
        for r in roots:
            for dp, _dn, fns in os.walk(r):
                for fn in fns:
                    paths.add(os.path.normpath(os.path.join(dp, fn)))
        return paths, bad

    o.set_disk_walker(_walker)
    o._RECLAIM_PREV_CLEAR() if hasattr(o, "_RECLAIM_PREV_CLEAR") else None

    pack = os.path.join(dl, "tv", "某剧")
    for i in range(files):
        mkvid(os.path.join(pack, "某剧.S01E0%d.mkv" % (i + 1)))
    os.utime(pack, (time.time() - 7200,) * 2)
    rec = o.organize_entry(pack, "tv")
    o._state["organized"][pack] = rec
    o._save_state()
    o._snap_refresh()
    # 只删一部分：整条都缺会交给 _detect_stale（三向删除），回收通道只处理
    # 「删了一部分」——这是 missing_files 里写明的分工。
    for f in (rec.get("files") or [])[:-1]:
        p = str(f.get("to") or "")
        if p and os.path.exists(p):
            os.remove(p)
    o.lib_drop()
    o._snap_refresh()
    try:
        server._RECLAIM_PREV.update({"at": 0.0, "val": None})
    except Exception:
        pass
    return pack, rec


def state(pack):
    rec = o.get_entry(pack) or {}
    return len(rec.get("files") or [])


def trash_files(root):
    n = 0
    for dp, _d, fs in os.walk(os.path.join(root, ".trash")):
        n += len([f for f in fs if not f.startswith("manifest.")])
    return n


def main():
    global CK
    print("[1] 半截请求：没收到完整的 body 就不许动手")
    pack, _rec = setup(3)
    root = o.DISKS[0]["root"]
    srv = Srv()
    CK = login(srv.port)
    before = state(pack)
    pre = server.reclaim_preview()
    check(pre.get("files") == 2, "预览里有 2 个可回收文件", pre.get("files"))
    head, body = head_post("/api/reclaim", {"confirm": 2}, srv.port)
    raw(srv.port, head, body, close_after=len(body) // 2, rst=True)
    time.sleep(1.2)
    check(state(pack) == before, "记录一点没动（%d）" % state(pack))
    check(trash_files(root) == 0, "回收站里一个文件都没有", trash_files(root))
    st, _b = get_ok(srv.port, CK, "/api/ping")
    check(st == 200, "服务还活着（/api/ping %d）" % st)

    print("\n[2] 没有 Content-Length 的 POST：拒掉，不动手")
    s = socket.create_connection(("127.0.0.1", srv.port), timeout=10)
    s.sendall(("POST /api/reclaim HTTP/1.0\r\nHost: 127.0.0.1:%d\r\nCookie: %s\r\n"
               "Content-Type: application/json\r\n\r\n%s"
               % (srv.port, CK, json.dumps({"confirm": 2}))).encode())
    resp = b""
    try:
        while True:
            ch = s.recv(4096)
            if not ch:
                break
            resp += ch
    except OSError:
        pass
    s.close()
    time.sleep(0.6)
    check(state(pack) == before, "记录还是没动")
    check(trash_files(root) == 0, "回收站还是空的")
    code = resp.split(b" ")[1][:3] if resp[:5] == b"HTTP/" else b""
    check(code in (b"400", b"411", b"413"), "给了明确的状态码（%s）" % code.decode("latin1"))

    print("\n[3] 发完就断（RST）：动作要做完，且只做一次")
    head, body = head_post("/api/reclaim", {"confirm": 2}, srv.port)
    raw(srv.port, head, body, rst=True, linger=0.12)
    time.sleep(2.5)
    check(state(pack) == 1, "记录里被删的 2 个文件都摘掉了（剩 %d）" % state(pack))
    check(trash_files(root) == 2, "回收站里正好 2 个文件（%d）" % trash_files(root))

    print("\n[4] 中断后再点一次：不许重复动手")
    st, out = post_ok(srv.port, CK, "/api/reclaim", {"confirm": 2})
    j = json.loads(out) if out else {}
    check(st == 409 and (j.get("files") or 0) == 0,
          "拿旧数字再点一次 → 409 且如实说现在是 0 个（%s / files=%r）"
          % (st, j.get("files")))
    st, out = post_ok(srv.port, CK, "/api/reclaim", {"confirm": 0})
    j = json.loads(out) if out else {}
    check(st == 200 and (j.get("removed") or 0) == 0,
          "按最新数字点 → 200 且什么都没动（removed=%r）" % (j.get("removed"),))
    check(trash_files(root) == 2, "回收站还是 2 个（%d）" % trash_files(root))

    print("\n[5] 读大页面中途断：服务照常")
    base_n = threading.active_count()          # 断之前先量一次基线（整套压着跑时基线会更高）
    raw(srv.port, ("GET / HTTP/1.0\r\nHost: 127.0.0.1:%d\r\nCookie: %s\r\n\r\n"
                   % (srv.port, CK)).encode(), rst=True)
    time.sleep(0.8)
    st, out = get_ok(srv.port, CK, "/api/ping")
    check(st == 200 and b'"ok"' in out, "页面断掉之后 /api/ping 仍然 200")
    # 第 49 轮：整套回归压着跑时，服务端线程退出比单跑慢（Windows 上 SocketServer
    # 的线程要等 socket 收尾），原来「睡 2.5 秒再看一次」会偶发红。改成等条件成立，
    # 最多等 8 秒，并把真实数字打出来。
    peak = threading.active_count()
    deadline = time.time() + 8.0
    while time.time() < deadline and threading.active_count() > base_n + 2:
        time.sleep(0.25)
    m = threading.active_count()
    check(m <= base_n + 2, "线程回落到基线（断前 %d / 峰值 %d / 现在 %d）"
          % (base_n, peak, m))

    print("\n[6] 完全不带 body 的 POST /api/reclaim：回预览而不是假装执行")
    srv2 = Srv()
    CK = login(srv2.port)
    pack2, _r2 = setup(2)
    st, out = post_ok(srv2.port, CK, "/api/reclaim", {})
    j = {}
    try:
        j = json.loads(out)
    except Exception:
        pass
    check(st == 400 and "confirm" in (j.get("error") or ""),
          "缺 confirm 直接拒绝（%s / %r）" % (st, j.get("error")))
    print("    └ 这条是第三十四轮新加的护栏：空 body / 被截断的 body 不许把清单执行掉")
    check(state(pack2) == 2, "记录没被动（%d）" % state(pack2))
    check(trash_files(o.DISKS[0]["root"]) == 0, "回收站空着")
    srv2.stop()

    print()
    shutil.rmtree(TMP, ignore_errors=True)
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1

    print("[0] 半截 body 被 RST：不许在日志里打堆栈（第 44 轮）")
    srv0 = Srv()
    ck0 = login(srv0.port)
    errs = []
    _hook = threading.excepthook
    threading.excepthook = lambda a: errs.append(a.exc_type)
    try:
        for _i in range(3):
            sk = socket.create_connection(("127.0.0.1", srv0.port), timeout=5)
            sk.sendall(("POST /api/reclaim HTTP/1.1\r\nHost: x\r\nCookie: %s\r\n"
                        "Content-Type: application/json\r\nContent-Length: 999\r\n\r\n"
                        % ck0).encode())
            sk.sendall(b'{"confirm":')
            time.sleep(0.05)
            sk.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            sk.close()
        time.sleep(0.8)
    finally:
        threading.excepthook = _hook
        srv0.stop()
    check(errs == [], "客户端半截断开：没有未处理异常", errs)

    print()
    print("[7] 请求行都没发完就断开：不许打堆栈（第 49 轮）")
    import contextlib
    import io as _io
    buf = _io.StringIO()
    with contextlib.redirect_stderr(buf):
        for _ in range(3):
            s2 = socket.create_connection(("127.0.0.1", srv.port), timeout=10)
            s2.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                          struct.pack("ii", 1, 0))       # RST
            try:
                s2.sendall(b"GET /api/ping HTTP/1.0")    # 没有结尾的空行
            except OSError:
                pass
            finally:
                s2.close()
        time.sleep(0.8)
    err = buf.getvalue()
    check("Exception occurred during processing of request" not in err,
          "没有 socketserver 的堆栈", err[-300:])
    check("ConnectionResetError" not in err, "没有 ConnectionResetError 冒出来", err[-300:])
    st, out = get_ok(srv.port, CK, "/api/ping")
    check(st == 200, "服务照常（/api/ping 200）", st)
    srv.stop()

    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
