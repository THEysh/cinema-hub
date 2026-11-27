# -*- coding: utf-8 -*-
"""「这一集为什么放不了」的护栏回归。

跑法：  python tools/tests/test_play_guard.py

为什么要有这些断言（都是用户实际报的「明明下好了却无法播放」）：
  1. qB 里没勾选下载的文件（priority 0），以前会照常起 ffmpeg，读到的全是 0，
     20 秒后回一句「还没吐出第一段」——用户完全不知道是「没下」还是「坏了」。
     现在必须在起流之前就说清「这个文件没被勾选下载」。
  2. /b/ 以前是「先发 200 再读 ffmpeg 输出」：ffmpeg 对读不出文件头（MP4 的
     moov 在尾部还没下到）的片子会立刻退出 —— 浏览器收到 200 + 0 字节，
     页面只会说「播放失败」。现在必须等第一块数据，等不到就回 503 + 人话。
  3. HLS 以前一律等满 20 秒。ffmpeg 已经退出就该立刻回话。
"""

import os
import sys
import threading
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

FAILED = []


def check(cond, msg, extra=""):
    if cond:
        print("  ✓ " + msg + (("  " + str(extra)) if extra != "" else ""))
    else:
        print("  ✗ " + msg + (("  " + str(extra)) if extra != "" else ""))
        FAILED.append(msg)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


H = "a" * 40


