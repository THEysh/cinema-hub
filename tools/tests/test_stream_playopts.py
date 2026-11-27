# -*- coding: utf-8 -*-
"""P4：播放期的四个新能力 —— 音轨、清晰度、续播记忆、连播。

这四件事共用同一套机制：**换参数 = 重起一条流**（拖动也是这么干的），所以
服务端只需要认识三个东西：起点 `t`、音轨 `a`（0 起）、清晰度 `q`（0 = 原画）。
它们分别落在：

  [1] `quality_of()` 把 `?q=` 解析成高度（乱写一律当原画，绝不抛异常）；
  [2] `enc_args()` 按清晰度决定「copy 直通 / 转码 + 缩放 + 限码率」；
  [3] `hls_ffmpeg_args()` 把音轨序号塞进 `-map 0:a:N?`；
  [4] `hls_start()` 换轨/换清晰度必须**杀掉旧 ffmpeg 重起**（同一集只留一条）；
  [5] `sid_create()` 把音轨/清晰度记在会话上，换轨不换 sid；
  [6] 续播记忆：落盘、跨重启、太靠前不记、快看完清掉、超过上限淘汰；
  [7] 连播：同包里按文件名排序的下一个媒体文件；
  [8] HTTP：`/api/resume`（GET/POST）、`/api/next`、`/api/caps` 的 qualities；
  [9] 前端接线：播放页有音轨/清晰度下拉与「播完自动下一集」，player.js 真的
      把它们拼进地址、会上报进度、结尾会跳下一集。
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def read(path):
    with io.open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def test_capacity_refuse():
    """到上限时：正在看的人不许被顶掉，宁可直接拒掉多出来的那一个。

    2026-11-20 实测：4 个观众各看一集、上限 3 条时，旧实现「谁最久没动就杀谁」，
    结果每 2 秒轮一圈 playlist 就互踢一次 —— 15 秒里踢了 9 次，四个人画面都在
    隔几秒黑一下。现在只回收「HLS_EVICT_IDLE 秒内没人来取分片」的会话；
    一条都不满足就返回 None，由 HTTP 层回 503 人话。
    """
    print("[12] 容量上限：只回收真没人看的，宁拒绝不互踢")
    import streamer as S
    import types as _t
    H = "c" * 40            # 本组用自己的假 hash，别依赖别的用例里的 H

    class FakeProc2:
        def __init__(self):
            self.returncode = None

        def poll(self):
            return None

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            return 0

    class FakeProbes3:
        def get_wait(self, h, idx, wait=0):
            return {"v": "h264", "a": "aac", "auds": [{"ai": 0}], "aai": 0, "pix": "yuv420p"}

    class FakeQB3:
        def torrent(self, h):
            return {"hash": h, "name": "x", "save_path": "/tmp", "content_path": "/tmp/x"}

        def files(self, h):
            return [{"index": 0, "name": "a.mkv", "size": 1, "progress": 1}]

        def piece_states(self, h):
            return {}

    import streamerlib.hls as _hls_mod4
    _real4 = _hls_mod4.subprocess
    saved = []
    try:
        saved += S.patch_attr("PROBES", FakeProbes3())
        saved += S.patch_attr("QB", FakeQB3())
        saved += S.patch_attr("HLS_MAX", 2)
        saved += S.patch_attr("HLS_EVICT_IDLE", 90)
        _hls_mod4.subprocess = _t.SimpleNamespace(Popen=lambda *a, **k: FakeProc2(),
                                                  DEVNULL=os.devnull)
        S.HLS_SESS.clear()
        S.hls_start(H, 0, 0, False)
        S.hls_start(H, 1, 0, False)
        keys0 = list(S.HLS_SESS)
        check(len(keys0) == 2, "先占满 2 条", keys0)
        # 两条都是「刚刚还在取分片」→ 第 3 条必须被拒绝，而且一条都不许被踢
        got = S.hls_start(H, 2, 0, False)
        check(got is None, "都在活动时第 3 条被拒绝（返回 None）", got)
        check(list(S.HLS_SESS) == keys0, "没有把正在看的人踢掉", list(S.HLS_SESS))
        # 其中一条 100 秒没人动了 → 这时才可以回收它
        S.HLS_SESS[keys0[0]]["at"] -= 100
        got2 = S.hls_start(H, 2, 0, False)
        check(bool(got2), "有人明显闲置时第 3 条能建起来", got2)
        check(keys0[0] not in S.HLS_SESS, "回收的是那条闲置的", list(S.HLS_SESS))
        check(len(S.HLS_SESS) <= 2, "上限始终守住（%d 条）" % len(S.HLS_SESS))
    finally:
        S.restore_attr(saved)
        _hls_mod4.subprocess = _real4
        S.HLS_SESS.clear()

    # HTTP 层：hls_start 返回 None 时回 503 人话，不是 500 也不是空白
    http_src = io.open(os.path.join(TOOLS, "streamerlib", "http.py"),
                       encoding="utf-8").read()
    check("if not d:" in http_src and "同时播放的流太多" in http_src,
          "HTTP 层把 None 翻成 503 人话")
    check('"hlsEvictIdle": HLS_EVICT_IDLE' in http_src, "caps 报出 hlsEvictIdle")


def main():
    # 导入 streamer 会试一次 qB 登录：指到一个必然拒绝的地址，别碰生产
    os.environ.setdefault("QB_URL", "http://127.0.0.1:1")
    os.environ.setdefault("SUBDIR", tempfile.mkdtemp(prefix="mpj_p4_"))
    import streamer as S

    print("[1] quality_of()：把 ?q= 解析成高度（0 直通 / -1 原画转码）")
    cases = [("", 0), ("0", 0), ("orig", 0), ("original", 0), ("auto", 0),
             ("720", 720), ("720p", 720), ("1080", 1080), ("480", 480),
             ("1440", 1440), ("abc", 0), ("1080x", 0), (None, 0),
             ("-1", -1), ("src", -1), ("source", -1), ("原画转码", -1)]
    bad = [(v, got, want) for v, want in cases for got in [S.quality_of(v)] if got != want]
    check(not bad, "17 种写法都解析对（认不出=原画；-1/原画转码 保留原意）", bad[:4])
    check(S.quality_of(" 720p ") == 720, "两头空格也能认")
    check(S.quality_of("-1") == S.SOURCE_TC, "-1 是「原画转码」，不能退化成 0（直通）")

    print("[2] enc_args()：copy 直通 / 转码 + 缩放 + 限码率 / 原画转码不缩放")
    a = S.enc_args({"h": 2160, "v": "hevc"}, True, "mp4")
    check("-c:v" in a and a[a.index("-c:v") + 1] == "copy", "原画 + 可直接播 → copy")
    check("-tag:v" in a, "mp4 的 hevc 打 hvc1 tag")
    check("-vf" not in a, "copy 模式不加缩放")
    b = S.enc_args({"h": 2160, "v": "hevc"}, True, "mpegts", quality=720)
    check(b[b.index("-c:v") + 1] == "libx264", "选了清晰度就强制转码（copy 没法缩放）")
    check("scale=-2:720" in b, "缩放到 720", [x for x in b if "scale" in x])
    check("3000k" in b and "6000k" in b, "720p 限码率 3000k / bufsize 6000k")
    c = S.enc_args({"h": 720, "v": "h264"}, True, "mpegts", quality=1080)
    check("-vf" not in c, "比源还高的档位不放大", [x for x in c if "scale" in x])
    d0 = S.enc_args({"h": 2160, "v": "h264"}, False, "mpegts")
    check("scale=-2:1080" in d0, "没选清晰度时 4K 软转仍默认压到 1080p")
    e = S.enc_args({"h": 480, "v": "h264"}, False, "mpegts")
    check("-vf" not in e, "小片源不缩放")
    # 原画转码：1080 源既不缩放、也不限码率（限了就成有损降质，用户要的正是画质）
    tc = S.enc_args({"h": 1080, "v": "hevc"}, True, "mpegts", quality=S.SOURCE_TC)
    check(tc[tc.index("-c:v") + 1] == "libx264", "原画转码仍然转码（不是 copy）")
    check("-vf" not in tc, "原画转码不缩放（分辨率保持源高度）")
    check("scale" not in " ".join(tc), "原画转码没有任何 scale", [x for x in tc if "scale" in x])
    check(not any("maxrate" in x for x in tc), "原画转码不限码率", tc)
    for x in (a, b, d0):
        check(x[x.index("-c:a") + 1] == "aac" and "192k" in x, "音频始终转 AAC 立体声")

    print("[3] hls_ffmpeg_args()：音轨序号进 -map")
    info = {"h": 1080, "v": "h264", "aai": 0}
    args = S.hls_ffmpeg_args("/x.mkv", "/tmp/d", info, False)
    check("0:a:0?" in args, "不传 aai 时用 pick_audio 的结果", [x for x in args if "a:" in x])
    args2 = S.hls_ffmpeg_args("/x.mkv", "/tmp/d", info, False, aai=2)
    check("0:a:2?" in args2, "传了 aai 就用第 3 条音轨")
    args3 = S.hls_ffmpeg_args("/x.mkv", "/tmp/d", info, False, aai=2, quality=480)
    check(args3[args3.index("-c:v") + 1] == "libx264", "带清晰度时转码")
    check("scale=-2:480" in args3, "带清晰度时缩放")
    check("-ss" not in args3, "start=0 不加 -ss")
    args4 = S.hls_ffmpeg_args("/x.mkv", "/tmp/d", info, False, start=42.5)
    check("-ss" in args4 and args4[args4.index("-ss") + 1] == "42.500",
          "从 42.5 秒起（输入侧 seek）")

    print("[4] hls_start()：换轨 / 换清晰度 = 杀掉重起（同一集只留一条 ffmpeg）")
    spawned = []

    class FakeProc:
        def __init__(self, cmd, **kw):
            self.cmd = cmd
            self.killed = False
            spawned.append(self)

        def poll(self):
            return None

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            return 0

    class FakeProbes:
        def get_wait(self, h, idx, wait=1.5):
            return {"ok": True, "v": "h264", "h": 1080, "aai": 1, "a": "aac"}

    class FakeTorrent(dict):
        pass

    class FakeQB:
        def torrent(self, h):
            return FakeTorrent(progress=1.0, name="某剧")

        def japi(self, path, form=None):
            return []

        def files(self, h):
            return [{"index": 0, "name": "ep01.mkv", "size": 100, "progress": 1.0},
                    {"index": 1, "name": "ep02.mkv", "size": 100, "progress": 1.0},
                    {"index": 2, "name": "ep03.mkv", "size": 100, "progress": 1.0},
                    {"index": 3, "name": "封面.jpg", "size": 10, "progress": 1.0}]

    H = "b" * 40
    saved = []
    import types
    import streamerlib.hls as _hls_mod
    _real_sub = _hls_mod.subprocess
    try:
        saved += S.patch_attr("PROBES", FakeProbes())
        saved += S.patch_attr("QB", FakeQB())
        # hls.py 里是 subprocess.Popen(...)，直接换掉那个模块（只影响 hls 这一个）
        _hls_mod.subprocess = types.SimpleNamespace(Popen=FakeProc, DEVNULL=os.devnull)
        S.HLS_SESS.clear()
        d1 = S.hls_start(H, 1, 0, False)
        check(os.path.isdir(d1), "第一次起一条流")
        n1 = len(spawned)
        d2 = S.hls_start(H, 1, 0, False)
        check(d2 == d1 and len(spawned) == n1, "同样的起点/音轨/清晰度 → 复用，不重起")
        d3 = S.hls_start(H, 1, 0, False, aai=2)
        check(len(spawned) == n1 + 1, "换音轨 → 重起", (len(spawned), n1))
        check(spawned[0].killed, "旧的 ffmpeg 被 kill")
        d4 = S.hls_start(H, 1, 0, False, aai=2, quality=720)
        check(len(spawned) == n1 + 2, "换清晰度 → 又重起一次")
        check(spawned[-1].cmd[-1].endswith("index.m3u8"), "命令最后是 playlist")
        sess = [v for v in S.HLS_SESS.values()][-1]
        check(sess.get("aai") == 2 and sess.get("q") == 720,
              "会话里记下了音轨与清晰度", (sess.get("aai"), sess.get("q")))
        check("0:a:2?" in spawned[-1].cmd, "新命令用的是第 3 条音轨")
        # 同一集的旧会话必须清干净（否则两条 ffmpeg 抢同一块盘）
        same_ep = [k for k in S.HLS_SESS if k.startswith(S._hls_pref(H, 1))]
        check(len(same_ep) == 1, "同一集只剩一条会话", same_ep)
    finally:
        S.restore_attr(saved)
        _hls_mod.subprocess = _real_sub
        S.HLS_SESS.clear()

    print("[5] sid_create()：音轨/清晰度记在会话上，换轨不换 sid")
    S.SIDS.clear()
    s1 = S.sid_create(H, 0, "hls", 0, False)
    check(s1.get("aai") is None and s1.get("q") == 0, "默认交给自动选轨、原画")
    s2 = S.sid_create(H, 0, "hls", 0, False, aai=2, quality=720)
    check(s2["sid"] == s1["sid"], "同一条会话（换轨不换 sid）")
    check(s2.get("aai") == 2 and s2.get("q") == 720, "会话记下新的音轨/清晰度")
    s3 = S.sid_create(H, 0, "hls", 0, False, aai=1)
    check(s3.get("aai") == 1 and s3.get("q") == 720, "只换音轨时清晰度保持不变")
    S.SIDS.clear()

    print("[6] 续播记忆：落盘、跨重启、夹取")
    S.RESUME.clear()
    S.resume_set(H, 0, 123.4, 600)
    r = S.resume_get(H, 0)
    check(r and abs(r["t"] - 123.4) < 0.2, "记住位置", r)
    check(r["dur"] == 600.0, "顺手记住时长")
    # 没落下就回 0.0（原来回 3.0，等于告诉调用方「记住了」，实际没这条）
    check(S.resume_set(H, 1, 3.0, 600) == 0.0 and S.resume_get(H, 1) is None,
          "片头几秒不值得记（< 15 秒），且返回值是 0")
    check(S.resume_set(H, 2, 599.0, 600) == 0.0 and S.resume_get(H, 2) is None,
          "快看完（差 3 秒）清掉，下次从头")
    check(S.resume_set(H, 0, -5, 600) == 0.0, "负数当 0 处理")
    check(S.resume_set(H, 0, "abc", 600) == 0.0, "非数字不炸")
    S.resume_set(H, 3, 200, 600)
    S.resume_save(force=True)
    S.RESUME.clear()
    S.resume_load()
    rr = S.resume_get(H, 3)
    check(rr and abs(rr["t"] - 200) < 0.2, "重启后能读回来（落盘有效）", rr)
    check(S.resume_get(H, 0) is None, "清掉的条目不会复活")
    allr = S.resume_all()
    check(isinstance(allr, list) and any(x["hash"] == H and x["idx"] == 3 for x in allr),
          "resume_all 带 hash/idx", len(allr))
    # 上限淘汰：塞满再存，最旧的被丢
    S.RESUME.clear()
    for i in range(S.RESUME_MAX + 50):
        S.RESUME[S._resume_key(H, i)] = {"t": 100.0, "dur": 600.0, "ts": i}
    S.resume_save(force=True)
    check(len(S.RESUME) <= S.RESUME_MAX, "超过上限会淘汰", len(S.RESUME))
    S.RESUME.clear()

    print("[7] 连播：同包里按文件名排序的下一个媒体文件")
    saved = []
    try:
        saved += S.patch_attr("QB", FakeQB())
        n = S.next_media(H, 1)
        check(n and n["index"] == 2 and n["name"] == "ep03.mkv", "ep02 → ep03", n)
        check(S.next_media(H, 2) is None, "最后一集没有下一个")
        check(S.next_media(H, 3) is None, "封面不是媒体文件，也不算下一集")
        check(S.next_media(H, 0)["index"] == 1, "ep01 → ep02")
        media = S.media_files(H)
        check(len(media) == 3, "media_files 只算媒体文件（排除 jpg）", len(media))
    finally:
        S.restore_attr(saved)

    print("[8] HTTP：/api/resume、/api/next、/api/caps")
    S.RESUME.clear()
    S.resume_set(H, 3, 200, 600)        # 先存一条，下面 GET 才有得读
    saved2 = S.patch_attr("QB", FakeQB())   # /api/next 要问 qB 的文件表
    srv = ThreadingHTTPServer(("127.0.0.1", 0), S.H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def req(path, method="GET", body=None):
        url = "http://127.0.0.1:%d%s" % (port, path)
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=15) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    try:
        st, b = req("/api/resume?hash=%s&index=3" % H)
        d = json.loads(b)
        check(st == 200 and d["ok"] and abs(d["t"] - 200) < 0.3, "GET 读回位置", d)
        st, b = req("/api/resume?hash=zzz&index=0")
        check(st == 400, "GET 坏 hash → 400", st)
        st, b = req("/api/resume?hash=%s&index=x" % H)
        check(st == 400, "GET 坏 index → 400", st)
        st, b = req("/api/resume", "POST", {"hash": H, "index": 5, "t": 99, "dur": 600})
        check(st == 200 and S.resume_get(H, 5)["t"] == 99, "POST 落一条", st)
        st, b = req("/api/resume", "POST", {"hash": "nope", "index": 0, "t": 10})
        check(st == 400, "POST 坏 hash → 400", st)
        st, b = req("/api/resume", "POST", {"hash": H, "index": "x", "t": 10})
        check(st == 400, "POST 坏 index → 400", st)
        st, b = req("/api/caps")
        d = json.loads(b)
        check(st == 200 and [q["h"] for q in d["qualities"]] == [0, -1, 1080, 720, 480],
              "caps 里带清晰度档位（0 直通 / -1 原画转码 / 降档）", d.get("qualities"))
        for f in ("audio", "quality", "resume", "next"):
            check(f in d["features"], "能力表里有 %s" % f)
        st, b = req("/api/next?hash=%s&index=1" % H)
        d = json.loads(b)
        check(st == 200 and (d.get("next") or {}).get("index") == 2, "GET next", d)
        st, b = req("/api/next?hash=%s&index=2" % H)
        check(st == 200 and json.loads(b).get("next") is None, "最后一集的 next 是 null")
    finally:
        srv.shutdown()
        srv.server_close()
        S.restore_attr(saved2)

    print("[9] 前端接线：下拉、上报、连播")
    page_src = read(os.path.join(TOOLS, "streamerlib", "page.py"))
    for tok in ("id=trkrow", "id=audsel", "id=qualsel", "id=autonext"):
        check(tok in page_src, "播放页有 %s" % tok)
    check("播完自动下一集" in page_src, "复选框有中文说明")
    js = S.PLAYER_SRC
    check("var AUD=-1, QUAL=0;" in js, "player.js 有音轨/清晰度状态（-1 = 自动）")
    check("'<option value=\"-1\">音轨：自动（推荐）</option>'" in js,
          "「自动」用 -1，和第 1 条音轨（0）区分开")
    check("q.push('a='+AUD)" in js and "q.push('q='+QUAL)" in js,
          "地址里真的拼了 a= / q=")
    check("if(AUD>=0) q.push('a='+AUD)" in js, "选「自动」时不带 a=")
    # 2026-11-18 重做：一个清晰度下拉承载全部「直通 / 原画转码 / 降档」，
    # 旧的 tc=1 开关彻底删掉，只留 ?tc=1 的老链接兼容
    check("if(tcOn) q.push('tc=1')" not in js, "不再发 tc=1（老开关已并进下拉）")
    check("var legacyTC=0;" in js and "if(legacyTC) QUAL=QUAL_TC;" in js,
          "老链接的 ?tc=1 仍按「原画转码」播")
    check("id=tcbtn" not in page_src, "播放页不再有「转码播放」按钮（和下拉冲突）")
    check("画质：原画转码（不用降分辨率，只换 H.264）" in js,
          "下拉里有「原画转码」这一档")
    check("QUAL=QUAL_TC" in js and "syncQual()" in js,
          "自动降档只改下拉，界面不会和实际不一致")
    check("画质：原画（能直通就直通，最快）" in js, "下拉第一档写明「能直通就直通」")
    check("function fillTracks(" in js and "d.auds" in js and "d.h" in js,
          "按探测结果填下拉（音轨数、源高度）")
    check("auds.length>1" in js, "只有一条音轨时不给选择")
    check("t[0]===-1" in js and "t[0]<=sh" in js, "原画转码档永远列出，比源高的降档不列")
    check("function tryResume(" in js and "/api/resume?hash=" in js, "会问续播位置")
    check("t<20 || t>dd-15" in js, "太靠前/快看完不续播")
    check("function saveProgress(" in js and "method:'POST'" in js, "会上报进度")
    check("setInterval(function(){ if(!v.paused) saveProgress(false) }, 5000)" in js,
          "每 5 秒心跳一次（只在播放中）")
    check("beforeunload" in js, "关页面前补一次")
    check("function autoNext(" in js and "/api/next?hash=" in js, "结尾问下一集")
    check("location.href='/play/'+n.hash+'/'+n.index" in js, "自动跳到下一集")
    check("v.addEventListener('ended', autoNext)" in js, "绑在 ended 上")
    check("getElementById('autonext')" in js, "尊重复选框")

    print("[10] 坏参数兜底：音轨越界、NaN 续播、同时流条数上限")
    check(S.audio_of(None) is None and S.audio_of("") is None
          and S.audio_of("abc") is None,
          "audio_of：没写 / 乱写 → None（交给自动选轨）")
    check(S.audio_of("-1") == 0 and S.audio_of(-3) == 0, "audio_of：负数夹到 0")
    check(S.audio_of(" 2 ") == 2, "audio_of：认整数（允许空白）")
    args = S.hls_ffmpeg_args("/tmp/x.mkv", "/tmp/o", {"ok": True, "v": "h264"},
                             True, aai=-1)
    check("0:a:0?" in args, "-map 用第 0 条（-1 会让 ffmpeg 当场退出，整条流起不来）")
    # 越界：探测只有 2 条音轨，用户却要第 10 条 → 退回默认轨
    class FakeProbes2:
        def get_wait(self, h, idx, wait=1.5):
            return {"ok": True, "v": "h264", "h": 1080, "aai": 1, "a": "aac",
                    "auds": [{"ai": 0}, {"ai": 1}]}
    import streamerlib.hls as _hls_mod2
    _real_sub2 = _hls_mod2.subprocess
    saved2 = []
    try:
        saved2 += S.patch_attr("PROBES", FakeProbes2())
        saved2 += S.patch_attr("QB", FakeQB())
        _hls_mod2.subprocess = types.SimpleNamespace(Popen=FakeProc, DEVNULL=os.devnull)
        S.HLS_SESS.clear()
        S.hls_start(H, 2, 0, False, aai=9)
        last = spawned[-1]
        check("0:a:1?" in last.cmd, "越界音轨退回默认轨（第 2 条）", last.cmd)
        sess = [v for v in S.HLS_SESS.values()][-1]
        check(sess.get("aai") == 1, "会话里记的是真正用上的音轨", sess.get("aai"))
        # 同时流条数上限：2 条时再开第 3 条，最久没动的先被回收
        saved2 += S.patch_attr("HLS_MAX", 2)
        S.HLS_SESS.clear()
        S.hls_start(H, 0, 0, False)
        S.HLS_SESS[list(S.HLS_SESS)[0]]["at"] -= 100        # 让它变成最旧的
        old_key = list(S.HLS_SESS)[0]
        S.hls_start(H, 1, 0, False)
        S.hls_start(H, 2, 0, False)
        check(len(S.HLS_SESS) <= 2, "同时流有上限（现在 %d 条）" % len(S.HLS_SESS),
              list(S.HLS_SESS))
        check(old_key not in S.HLS_SESS, "超限时回收的是最久没动的那条", old_key)
    finally:
        S.restore_attr(saved2)
        _hls_mod2.subprocess = _real_sub2
        S.HLS_SESS.clear()
    # 同一集的上限（默认 2）：两台设备看同一集、或拖了进度再开一次，不许互相踢。
    # 以前是「无条件先杀同集」，实测两边每取一次 playlist 就重起一次 ffmpeg
    # （每次白等 0.4~0.9 秒，画面上一直黑）。
    import types as _t2
    import streamerlib.hls as _hls_mod3
    _real_sub3 = _hls_mod3.subprocess
    saved3 = []
    try:
        saved3 += S.patch_attr("PROBES", FakeProbes2())
        saved3 += S.patch_attr("QB", FakeQB())
        _hls_mod3.subprocess = _t2.SimpleNamespace(Popen=FakeProc, DEVNULL=os.devnull)
        S.HLS_SESS.clear()
        S.hls_start(H, 1, 100, False)
        S.hls_start(H, 1, 200, False)
        same = [k for k in S.HLS_SESS if k.startswith(S._hls_pref(H, 1))]
        check(len(same) == 2, "同一集不同起点可以并存（默认 2 条）", len(same))
        first = sorted(same)[0]
        S.HLS_SESS[first]["at"] -= 100
        S.hls_start(H, 1, 300, False)
        same = [k for k in S.HLS_SESS if k.startswith(S._hls_pref(H, 1))]
        check(len(same) == 2, "开第 3 条时同一集仍然只留 2 条", len(same))
        check(first not in S.HLS_SESS, "挤掉的是最久没取分片的那条", first)
        check(isinstance(getattr(S, "HLS_PER_EP", None), int) and S.HLS_PER_EP >= 1,
              "薄壳能拿到每集上限常量", getattr(S, "HLS_PER_EP", None))
        hsrc = io.open(os.path.join(TOOLS, "streamerlib", "http.py"), encoding="utf-8").read()
        check('"maxHlsPerEpisode": HLS_PER_EP' in hsrc,
              "能力协商里报出了每集上限（/api/caps）")
    finally:
        S.restore_attr(saved3)
        _hls_mod3.subprocess = _real_sub3
        S.HLS_SESS.clear()
    # 续播：NaN / Infinity 不是位置
    S.RESUME.clear()
    check(S.resume_set(H, 7, float("nan"), 600) == 0.0
          and S.resume_get(H, 7) is None, "NaN 位置不落盘（会写成非法 JSON）")
    check(S.resume_set(H, 7, float("inf"), 600) == 0.0, "Infinity 也不落盘")
    S.resume_set(H, 7, 120, 600)
    S.resume_save(force=True)
    txt = io.open(S.RESUME_FILE, encoding="utf-8").read()
    check("NaN" not in txt and "Infinity" not in txt, "落盘文件是严格 JSON", txt[:80])
    check(json.loads(txt).get("%s:7" % H, {}).get("t") == 120.0, "正常位置仍写进去了")
    # 别人手改出来的 NaN 只能丢那一条，不能拖垮整张表
    io.open(S.RESUME_FILE, "w", encoding="utf-8").write(
        '{"%s:0": {"t": NaN, "dur": 600, "ts": 1},'
        ' "%s:1": {"t": 60, "dur": 600, "ts": 2}}' % (H, H))
    S.RESUME.clear()
    S.resume_load()
    check(len(S.RESUME) == 1 and S.resume_get(H, 1) is not None,
          "文件里混进 NaN 只丢那一条（%d 条留下）" % len(S.RESUME))
    S.RESUME.clear()

    print("[11] /api/head 与 /api/probe 的入参校验（坏参数不能 500、也不能吐原始异常）")
    srv3 = ThreadingHTTPServer(("127.0.0.1", 0), S.H)
    srv3.daemon_threads = True
    threading.Thread(target=srv3.serve_forever, daemon=True).start()
    port3 = srv3.server_address[1]

    def req3(path):
        url = "http://127.0.0.1:%d%s" % (port3, path)
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    try:
        for label, path in [
            ("head 坏 hash", "/api/head?hash=zz&index=0"),
            ("head 缺参", "/api/head"),
            ("head 坏 index", "/api/head?hash=%s&index=x" % H),
            ("head 负 index", "/api/head?hash=%s&index=-2" % H),
            ("probe 坏 hash", "/api/probe?hash=zz&index=abc"),
            ("probe 负 index", "/api/probe?hash=%s&index=-1" % H),
        ]:
            st, b = req3(path)
            d = json.loads(b)
            check(st == 400 and d.get("error"), "%s → 400 且有中文提示" % label, (st, d))
            check("HTTPError" not in str(d) and "IndexError" not in str(d),
                  "%s 不吐原始异常" % label, d)
    finally:
        srv3.shutdown()

    test_capacity_refuse()

    print()
    if FAILED:
        print("失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        sys.stdout.flush()
        os._exit(1)
    print("全部通过")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