def main():
    import streamer as S            # noqa: E402
    from http.server import ThreadingHTTPServer   # noqa: E402
    import ast                    # noqa: E402

    src = read(os.path.join(TOOLS, "streamerlib", "http.py"))

    print("[1] 静态：/b/ 必须先等第一块数据再发响应头")
    tree = ast.parse(src)
    fn = None
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "H":
            for sub in node.body:
                if isinstance(sub, ast.FunctionDef) and sub.name == "remux":
                    fn = sub
    check(fn is not None, "找到 remux()")
    body = ast.dump(fn) if fn else ""
    order = []
    for x in ast.walk(fn) if fn else []:
        if isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute):
            if x.func.attr in ("send_response", "end_headers", "Popen", "select"):
                order.append((x.lineno, x.func.attr))
    order.sort()
    names = [n for _l, n in order]
    check("select" in names, "/b/ 用了 select 等首块", names)
    if "Popen" in names and "send_response" in names:
        check(names.index("Popen") < names.index("send_response"),
              "先起 ffmpeg、等数据，再发 200", names)
    check("REMUX_FIRST_WAIT" in src, "首块等待有上限常量")

    print("[2] 人话：/b/ 起不来时不许给「200 + 0 字节」")
    files = [{"name": "a.mp4", "size": 100 << 20, "progress": 0.31, "priority": 0}]
    saved_cmd = (S.FFMPEG, S.shutil.which)
    rfd_w = os.pipe()
    try:
        os.close(rfd_w[1])          # stdout 立刻 EOF（模拟 ffmpeg 没输出就退出）

        class Proc:
            def __init__(self):
                self.stdout = os.fdopen(rfd_w[0], "rb", 0)
                self.stderr = type("E", (), {"read": staticmethod(
                    lambda: b"[mov,mp4] moov atom not found\nInvalid data found\n")})()
                self.killed = False

            def poll(self):
                return 0

            def kill(self):
                self.killed = True

            def wait(self, timeout=None):
                return 0

        class FakeSub:
            PIPE = -1
            DEVNULL = os.devnull
            CalledProcessError = Exception

            @staticmethod
            def Popen(*a, **k):
                return Proc()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), S.H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        saved = [
            S.patch_attr("subprocess", FakeSub),
            S.patch_attr("FFMPEG", "ffmpeg"),
            S.patch_attr("shutil", type("Sh", (), {"which": staticmethod(lambda x: "/usr/bin/ffmpeg")})()),
            S.patch_attr("QB", FakeQB(files)),
            S.patch_attr("PROBES", FakeProbes()),
            S.patch_attr("session", lambda h, idx: StubSess()),
            S.patch_attr("head_contiguous", lambda *a, **k: 100 << 20),
        ]
        try:
            st, body = get(port, "/b/%s/0" % H)
            txt = body.decode("utf-8", "replace")
            check(st == 503, "回 503 而不是 200（%s）" % st)
            check("moov" in txt or "索引" in txt, "说清是文件头/索引读不出来", txt[:70])
            check("31%" in txt, "带上已下载百分比", txt[:70])
            check(len(body) > 0, "有响应体（不是空响应）")
        finally:
            for x in reversed(saved):
                S.restore_attr(x)
            srv.shutdown()

    finally:
        S.FFMPEG, S.shutil.which = saved_cmd

    print("[3] 人话：HLS 在 ffmpeg 已退出时立刻回话（不等 20 秒）")
    tmpd = os.path.join(TOOLS, "..", ".probe", "hlscase")
    os.makedirs(tmpd, exist_ok=True)
    try:
        with open(os.path.join(tmpd, "ffmpeg.log"), "wb") as fh:
            fh.write(b"[matroska] Invalid data found when processing input\n")

        class DeadProc:
            def poll(self):
                return 1

        srv = ThreadingHTTPServer(("127.0.0.1", 0), S.H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        saved = [
            S.patch_attr("hls_start", lambda *a, **k: tmpd),
            S.patch_attr("_hls_sess", lambda *a, **k: {"proc": DeadProc(), "dir": tmpd}),
            S.patch_attr("QB", FakeQB(files)),
            S.patch_attr("shutil", type("Sh", (), {"which": staticmethod(lambda x: "/usr/bin/ffmpeg")})()),
            S.patch_attr("session", lambda h, idx: StubSess()),
            S.patch_attr("head_contiguous", lambda *a, **k: 100 << 20),
        ]
        try:
            import time
            t0 = time.time()
            st, body = get(port, "/hls/%s/0/index.m3u8" % H)
            dt = time.time() - t0
            txt = body.decode("utf-8", "replace")
            check(st == 503, "回 503（%s）" % st)
            check(dt < 5, "5 秒内回话（%.1fs）" % dt)
            check("文件头" in txt or "下到" in txt, "说清为什么", txt[:70])
        finally:
            for x in reversed(saved):
                S.restore_attr(x)
            srv.shutdown()
    finally:
        try:
            os.remove(os.path.join(tmpd, "ffmpeg.log"))
        except OSError:
            pass

    print("[4] 人话：没勾选下载 / 0% / 有进度没落盘 三种情况分得开")
    import importlib
    ssrc = importlib.import_module("streamerlib.sources")
    sess = ssrc.Session.__new__(ssrc.Session)
    t = {"name": "Pack", "content_path": "/nonexistent/Pack", "save_path": "/nonexistent"}
    m1 = ssrc.Session._why_missing(sess, t, {"name": "x.mp4", "progress": 0, "priority": 0})
    m2 = ssrc.Session._why_missing(sess, t, {"name": "x.mp4", "progress": 0, "priority": 1})
    m3 = ssrc.Session._why_missing(sess, t, {"name": "x.mp4", "progress": 0.42, "priority": 1})
    check("勾选" in m1, "prio 0 → 说没被勾选", m1[:60])
    check("0%" in m2, "prio 1 且 0% → 说还没轮到", m2[:60])
    check("42%" in m3, "有进度 → 说已下载 42%", m3[:60])
    check("候选路径" in m3, "有进度时仍给出候选路径（便于排查）")

    print("[5] 4K 源要能自动降档（浏览器放不了 HEVC 4K，原分辨率转 x264 只有 0.3x）")
    js = read(os.path.join(TOOLS, "static", "player.js"))
    check("VH>1080" in js, "错误处理里有 4K 分支", [l.strip() for l in js.splitlines() if "VH>1080" in l][:1])
    check("QUAL=720" in js, "4K 自动降到 720（实测 1.8x 实时）")
    check("function syncQual" in js, "降档后把清晰度下拉同步成 720")
    # 服务端得认 ?q=720 才会真的降档
    hv = read(os.path.join(TOOLS, "streamerlib", "hls.py"))
    check("QUALITY_MAXRATE" in hv and "scale=-2:%d" in hv,
          "enc_args 支持按档位缩放并限码率")

    print("[6] 盘读不动（EIO）：话术指向盘/挂载，断流要留日志")
    hp = read(os.path.join(TOOLS, "streamerlib", "http.py"))
    check("input/output error" in hp, "[6] _hls_fail_msg 认得出 EIO 日志")
    check("读这块盘出错" in hp, "[6] 给的是「盘或挂载」的话术")
    check("重定位后仍读不出" in hp, "[6] 断流前留一行日志（不再静默 return）")
    check("续读失败，断开" in hp, "[6] refresh 失败也留日志")

    import shutil as _sh
    import tempfile as _tf
    d = _tf.mkdtemp(prefix="eio-msg-")
    with open(os.path.join(d, "ffmpeg.log"), "wb") as fh:
        fh.write(b"file: Input/output error\n")
    try:
        # 注意签名不带 self：_hls_fail_msg(h, idx, files, d, dead)
        msg = S.H._hls_fail_msg("b" * 40, 0,
                                [{"name": "ep01.mkv", "progress": 0.5}], d, True)
    finally:
        _sh.rmtree(d, ignore_errors=True)
    check("盘" in msg and "挂载" in msg, "[6] 真跑一次：话术指向盘/挂载", msg[:46])

    print()
    if FAILED:
        print("失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        return 1
    print("全部通过")
    return 0


def get(port, path):
    url = "http://127.0.0.1:%d%s" % (port, path)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class StubSess:
    path = "/nonexistent/x.mp4"
    size = 100 << 20
    fd = 0
    moved = 0

    def refresh(self, initial=False):
        return None, None


class FakeQB:
    def __init__(self, files):
        self._files = files

    def torrent(self, h):
        return {"name": "Pack", "content_path": "/nonexistent/Pack",
                "save_path": "/nonexistent", "progress": 0.31, "state": "stalledUP"}

    def files(self, h):
        return self._files

    def japi(self, path):
        return {"piece_size": 4 << 20}

    def ensure_seq(self, t):
        return None


class FakeProbes:
    def get_wait(self, h, idx, wait=1.5):
        return {"ok": True, "v": "h264", "pix": "yuv420p", "a": "aac",
                "auds": [{"aai": 0, "codec": "aac", "lang": "und"}], "aai": 0,
                "dur": 600.0, "w": 1920, "h": 1080}


if __name__ == "__main__":
    sys.exit(main())
